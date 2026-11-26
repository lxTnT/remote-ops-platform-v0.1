"""Durable Gateway revoke-outbox delivery worker.

Lease transitions enqueue rows before commit; this module is the only place
that performs the post-commit network call to the fixed Gateway revoke
endpoint.  It is intentionally injectable for deterministic tests.
"""

from __future__ import annotations

import logging
import signal
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from app.api.errors import AppError
from app.auth.hospital_access import hospital_scope_filter
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.db.models import (
    GuacamoleRevokeOutbox,
    RemoteEnvironment,
    WorkspaceLease,
    WorkspaceLeaseStatus,
    utcnow,
)
from app.db.session import SessionLocal
from app.guacamole.provider import (
    GuacamoleFailureReason,
    GuacamoleProvider,
    GuacamoleProviderError,
    HttpGuacamoleGatewayProvider,
)
from app.proxmox.provider import HttpProxmoxProvider, ProxmoxProvider
from app.workspaces.reuse import LeaseDirectoryCleaner
from app.workspaces.service import expire_due_leases

READY = "READY"
IN_FLIGHT = "IN_FLIGHT"
SUCCEEDED = "SUCCEEDED"
RETRYABLE = "RETRYABLE"
DEAD_LETTER = "DEAD_LETTER"

logger = logging.getLogger(__name__)


class _ClaimStopped(Exception):
    """Abort only this worker's not-yet-durable claim transaction."""


def revoke_unscoped_leases(session: Session, *, settings: Settings, now: datetime) -> int:
    released, _ = _revoke_unscoped_batch(session, settings=settings, now=now)
    return released


def _revoke_unscoped_batch(
    session: Session,
    *,
    settings: Settings,
    now: datetime,
    after: tuple[datetime, UUID] | None = None,
) -> tuple[int, tuple[datetime, UUID] | None]:
    """Convert lost access into a durable release without touching live transport."""

    if not settings.hospital_access_enforced:
        return 0, None
    from app.workspaces.service import revoke_unauthorized_lease

    lease = WorkspaceLease
    statement = (
        select(lease.expected_end_at, lease.id)
        .outerjoin(RemoteEnvironment, RemoteEnvironment.id == lease.remote_environment_id)
        .where(
            lease.status.in_(
                (
                    WorkspaceLeaseStatus.LEASED,
                    WorkspaceLeaseStatus.IN_USE,
                    WorkspaceLeaseStatus.DISCONNECTED,
                )
            ),
            RemoteEnvironment.id.is_(None)
            | ~hospital_scope_filter(
                lease.user_id, RemoteEnvironment.hospital_id, at=now, for_lease=True
            ),
        )
    )
    if after is not None:
        deadline, lease_id = after
        statement = statement.where(
            or_(
                lease.expected_end_at > deadline,
                and_(lease.expected_end_at == deadline, lease.id > lease_id),
            )
        )
    work = list(
        session.execute(
            statement.order_by(lease.expected_end_at, lease.id)
            .limit(settings.workspace_expiry_scan_batch_size)
        )
    )
    session.rollback()  # End the worklist snapshot before acquiring a fresh writer fence.
    released = 0
    for _, lease_id in work:
        try:
            if revoke_unauthorized_lease(session, lease_id):
                released += 1
            else:
                session.rollback()
        except AppError as exc:
            session.rollback()
            logger.warning("HOSPITAL_ACCESS_RELEASE_DEFERRED reason=%s", exc.code)
    # A deferred row must not starve later leases. Resume the sorted worklist
    # on the next tick, then wrap to retry earlier rows.
    cursor = None
    if len(work) == settings.workspace_expiry_scan_batch_size:
        cursor = work[-1][0], work[-1][1]
    return released, cursor


