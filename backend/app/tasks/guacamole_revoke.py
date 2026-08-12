"""Durable Gateway revoke-outbox delivery worker.

Lease transitions enqueue rows before commit; this module is the only place
that performs the post-commit network call to the fixed Gateway revoke
endpoint.  It is intentionally injectable for deterministic tests.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.db.models import GuacamoleRevokeOutbox, utcnow
from app.db.session import SessionLocal
from app.guacamole.provider import (
    GuacamoleFailureReason,
    GuacamoleProvider,
    GuacamoleProviderError,
    HttpGuacamoleGatewayProvider,
)
from app.workspaces.service import expire_due_leases

READY = "READY"
IN_FLIGHT = "IN_FLIGHT"
SUCCEEDED = "SUCCEEDED"
RETRYABLE = "RETRYABLE"
DEAD_LETTER = "DEAD_LETTER"

logger = logging.getLogger(__name__)


def _finalize_safe_no_session_releases(session: Session, *, now: datetime) -> int:
    """Finish timed-out no-session releases whose revoke already succeeded.

    A USER_DISCONNECT revoke can be delivered before the user is allowed to
    release.  A later release therefore has no READY outbox row for the
    normal delivery branch to revisit; this scan closes that explicit,
    fail-closed state without manufacturing a disconnect witness.
    """

    from app.db.models import WorkspaceLease, WorkspaceLeaseStatus
    from app.workspaces.service import (
        complete_release,
        force_release_revoke_delivered,
        safe_no_session_release_eligible,
    )

    finalized = 0
    leases = session.scalars(
        select(WorkspaceLease).where(WorkspaceLease.status == WorkspaceLeaseStatus.RELEASING)
    ).all()
    for lease in leases:
        if not safe_no_session_release_eligible(session, lease, now=now):
            continue
        if not force_release_revoke_delivered(session, lease.id):
            continue
        complete_release(session, lease.id, without_disconnect_witness=True)
        finalized += 1
    if finalized:
        session.commit()
    return finalized


def run_revoke_once(
    session: Session,
    provider: GuacamoleProvider,
    *,
    settings: Settings,
    now: datetime | None = None,
    owner: str | None = None,
) -> GuacamoleRevokeOutbox | None:
    """Claim, deliver and persist one revoke command.

    The network call occurs after the claim transaction commits.  An expired
    in-flight claim is returned to the retryable queue, so a crashed worker
    cannot permanently strand a revoke.
    """

    current = now or utcnow()
    worker_owner = owner or str(uuid4())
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

    if row is None:
        _finalize_safe_no_session_releases(session, now=current)
        return None

    logger.info(
        "GUACAMOLE_REVOKE_CLAIMED attempt=%s reason=%s",
        attempt_number,
        reason,
    )

    try:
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
        _finalize_safe_no_session_releases(session, now=utcnow())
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
        _finalize_safe_no_session_releases(session, now=utcnow())
        return row
    else:
        completed_lease_id = None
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
                completed_lease_id = persisted.lease_id
        if completed_lease_id is not None:
            from app.db.models import RemoteSession, WorkspaceLease, WorkspaceLeaseStatus
            from app.workspaces.service import (
                complete_release,
                force_release_revoke_delivered,
                safe_no_session_release_eligible,
            )

            lease = session.get(WorkspaceLease, completed_lease_id)
            sessions = session.execute(
                select(RemoteSession.id, RemoteSession.disconnected_at).where(
                    RemoteSession.lease_id == completed_lease_id
                )
            ).all()
            active_session = any(row.disconnected_at is None for row in sessions)
            disconnect_seen = any(row.disconnected_at is not None for row in sessions)
            no_session_established = (
                lease is not None
                and not active_session
                and not disconnect_seen
                and safe_no_session_release_eligible(session, lease, now=current)
            )
            if (
                lease is not None
                and lease.status == WorkspaceLeaseStatus.RELEASING
                and not active_session
                and (disconnect_seen or no_session_established)
                and force_release_revoke_delivered(session, completed_lease_id)
            ):
                complete_release(
                    session,
                    completed_lease_id,
                    without_disconnect_witness=no_session_established,
                )
        logger.info(
            "GUACAMOLE_REVOKE_DELIVERED attempt=%s reason=%s",
            attempt_number,
            reason,
        )
        _finalize_safe_no_session_releases(session, now=utcnow())
        return row


def run_worker_iteration(
    session: Session,
    provider: GuacamoleProvider,
    *,
    settings: Settings,
    now: datetime | None = None,
) -> GuacamoleRevokeOutbox | None:
    """Run one bounded expiry-and-revoke worker iteration.

    Expiry is deliberately performed before outbox delivery so a lease that
    reaches its expected end is converted into the same durable revoke path
    as an explicit release.  Both operations remain independently
    transactional and idempotent.
    """

    expire_due_leases(session, now=now)
    return run_revoke_once(session, provider, settings=settings, now=now)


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
    last_expiry_scan: datetime | None = None
    while True:
        try:
            settings = get_settings()
            provider = HttpGuacamoleGatewayProvider(settings)
            current = utcnow()
            with SessionLocal() as session:
                should_scan = (
                    last_expiry_scan is None
                    or (current - last_expiry_scan).total_seconds()
                    >= settings.workspace_expiry_scan_interval_seconds
                )
                if should_scan:
                    expire_due_leases(session, now=current)
                    last_expiry_scan = current
                run_revoke_once(session, provider, settings=settings, now=current)
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception as exc:
            # A transient DB/config/provider construction failure must not
            # terminate the supervisor process.  Keep details out of logs.
            logger.error("Guacamole revoke worker iteration failed type=%s", type(exc).__name__)
        time.sleep(1)


def main() -> None:
    run_scheduled_revoke_worker()


if __name__ == "__main__":
    main()