def _finalize_releasing_leases(
    session: Session,
    *,
    now: datetime,
    settings: Settings | None = None,
    proxmox_provider: ProxmoxProvider | None = None,
    directory_cleaner: LeaseDirectoryCleaner | None = None,
    proxmox_refresh_deadline: float | None = None,
) -> int:
    """Run a bounded release completion batch.

    The query is deliberately stable and limited so a backlog of releasing
    leases cannot turn one worker iteration into an unbounded transaction.  A
    single bulk session-fact query replaces the old per-lease discovery query;
    ``complete_release`` remains the authoritative per-lease final gate.
    """

    from app.collaboration.gateway import CollaborationGateway
    from app.collaboration.service import reconcile_workspaces, recover_close_witness
    from app.db.models import RemoteSession
    from app.workspaces.service import complete_release

    finalized = 0
    try:
        effective_settings = settings or get_settings()
        recover_close_witness(session, CollaborationGateway(effective_settings))
        reconcile_workspaces(
            session,
            limit=effective_settings.workspace_release_finalize_batch_size,
            proxmox_provider=proxmox_provider,
            directory_cleaner=directory_cleaner,
        )
        refresh_deadline = proxmox_refresh_deadline
        if proxmox_provider is not None and refresh_deadline is None:
            refresh_deadline = time.monotonic() + effective_settings.proxmox_refresh_budget_seconds
        leases = session.scalars(
            select(WorkspaceLease)
            .where(WorkspaceLease.status == WorkspaceLeaseStatus.RELEASING)
            .order_by(WorkspaceLease.expected_end_at, WorkspaceLease.id)
            .limit(effective_settings.workspace_release_finalize_batch_size)
        ).all()
        sessions_by_lease: dict[UUID, list[RemoteSession]] = {lease.id: [] for lease in leases}
        if sessions_by_lease:
            for remote_session in session.scalars(
                select(RemoteSession).where(RemoteSession.lease_id.in_(sessions_by_lease))
            ).all():
                sessions_by_lease.setdefault(remote_session.lease_id, []).append(remote_session)
        for lease in leases:
            sessions = sessions_by_lease[lease.id]
            if any(remote_session.disconnected_at is None for remote_session in sessions):
                continue
            disconnect_seen = any(
                remote_session.disconnected_at is not None for remote_session in sessions
            )
            expiry_no_session_timeout = False
            if lease.release_reason == "lease_expired":
                release_started_at = lease.last_activity_at or lease.expected_end_at
                expiry_no_session_timeout = (
                    release_started_at
                    + timedelta(seconds=effective_settings.guacamole_disconnect_alert_seconds)
                    <= now
                )
            try:
                complete_release(
                    session,
                    lease.id,
                    without_disconnect_witness=not disconnect_seen,
                    no_session_established=not disconnect_seen,
                    no_session_started_at=lease.last_activity_at or now,
                    allow_expiry_no_session=expiry_no_session_timeout,
                    proxmox_provider=proxmox_provider,
                    directory_cleaner=directory_cleaner,
                    settings=effective_settings,
                    proxmox_refresh_deadline=refresh_deadline,
                )
            except AppError:
                # A pending revoke, delayed witness, PVE failure, binding drift,
                # or cleanup error remains fail-closed for the next worker pass.
                session.rollback()
                continue
            finalized += 1
    except Exception:
        # This helper is called immediately before another ``session.begin``
        # claim transaction.  Never leave an implicit transaction open on an
        # unexpected query or completion failure.
        session.rollback()
        raise
    else:
        # The worklist query starts an implicit transaction even when no lease
        # is finalized.  Always close it so the next worker pass can use
        # ``session.begin()`` for the claim transaction.
        session.commit()
    return finalized


def run_revoke_once(
    session: Session,
    provider: GuacamoleProvider,
    *,
    settings: Settings,
    now: datetime | None = None,
    owner: str | None = None,
    proxmox_provider: ProxmoxProvider | None = None,
    directory_cleaner: LeaseDirectoryCleaner | None = None,
    proxmox_refresh_deadline: float | None = None,
    stop_requested: Callable[[], bool] | None = None,
) -> GuacamoleRevokeOutbox | None:
    """Claim, deliver and persist one revoke command.

    The network call occurs after the claim transaction commits.  An expired
    in-flight claim is returned to the retryable queue, so a crashed worker
    cannot permanently strand a revoke.
    """

    if stop_requested is not None and stop_requested():
        return None
    current = now or utcnow()
    refresh_deadline = proxmox_refresh_deadline
    if proxmox_provider is not None and refresh_deadline is None:
        refresh_deadline = time.monotonic() + settings.proxmox_refresh_budget_seconds
    worker_owner = owner or str(uuid4())
    try:
        with session.begin():
            session.execute(
                update(GuacamoleRevokeOutbox)
                .where(
                    GuacamoleRevokeOutbox.status == IN_FLIGHT,
                    GuacamoleRevokeOutbox.lease_expires_at <= current,
                )
                .values(status=RETRYABLE, lease_owner=None, lease_expires_at=None)
            )
            row = session.scalar(
                select(GuacamoleRevokeOutbox)
                .where(
                    GuacamoleRevokeOutbox.status.in_((READY, RETRYABLE)),
                    GuacamoleRevokeOutbox.next_attempt_at <= current,
                )
                .order_by(GuacamoleRevokeOutbox.created_at)
                .with_for_update(skip_locked=True)
            )
            if row is not None:
                if stop_requested is not None and stop_requested():
                    raise _ClaimStopped()
                row.status = IN_FLIGHT
                row.lease_owner = worker_owner
                row.lease_expires_at = current + timedelta(
                    seconds=settings.guacamole_revoke_lease_seconds
                )
                row.attempts += 1
                command_id = row.id
                # Copy the wire values before the claim transaction commits.  This is
                # deliberately independent of SQLAlchemy's expire-on-commit setting:
                # a future session factory change must not trigger an implicit read
                # transaction between claim and delivery.
                lease_id = row.lease_id
                launch_reference = row.launch_reference
                reason = row.reason
                attempt_number = row.attempts
            if stop_requested is not None:
                session.flush()
                if stop_requested():
                    raise _ClaimStopped()
    except _ClaimStopped:
        return None

    if row is None:
        if stop_requested is not None and stop_requested():
            return None
        _finalize_releasing_leases(
            session,
            now=current,
            settings=settings,
            proxmox_provider=proxmox_provider,
            directory_cleaner=directory_cleaner,
            proxmox_refresh_deadline=refresh_deadline,
        )
        return None

    logger.info(
        "GUACAMOLE_REVOKE_CLAIMED attempt=%s reason=%s",
        attempt_number,
        reason,
    )

    try:
        from app.collaboration.gateway import CollaborationGateway
        from app.collaboration.service import stop_for_revoke

        stop = stop_for_revoke(session, lease_id, launch_reference)
        session.commit()
        if stop is not None:
            try:
                snapshot = CollaborationGateway(settings).operation(stop)
            except AppError as error:
                raise GuacamoleProviderError(GuacamoleFailureReason.UNAVAILABLE) from error
            if (
                snapshot.state not in {"stopping", "closed"}
                or snapshot.stop_generation != stop.stop_generation
            ):
                raise GuacamoleProviderError(GuacamoleFailureReason.UNAVAILABLE)
        provider.revoke(
            lease_id=lease_id,
            launch_reference=launch_reference,
            reason=reason,
        )
    except GuacamoleProviderError as exc:
        with session.begin():
            persisted = session.scalar(
                select(GuacamoleRevokeOutbox).where(
                    GuacamoleRevokeOutbox.id == command_id,
                    GuacamoleRevokeOutbox.status == IN_FLIGHT,
                    GuacamoleRevokeOutbox.lease_owner == worker_owner,
                    GuacamoleRevokeOutbox.lease_expires_at > utcnow(),
                )
            )
            if persisted is not None:
                persisted.lease_owner = None
                persisted.lease_expires_at = None
                if (
                    exc.reason
                    in {
                        GuacamoleFailureReason.CONFLICT,
                        GuacamoleFailureReason.MALFORMED_RESPONSE,
                        GuacamoleFailureReason.NOT_CONFIGURED,
                    }
                    or persisted.attempts >= settings.guacamole_revoke_max_attempts
                ):
                    persisted.status = DEAD_LETTER
                    persisted.last_error_code = (
                        "GUACAMOLE_REVOKE_PERMANENT_FAILURE"
                        if exc.reason
                        in {
                            GuacamoleFailureReason.CONFLICT,
                            GuacamoleFailureReason.MALFORMED_RESPONSE,
                            GuacamoleFailureReason.NOT_CONFIGURED,
                        }
                        else "GUACAMOLE_REVOKE_RETRY_EXHAUSTED"
                    )
                else:
                    persisted.status = RETRYABLE
                    persisted.last_error_code = "GUACAMOLE_REVOKE_RETRY_PENDING"
                    persisted.next_attempt_at = current + timedelta(
                        seconds=settings.guacamole_revoke_retry_seconds
                    )
        logger.warning(
            "GUACAMOLE_REVOKE_DEFERRED reason=%s provider_reason=%s",
            reason,
            exc.reason.value,
        )
        _finalize_releasing_leases(
            session,
            now=utcnow(),
            settings=settings,
            proxmox_provider=proxmox_provider,
            directory_cleaner=directory_cleaner,
            proxmox_refresh_deadline=refresh_deadline,
        )
        return row

    except Exception as exc:
        with session.begin():
            persisted = session.scalar(
                select(GuacamoleRevokeOutbox).where(
                    GuacamoleRevokeOutbox.id == command_id,
                    GuacamoleRevokeOutbox.status == IN_FLIGHT,
                    GuacamoleRevokeOutbox.lease_owner == worker_owner,
                    GuacamoleRevokeOutbox.lease_expires_at > utcnow(),
                )
            )
            if persisted is not None:
                persisted.lease_owner = None
                persisted.lease_expires_at = None
                if persisted.attempts >= settings.guacamole_revoke_max_attempts:
                    persisted.status = DEAD_LETTER
                    persisted.last_error_code = "GUACAMOLE_REVOKE_RETRY_EXHAUSTED"
                else:
                    persisted.status = RETRYABLE
                    persisted.last_error_code = "GUACAMOLE_REVOKE_RETRY_PENDING"
                    persisted.next_attempt_at = current + timedelta(
                        seconds=settings.guacamole_revoke_retry_seconds
                    )
        logger.error(
            "GUACAMOLE_REVOKE_DEFERRED reason=%s exception_type=%s",
            reason,
            type(exc).__name__,
        )
        _finalize_releasing_leases(
            session,
            now=utcnow(),
            settings=settings,
            proxmox_provider=proxmox_provider,
            directory_cleaner=directory_cleaner,
            proxmox_refresh_deadline=refresh_deadline,
        )
        return row
    else:
        with session.begin():
            persisted = session.scalar(
                select(GuacamoleRevokeOutbox).where(
                    GuacamoleRevokeOutbox.id == command_id,
                    GuacamoleRevokeOutbox.status == IN_FLIGHT,
                    GuacamoleRevokeOutbox.lease_owner == worker_owner,
                    GuacamoleRevokeOutbox.lease_expires_at > utcnow(),
                )
            )
            if persisted is not None:
                persisted.status = SUCCEEDED
                persisted.delivered_at = current
                persisted.lease_owner = None
                persisted.lease_expires_at = None
        logger.info(
            "GUACAMOLE_REVOKE_DELIVERED attempt=%s reason=%s",
            attempt_number,
            reason,
        )
        _finalize_releasing_leases(
            session,
            now=utcnow(),
            settings=settings,
            proxmox_provider=proxmox_provider,
            directory_cleaner=directory_cleaner,
            proxmox_refresh_deadline=refresh_deadline,
        )
        return row


def run_worker_iteration(
    session: Session,
    provider: GuacamoleProvider,
    *,
    settings: Settings,
    now: datetime | None = None,
    proxmox_provider: ProxmoxProvider | None = None,
    directory_cleaner: LeaseDirectoryCleaner | None = None,
) -> GuacamoleRevokeOutbox | None:
    """Run one bounded expiry-and-revoke worker iteration.

    Expiry is deliberately performed before outbox delivery so a lease that
    reaches its expected end is converted into the same durable revoke path
    as an explicit release.  Both operations remain independently
    transactional and idempotent.
    """

    refresh_deadline = (
        time.monotonic() + settings.proxmox_refresh_budget_seconds
        if proxmox_provider is not None
        else None
    )
    expire_due_leases(
        session,
        now=now,
        proxmox_provider=proxmox_provider,
        directory_cleaner=directory_cleaner,
        settings=settings,
        proxmox_refresh_deadline=refresh_deadline,
    )
    revoke_unscoped_leases(session, settings=settings, now=now or utcnow())
    result = run_revoke_once(
        session,
        provider,
        settings=settings,
        now=now,
        proxmox_provider=proxmox_provider,
        directory_cleaner=directory_cleaner,
        proxmox_refresh_deadline=refresh_deadline,
    )
    if settings.file_transfer_enabled:
        # Transfer terminal events are already durable before protocol bytes
        # are forwarded.  This bounded pass advances their retryable outbox
        # state without adding another network/browser side effect.
        from app.tasks.file_transfer import drain_file_transfer_outbox

        drain_file_transfer_outbox(
            session,
            settings=settings,
            limit=settings.workspace_release_finalize_batch_size,
            now=now,
        )
    return result


def run_scheduled_revoke_worker() -> None:
    """Run the production worker until terminated by the process supervisor."""

    # Unlike the ASGI process, this console entrypoint does not pass through
    # Uvicorn's logging setup.  Configure a JSON stdout handler explicitly so
    # a healthy worker is observable in the company Compose logs.
    try:
        bootstrap_settings = get_settings()
        configure_logging(bootstrap_settings.log_level)
    except Exception:
        # Keep the supervisor alive long enough to report a stable failure
        # category even when settings are incomplete.
        logging.basicConfig(level=logging.INFO)
    logger.info("GUACAMOLE_REVOKE_WORKER_STARTED")
    stopping = threading.Event()
    previous = {
        sig: signal.signal(sig, lambda *_: stopping.set())
        for sig in (signal.SIGTERM, signal.SIGINT)
    }
    try:
        last_expiry_scan: datetime | None = None
        scope_cursor: tuple[datetime, UUID] | None = None
        while not stopping.is_set():
            try:
                settings = get_settings()
                provider = HttpGuacamoleGatewayProvider(settings)
                proxmox_provider = HttpProxmoxProvider(settings)
                current = utcnow()
                refresh_deadline = time.monotonic() + settings.proxmox_refresh_budget_seconds
                if stopping.is_set():
                    break
                with SessionLocal() as session:
                    should_scan = (
                        last_expiry_scan is None
                        or (current - last_expiry_scan).total_seconds()
                        >= settings.workspace_expiry_scan_interval_seconds
                    )
                    if should_scan:
                        expire_due_leases(
                            session,
                            now=current,
                            proxmox_provider=proxmox_provider,
                            settings=settings,
                            proxmox_refresh_deadline=refresh_deadline,
                        )
                        _, scope_cursor = _revoke_unscoped_batch(
                            session, settings=settings, now=current, after=scope_cursor
                        )
                        last_expiry_scan = current
                    if stopping.is_set():
                        break
                    run_revoke_once(
                        session,
                        provider,
                        settings=settings,
                        now=current,
                        proxmox_provider=proxmox_provider,
                        proxmox_refresh_deadline=refresh_deadline,
                        stop_requested=stopping.is_set,
                    )
                    if settings.file_transfer_enabled and not stopping.is_set():
                        from app.tasks.file_transfer import drain_file_transfer_outbox

                        drain_file_transfer_outbox(
                            session,
                            settings=settings,
                            limit=settings.workspace_release_finalize_batch_size,
                            now=current,
                            stop_requested=stopping.is_set,
                        )
            except (KeyboardInterrupt, SystemExit):
                raise
            except Exception as exc:
                # A transient DB/config/provider construction failure must not
                # terminate the supervisor process.  Keep details out of logs.
                logger.error("Guacamole revoke worker iteration failed type=%s", type(exc).__name__)
                if stopping.is_set():
                    raise
            stopping.wait(1)
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def main() -> None:
    run_scheduled_revoke_worker()


if __name__ == "__main__":
    main()
