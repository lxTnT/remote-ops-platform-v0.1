"""Guacamole launch intents and session lifecycle coupled to lease state."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.api.errors import AppError
from app.auth.hospital_access import (
    hospital_access_enforced,
    lock_hospital_access,
    require_lease_hospital_access,
)
from app.core.config import get_settings
from app.db.models import (
    AuditLog,
    GuacamoleEventReceipt,
    GuacamoleLaunchClaim,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    GuacamoleRevokeOutbox,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    RemoteSession,
    WorkspaceInstance,
    WorkspaceLease,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
)
from app.guacamole.provider import (
    GuacamoleFailureReason,
    GuacamoleLaunch,
    GuacamoleProvider,
    GuacamoleProviderError,
)
from app.proxmox.provider import ProxmoxProvider
from app.proxmox.service import refresh_workspace_instance
from app.workspaces.asset_membership import asset_is_member
from app.workspaces.onboarding import assert_new_activity_allowed
from app.workspaces.registration import require_admission
from app.workspaces.resource_evaluator import proxmox_snapshot_is_safe
from app.workspaces.service import (
    _locked_lease,
    complete_release,
    mark_disconnected,
    mark_in_use,
)

ACTIVE_LEASE_STATUSES = {
    WorkspaceLeaseStatus.LEASED,
    WorkspaceLeaseStatus.IN_USE,
    WorkspaceLeaseStatus.DISCONNECTED,
}
EVENT_DISCONNECT_REASONS = {"client", "server", "timeout", "network", "unknown"}
CLAIM_OPERATIONS = {"INITIAL_REDEEM", "RECONNECT"}


@dataclass(frozen=True)
class GuacamoleLaunchResult:
    lease: WorkspaceLease
    intent: GuacamoleLaunchIntent


@dataclass(frozen=True)
class GuacamoleEventResult:
    lease: WorkspaceLease
    intent: GuacamoleLaunchIntent
    remote_session: RemoteSession
    replayed: bool = False
    accepted_release_generation: int | None = None
    current_release_generation: int | None = None


@dataclass(frozen=True)
class GuacamoleDisconnectResult:
    lease: WorkspaceLease
    remote_session: RemoteSession
    replayed: bool = False
    accepted_release_generation: int | None = None
    current_release_generation: int | None = None


@dataclass(frozen=True)
class GuacamoleAuthorizationResult:
    claim: GuacamoleLaunchClaim
    lease: WorkspaceLease
    intent: GuacamoleLaunchIntent


@dataclass(frozen=True)
class TransferLaunchContext:
    """Validated lease/launch context used by the transfer control APIs.

    ``PENDING`` is the short bootstrap window before a tunnel has connected.
    ``CONNECTED`` is a durable session state; its original handoff expiry is
    not reused as a session lifetime.  Callers that already know a Guacamole
    session id can pass it to bind the context to that exact live session.
    """

    lease: WorkspaceLease
    intent: GuacamoleLaunchIntent
    remote_session: RemoteSession | None


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _ensure_lease_not_expired(lease: WorkspaceLease) -> None:
    if lease.expected_end_at <= _now():
        raise AppError("LEASE_EXPIRED", "Workspace lease has expired", 409)


def resolve_transfer_launch_context(
    session: Session,
    *,
    lease_id: UUID,
    launch_reference: str,
    guacamole_session_id: str | None = None,
    now: datetime | None = None,
) -> TransferLaunchContext:
    """Resolve the single launch predicate shared by transfer endpoints.

    The resolver deliberately does not accept a caller-supplied URL or a
    cached policy.  A pending intent must still be inside its authorization
    window; a connected intent instead requires a live RemoteSession and is
    allowed to outlive the original handoff expiry.  Terminal or mismatched
    contexts fail closed with stable reason codes.
    """

    current_value = now or _now()
    current = (
        current_value.astimezone(timezone.utc).replace(tzinfo=None)
        if current_value.tzinfo is not None
        else current_value
    )
    lease = session.get(WorkspaceLease, lease_id)
    if lease is None:
        raise AppError("LEASE_TRANSFER_NOT_ACTIVE", "Workspace lease is not active", 409)
    if lease.status not in ACTIVE_LEASE_STATUSES or lease.expected_end_at <= current:
        raise AppError("LEASE_TRANSFER_NOT_ACTIVE", "Workspace lease is not active", 409)
    intent = session.scalar(
        select(GuacamoleLaunchIntent).where(
            GuacamoleLaunchIntent.lease_id == lease.id,
            GuacamoleLaunchIntent.launch_reference == launch_reference,
        )
    )
    if intent is None or intent.status in {
        GuacamoleLaunchIntentStatus.FAILED,
        GuacamoleLaunchIntentStatus.EXPIRED,
    }:
        raise AppError("GUACAMOLE_LAUNCH_NOT_ACTIVE", "Guacamole launch is not active", 409)
    if intent.status == GuacamoleLaunchIntentStatus.PENDING:
        if intent.expires_at <= current or guacamole_session_id is not None:
            raise AppError("GUACAMOLE_LAUNCH_NOT_ACTIVE", "Guacamole launch is not active", 409)
        return TransferLaunchContext(lease=lease, intent=intent, remote_session=None)

    # CONNECTED is a session state, not a second handoff window.  Require a
    # live durable session so a revoked/disconnected browser cannot keep the
    # transfer channel alive merely by replaying the old launch reference.
    session_query = select(RemoteSession).where(
        RemoteSession.lease_id == lease.id,
        RemoteSession.disconnected_at.is_(None),
    )
    if guacamole_session_id is not None:
        session_query = session_query.where(
            RemoteSession.guacamole_session_id == guacamole_session_id
        )
    remote_session = session.scalar(session_query)
    if remote_session is None:
        raise AppError(
            "GUACAMOLE_BROWSER_SESSION_REVOKED",
            "Guacamole browser session is not active",
            409,
        )
    return TransferLaunchContext(
        lease=lease,
        intent=intent,
        remote_session=remote_session,
    )


def _audit(
    session: Session,
    *,
    actor_user_id: UUID | None,
    action: str,
    object_type: str,
    object_id: UUID | None,
    result: str = "SUCCESS",
    source_ip: str | None = None,
    summary: dict[str, object] | None = None,
) -> None:
    session.add(
        AuditLog(
            actor_user_id=actor_user_id,
            action=action,
            object_type=object_type,
            object_id=object_id,
            result=result,
            source_ip=source_ip,
            change_summary=summary,
        )
    )


def _error_for_provider(reason: GuacamoleFailureReason) -> AppError:
    if reason == GuacamoleFailureReason.NOT_CONFIGURED:
        return AppError("GUACAMOLE_NOT_CONFIGURED", "Guacamole is not configured", 503)
    if reason == GuacamoleFailureReason.CONFLICT:
        return AppError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
    return AppError("GUACAMOLE_UNAVAILABLE", "Guacamole is temporarily unavailable", 503)


def _record_failure(
    session: Session,
    *,
    actor_user_id: UUID | None,
    action: str,
    object_type: str,
    object_id: UUID | None,
    source_ip: str | None,
    error: AppError,
) -> None:
    session.rollback()
    _audit(
        session,
        actor_user_id=actor_user_id,
        action=action,
        object_type=object_type,
        object_id=object_id,
        result="FAILURE",
        source_ip=source_ip,
        summary={"error_code": error.code},
    )
    session.commit()


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _fingerprint(*, connection_id: str, catalog_digest: str | None = None) -> str:
    payload = json.dumps(
        {"catalog_digest": catalog_digest, "connection_id": connection_id},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return _hash(payload)


def _launch_reference(intent_id: UUID) -> str:
    return f"remote-launch:{intent_id}"


def _validate_launch_result(result: GuacamoleLaunch, *, expected_reference: str) -> None:
    if (
        not isinstance(result.launch_reference, str)
        or result.launch_reference.strip() != expected_reference
        or len(result.launch_reference) > 255
    ):
        raise GuacamoleProviderError(GuacamoleFailureReason.MALFORMED_RESPONSE)


def _validate_lease_mapping(
    session: Session,
    *,
    lease: WorkspaceLease,
    instance: WorkspaceInstance,
    require_enabled: bool = True,
) -> RemoteEnvironment:
    environment = session.scalar(
        select(RemoteEnvironment)
        .where(RemoteEnvironment.id == lease.remote_environment_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if environment is None:
        raise AppError("REMOTE_ENVIRONMENT_NOT_FOUND", "Remote environment is not available", 404)
    if require_enabled and environment.status != RemoteEnvironmentStatus.ENABLED:
        raise AppError(
            "REMOTE_ENVIRONMENT_NOT_ENABLED",
            "Remote environment is not enabled",
            409,
        )
    if not asset_is_member(session, environment, instance, for_update=True):
        raise AppError(
            "WORKSPACE_SESSION_INCONSISTENT",
            "Workspace session state requires administrator review",
            409,
        )
    if require_enabled and environment.asset_list_enabled:
        require_admission(instance, environment=environment)
    return environment


def _locked_remote_sessions(session: Session, lease_id: UUID) -> list[RemoteSession]:
    """Lock a lease's sessions in the shared release ordering."""

    return list(
        session.scalars(
            select(RemoteSession)
            .where(RemoteSession.lease_id == lease_id)
            .order_by(RemoteSession.connected_at, RemoteSession.id)
            .with_for_update()
        ).all()
    )


def _validate_external_status(instance: WorkspaceInstance) -> None:
    settings = get_settings()
    if not proxmox_snapshot_is_safe(
        instance,
        now=_now(),
        max_age_seconds=settings.proxmox_snapshot_max_age_seconds,
    ):
        raise AppError(
            "VM_EXTERNAL_STATUS_UNSAFE",
            "Workspace external status is not currently safe",
            409,
        )


def _refresh_disconnected_instance_if_needed(
    session: Session,
    *,
    lease_id: UUID,
    user_id: UUID,
    provider: ProxmoxProvider | None,
    source_ip: str | None,
) -> None:
    """Refresh a disconnected lease's exact VM before creating a new tunnel.

    This is deliberately a two-phase check.  The initial reads identify the
    exact binding without holding a lease/instance lock; the read-only PVE
    request then happens outside the transaction.  ``launch_lease`` re-reads
    and locks the lease before creating the idempotent launch intent, so a
    concurrent release/rebind cannot be turned into a new RDP session.
    """

    session.rollback()
    lease = session.get(WorkspaceLease, lease_id)
    if lease is None or lease.user_id != user_id:
        return
    require_lease_hospital_access(session, lease)
    _ensure_lease_not_expired(lease)
    if lease.status != WorkspaceLeaseStatus.DISCONNECTED:
        return
    active_session = session.scalar(
        select(RemoteSession.id).where(
            RemoteSession.lease_id == lease.id,
            RemoteSession.disconnected_at.is_(None),
        )
    )
    pending_intent = session.scalar(
        select(GuacamoleLaunchIntent.id).where(
            GuacamoleLaunchIntent.lease_id == lease.id,
            GuacamoleLaunchIntent.status == GuacamoleLaunchIntentStatus.PENDING,
        )
    )
    if active_session is not None or pending_intent is not None:
        return
    instance = session.get(WorkspaceInstance, lease.workspace_instance_id)
    if instance is None:
        return
    environment = session.get(RemoteEnvironment, lease.remote_environment_id)
    if environment is not None and environment.asset_list_enabled and not asset_is_member(
        session, environment, instance
    ):
        return
    settings = get_settings()
    if proxmox_snapshot_is_safe(
        instance,
        now=_now(),
        max_age_seconds=settings.proxmox_snapshot_max_age_seconds,
    ):
        return
    # A fresh non-RUNNING observation is already a fail-closed fact; do not
    # repeatedly query PVE for a stopped/paused/unknown VM.  Only a missing or
    # expired observation gets the bounded read-only refresh.
    if (
        instance.proxmox_last_synced_at is not None
        and instance.proxmox_last_synced_at
        >= _now() - timedelta(seconds=settings.proxmox_snapshot_max_age_seconds)
    ):
        return
    if provider is None:
        return
    instance_id = instance.id
    session.rollback()
    try:
        refresh_workspace_instance(
            session,
            instance_id=instance_id,
            actor_user_id=user_id,
            provider=provider,
            trigger="GUACAMOLE",
            service_actor="GUACAMOLE",
            timeout_seconds=settings.proxmox_timeout_seconds,
            source_ip=source_ip,
        )
    except AppError as error:
        if error.code.startswith("PROXMOX_"):
            raise AppError(
                "VM_EXTERNAL_STATUS_UNSAFE",
                "Workspace external status is not currently safe",
                409,
            ) from error
        raise


def _launch_expiry(lease: WorkspaceLease) -> datetime:
    settings = get_settings()
    return min(
        lease.expected_end_at,
        _now() + timedelta(seconds=settings.guacamole_launch_ttl_seconds),
    )


def _queue_revoke(
    session: Session,
    *,
    lease_id: UUID,
    launch_reference: str,
    reason: str,
    force_requeue: bool = False,
    required_for_release: bool = False,
    release_generation: int | None = None,
) -> None:
    """Insert one post-commit Gateway revoke command for a launch reference."""

    existing = session.scalar(
        select(GuacamoleRevokeOutbox)
        .where(
            GuacamoleRevokeOutbox.lease_id == lease_id,
            GuacamoleRevokeOutbox.launch_reference == launch_reference,
        )
        .with_for_update()
    )
    if existing is None:
        session.add(
            GuacamoleRevokeOutbox(
                lease_id=lease_id,
                launch_reference=launch_reference,
                reason=reason,
                status="READY",
                attempts=0,
                next_attempt_at=_now(),
                required_for_release=required_for_release,
                release_generation=release_generation,
            )
        )
    elif required_for_release:
        if (
            existing.required_for_release
            and existing.release_generation is not None
            and existing.release_generation != release_generation
        ):
            # A prior release fence is historical evidence.  It must not be
            # rearmed by a later scan; a lease with an active current fact
            # remains fenced by that fact until its own current reference is
            # delivered or witnessed.
            return
        same_current_fence = (
            existing.required_for_release
            and release_generation is not None
            and existing.release_generation == release_generation
        )
        if same_current_fence:
            # Repeated expiry scans must not silently re-arm a current
            # generation DEAD_LETTER.  The administrator retry endpoint owns
            # that explicit transition; a current negative result remains
            # fail-closed for this generation.
            return
        # A historical reconnect cleanup can leave a DEAD_LETTER row for the
        # same launch reference.  A later release owns a new durable fence and
        # may re-arm that exact row, but only through this controlled path.
        existing.required_for_release = True
        existing.release_generation = release_generation
        existing.reason = reason
        if existing.status in {"DEAD_LETTER", "RETRYABLE"}:
            existing.status = "READY"
            existing.attempts = 0
            existing.rearm_count += 1
            existing.lease_owner = None
            existing.lease_expires_at = None
            existing.next_attempt_at = _now()
            existing.last_error_code = None
            _audit(
                session,
                actor_user_id=None,
                action="GUACAMOLE_REVOKE_REARMED",
                object_type="GUACAMOLE_REVOKE_OUTBOX",
                object_id=existing.id,
                summary={
                    "rearm_count": existing.rearm_count,
                    "reason": reason,
                },
            )
    elif force_requeue:
        # A release worker may have delivered the first revoke while the
        # provider launch call was still in flight.  Reset the durable command
        # with owner fencing so the post-launch compensation is delivered too.
        existing.status = "READY"
        existing.lease_owner = None
        existing.lease_expires_at = None
        existing.next_attempt_at = _now()
        existing.last_error_code = None


def has_pending_launch_claims(session: Session, lease_id: UUID) -> bool:
    """Return whether an unconsumed Gateway claim blocks ordinary release."""

    claim = session.scalar(
        select(GuacamoleLaunchClaim.id)
        .where(
            GuacamoleLaunchClaim.lease_id == lease_id,
            GuacamoleLaunchClaim.state == "AUTHORIZED",
            GuacamoleLaunchClaim.claim_expires_at > _now(),
        )
        .with_for_update()
    )
    return claim is not None


def cancel_guacamole_facts(
    session: Session,
    *,
    lease_id: UUID,
    reason: str,
    cancel_connected: bool = False,
    preserve_committed_handoff: bool = False,
    required_for_release: bool = False,
    release_generation: int | None = None,
    collaboration_stop_operation_id: UUID | None = None,
) -> None:
    """Cancel claims/intents and queue Gateway revokes in the caller transaction.

    The caller must already hold the lease row lock.  No network call is made
    here; the outbox is delivered after commit by a dedicated worker.
    """

    if required_for_release and release_generation is None:
        lease = session.get(WorkspaceLease, lease_id)
        release_generation = lease.release_generation if lease is not None else None

    claims = session.scalars(
        select(GuacamoleLaunchClaim)
        .where(GuacamoleLaunchClaim.lease_id == lease_id)
        .with_for_update()
    ).all()
    intent_rows = session.scalars(
        select(GuacamoleLaunchIntent)
        .where(GuacamoleLaunchIntent.lease_id == lease_id)
        .with_for_update()
    ).all()
    latest_disconnect = None
    active_session_exists = False
    historical_references: set[str] = set()
    if required_for_release:
        active_session_exists = (
            session.scalar(
                select(RemoteSession.id).where(
                    RemoteSession.lease_id == lease_id,
                    RemoteSession.disconnected_at.is_(None),
                )
            )
            is not None
        )
        latest_disconnect = session.scalar(
            select(RemoteSession.disconnected_at)
            .where(
                RemoteSession.lease_id == lease_id,
                RemoteSession.disconnected_at.is_not(None),
            )
            .order_by(RemoteSession.disconnected_at.desc())
            .limit(1)
        )
        historical_references = set(
            session.scalars(
                select(GuacamoleRevokeOutbox.launch_reference).where(
                    GuacamoleRevokeOutbox.lease_id == lease_id,
                    GuacamoleRevokeOutbox.required_for_release.is_(False),
                )
            ).all()
        )
    references: set[str] = set()
    committed_references: set[str] = set()
    for claim in claims:
        if claim.state in {"AUTHORIZED", "COMMITTED", "CONSUMED"}:
            is_historical_fact = (
                required_for_release
                and latest_disconnect is not None
                and not active_session_exists
                and claim.launch_reference in historical_references
                and claim.created_at <= latest_disconnect
            )
            if is_historical_fact:
                # A previous disconnect already created the housekeeping row
                # for this launch reference.  Do not promote that historical
                # revoke into the new release fence; stale active claim rows
                # are closed here so they cannot strand the lease.
                claim.state = "CANCELLED"
                continue
            if not (preserve_committed_handoff and claim.state in {"COMMITTED", "CONSUMED"}):
                claim.state = "CANCELLED"
            elif claim.state in {"COMMITTED", "CONSUMED"}:
                committed_references.add(claim.launch_reference)
            references.add(claim.launch_reference)
    for intent in intent_rows:
        is_historical_fact = (
            required_for_release
            and latest_disconnect is not None
            and not active_session_exists
            and intent.launch_reference in historical_references
            and intent.updated_at <= latest_disconnect
        )
        if is_historical_fact:
            if intent.status in {
                GuacamoleLaunchIntentStatus.PENDING,
                GuacamoleLaunchIntentStatus.CONNECTED,
            }:
                intent.status = GuacamoleLaunchIntentStatus.EXPIRED
            continue
        preserve_intent = preserve_committed_handoff and (
            intent.status == GuacamoleLaunchIntentStatus.CONNECTED
            or intent.launch_reference in committed_references
        )
        if intent.status in {
            GuacamoleLaunchIntentStatus.PENDING,
            GuacamoleLaunchIntentStatus.FAILED,
        } or (cancel_connected and intent.status == GuacamoleLaunchIntentStatus.CONNECTED):
            if not preserve_intent:
                intent.status = GuacamoleLaunchIntentStatus.EXPIRED
            references.add(intent.launch_reference)
    if cancel_connected and reason in {
        "USER_DISCONNECT", "LEASE_RELEASED", "FORCE_RELEASED", "LEASE_EXPIRED",
    }:
        from app.collaboration.service import request_stop

        lease = session.get(WorkspaceLease, lease_id)
        if lease is not None:
            collaboration = request_stop(session, lease, collaboration_stop_operation_id)
            if collaboration is not None:
                references.add(collaboration.launch_reference)
    for reference in references:
        _queue_revoke(
            session,
            lease_id=lease_id,
            launch_reference=reference,
            reason=reason,
            required_for_release=required_for_release,
            release_generation=release_generation,
        )


def _intent_result(lease: WorkspaceLease, intent: GuacamoleLaunchIntent) -> GuacamoleLaunchResult:
    return GuacamoleLaunchResult(lease=lease, intent=intent)


def _replay_intent(
    session: Session,
    *,
    lease: WorkspaceLease,
    intent: GuacamoleLaunchIntent,
    user_id: UUID,
    source_ip: str | None,
) -> GuacamoleLaunchResult:
    if intent.status == GuacamoleLaunchIntentStatus.FAILED:
        code = intent.last_error_code or "GUACAMOLE_UNAVAILABLE"
        raise AppError(code, "Guacamole launch did not complete", 503)
    if intent.status == GuacamoleLaunchIntentStatus.EXPIRED or intent.expires_at <= _now():
        intent.status = GuacamoleLaunchIntentStatus.EXPIRED
        _audit(
            session,
            actor_user_id=user_id,
            action="GUACAMOLE_LAUNCH_EXPIRED",
            object_type="GUACAMOLE_LAUNCH_INTENT",
            object_id=intent.id,
            source_ip=source_ip,
            summary={"lease_id": str(lease.id)},
        )
        session.commit()
        raise AppError("GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409)
    _audit(
        session,
        actor_user_id=user_id,
        action="GUACAMOLE_LAUNCH_REPLAYED",
        object_type="GUACAMOLE_LAUNCH_INTENT",
        object_id=intent.id,
        source_ip=source_ip,
        summary={"lease_id": str(lease.id), "status": intent.status.value},
    )
    session.commit()
    return _intent_result(lease, intent)


def _mark_intent_failed(
    session: Session,
    *,
    intent_id: UUID,
    lease_id: UUID,
    user_id: UUID,
    source_ip: str | None,
    error: AppError,
) -> None:
    session.rollback()
    intent = session.get(GuacamoleLaunchIntent, intent_id)
    if intent is not None and intent.status == GuacamoleLaunchIntentStatus.PENDING:
        intent.status = GuacamoleLaunchIntentStatus.FAILED
        intent.last_error_code = error.code
        _audit(
            session,
            actor_user_id=user_id,
            action="GUACAMOLE_LAUNCH_FAILED",
            object_type="GUACAMOLE_LAUNCH_INTENT",
            object_id=intent.id,
            result="FAILURE",
            source_ip=source_ip,
            summary={"lease_id": str(lease_id), "error_code": error.code},
        )
        session.commit()


def _execute_provider_launch(
    session: Session,
    *,
    lease: WorkspaceLease,
    intent: GuacamoleLaunchIntent,
    user_id: UUID,
    provider: GuacamoleProvider,
    source_ip: str | None,
    audit_action: str,
) -> GuacamoleLaunchResult:
    """Call the provider using the already-persisted idempotency reference."""

    intent_id, lease_id = intent.id, lease.id
    try:
        result = provider.launch(
            connection_id=intent.connection_id,
            lease_id=lease.id,
            launch_reference=intent.launch_reference,
            expires_at=intent.expires_at,
            catalog_digest=intent.catalog_digest,
            collaboration_tracking=intent.collaboration_tracking,
        )
        _validate_launch_result(result, expected_reference=intent.launch_reference)
    except GuacamoleProviderError as exc:
        error = _error_for_provider(exc.reason)
        _mark_intent_failed(
            session,
            intent_id=intent_id,
            lease_id=lease_id,
            user_id=user_id,
            source_ip=source_ip,
            error=error,
        )
        raise error from exc
    except Exception as exc:
        error = AppError("GUACAMOLE_UNAVAILABLE", "Guacamole is temporarily unavailable", 503)
        _mark_intent_failed(
            session,
            intent_id=intent_id,
            lease_id=lease_id,
            user_id=user_id,
            source_ip=source_ip,
            error=error,
        )
        raise error from exc

    session.rollback()
    scope_error: AppError | None = None
    scope_enforced = hospital_access_enforced()
    lease_state: WorkspaceLease | None
    if scope_enforced:
        lock_hospital_access(session)
        lease_state = _locked_lease(session, lease_id)
        try:
            require_lease_hospital_access(session, lease_state, locked=True)
        except AppError as error:
            if error.code != "HOSPITAL_ACCESS_DENIED":
                raise
            scope_error = error
        persisted = session.scalar(
            select(GuacamoleLaunchIntent)
            .where(GuacamoleLaunchIntent.id == intent_id)
            .with_for_update()
        )
    else:
        persisted = session.get(GuacamoleLaunchIntent, intent_id)
        lease_state = session.get(WorkspaceLease, lease_id)
    should_revoke = (
        scope_error is not None
        or persisted is None
        or lease_state is None
        or lease_state.status
        in {
            WorkspaceLeaseStatus.RELEASING,
            WorkspaceLeaseStatus.RELEASED,
            WorkspaceLeaseStatus.FORCE_RELEASED,
            WorkspaceLeaseStatus.EXPIRED,
        }
        or persisted.status == GuacamoleLaunchIntentStatus.EXPIRED
        or (persisted is not None and persisted.expires_at <= _now())
        or (lease_state is not None and lease_state.expected_end_at <= _now())
    )
    if should_revoke and not scope_enforced:
        # Provider I/O ran outside all database locks.  Reacquire the common
        # lease -> instance order before writing the compensating revoke so a
        # release/slot transition cannot race this post-launch cleanup.
        lease_state = _locked_lease(session, lease_id)
        lease = lease_state
        persisted = session.get(GuacamoleLaunchIntent, intent_id)
        should_revoke = (
            persisted is None
            or lease_state.status
            in {
                WorkspaceLeaseStatus.RELEASING,
                WorkspaceLeaseStatus.RELEASED,
                WorkspaceLeaseStatus.FORCE_RELEASED,
                WorkspaceLeaseStatus.EXPIRED,
            }
            or persisted.status == GuacamoleLaunchIntentStatus.EXPIRED
            or persisted.expires_at <= _now()
            or lease_state.expected_end_at <= _now()
        )
    if should_revoke:
        expired_by_lease = lease_state is not None and lease_state.expected_end_at <= _now()
        if persisted is not None:
            persisted.status = GuacamoleLaunchIntentStatus.EXPIRED
            _queue_revoke(
                session,
                lease_id=lease_id,
                launch_reference=persisted.launch_reference,
                reason="LEASE_EXPIRED" if expired_by_lease else "FORCE_RELEASED",
                force_requeue=True,
            )
        session.commit()
        if scope_error is not None:
            raise scope_error
        raise AppError(
            "LEASE_EXPIRED" if expired_by_lease else "GUACAMOLE_LAUNCH_EXPIRED",
            "Workspace lease has expired" if expired_by_lease else "Guacamole launch has expired",
            409,
        )
    if persisted is None or persisted.status != GuacamoleLaunchIntentStatus.PENDING:
        raise AppError("GUACAMOLE_LAUNCH_STATE_LOST", "Guacamole launch state is unavailable", 503)
    _audit(
        session,
        actor_user_id=user_id,
        action=audit_action,
        object_type="GUACAMOLE_LAUNCH_INTENT",
        object_id=persisted.id,
        source_ip=source_ip,
        summary={"lease_id": str(lease.id), "status": persisted.status.value},
    )
    session.commit()
    return _intent_result(lease, persisted)


def _retry_failed_intent(
    session: Session,
    *,
    lease: WorkspaceLease,
    intent: GuacamoleLaunchIntent,
    user_id: UUID,
    provider: GuacamoleProvider,
    source_ip: str | None,
) -> GuacamoleLaunchResult:
    """Retry a failed provider call with the same key and launch reference."""

    if intent.expires_at <= _now():
        intent.status = GuacamoleLaunchIntentStatus.EXPIRED
        _audit(
            session,
            actor_user_id=user_id,
            action="GUACAMOLE_LAUNCH_EXPIRED",
            object_type="GUACAMOLE_LAUNCH_INTENT",
            object_id=intent.id,
            source_ip=source_ip,
            summary={"lease_id": str(lease.id)},
        )
        session.commit()
        raise AppError("GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409)
    settings = get_settings()
    if intent.attempts >= settings.guacamole_launch_max_attempts:
        raise AppError("GUACAMOLE_RETRY_LIMIT", "Guacamole launch retry limit reached", 409)
    if intent.collaboration_tracking:
        from app.collaboration.service import launch_tracking_allowed

        instance = session.get(WorkspaceInstance, lease.workspace_instance_id)
        if instance is None or not launch_tracking_allowed(session, lease):
            raise AppError(
                "COLLABORATION_LAUNCH_DISABLED",
                "Collaboration is unavailable for this launch",
                409,
            )
        _validate_external_status(instance)
    intent.status = GuacamoleLaunchIntentStatus.PENDING
    intent.last_error_code = None
    intent.attempts += 1
    session.commit()
    return _execute_provider_launch(
        session,
        lease=lease,
        intent=intent,
        user_id=user_id,
        provider=provider,
        source_ip=source_ip,
        audit_action="GUACAMOLE_LAUNCH_RETRIED",
    )


def launch_lease(
    session: Session,
    *,
    lease_id: UUID,
    user_id: UUID,
    idempotency_key: str,
    provider: GuacamoleProvider,
    proxmox_provider: ProxmoxProvider | None = None,
    source_ip: str | None = None,
    catalog_digest: str | None = None,
) -> GuacamoleLaunchResult:
    """Persist an idempotent pending launch; connect event creates the session."""

    intent_id: UUID | None = None
    try:
        key = idempotency_key.strip()
        if not key:
            raise AppError("GUACAMOLE_IDEMPOTENCY_KEY_REQUIRED", "Idempotency key is required", 422)
        _refresh_disconnected_instance_if_needed(
            session,
            lease_id=lease_id,
            user_id=user_id,
            provider=proxmox_provider,
            source_ip=source_ip,
        )
        lock_hospital_access(session)
        assert_new_activity_allowed(session)
        lease = _locked_lease(session, lease_id)
        if lease.user_id != user_id:
            raise AppError("LEASE_FORBIDDEN", "Lease belongs to another user", 403)
        require_lease_hospital_access(session, lease, locked=True)
        _assert_ordinary_admission(session, lease.id)
        _ensure_lease_not_expired(lease)
        if lease.status not in ACTIVE_LEASE_STATUSES:
            raise AppError("LEASE_NOT_ACTIVE", "Lease is no longer active", 409)
        instance = session.get(WorkspaceInstance, lease.workspace_instance_id)
        if instance is None:
            raise AppError("WORKSPACE_NOT_FOUND", "Workspace instance not found", 404)
        _validate_lease_mapping(session, lease=lease, instance=instance)
        if not instance.guacamole_connection_id:
            raise AppError("GUACAMOLE_NOT_CONFIGURED", "Guacamole is not configured", 503)

        key_hash = _hash(key)
        if catalog_digest is not None and not re.fullmatch(r"[0-9a-f]{64}", catalog_digest):
            raise AppError("GUACAMOLE_CATALOG_BINDING_INVALID", "Catalog binding is invalid", 409)
        fingerprint = _fingerprint(
            connection_id=instance.guacamole_connection_id,
            catalog_digest=catalog_digest,
        )
        existing = session.scalar(
            select(GuacamoleLaunchIntent)
            .where(
                GuacamoleLaunchIntent.lease_id == lease.id,
                GuacamoleLaunchIntent.idempotency_key_hash == key_hash,
            )
            .with_for_update()
        )
        if existing is not None:
            if (
                lease.status == WorkspaceLeaseStatus.DISCONNECTED
                and existing.status != GuacamoleLaunchIntentStatus.PENDING
            ):
                # A witnessed disconnect starts a new session generation.  A
                # retry with a key from the previous generation must not
                # replay its CONNECTED/FAILED/EXPIRED intent; the caller must
                # submit a fresh idempotency key.
                raise AppError(
                    "GUACAMOLE_NEW_INTENT_REQUIRED",
                    "A new launch idempotency key is required after disconnect",
                    409,
                )
            if existing.request_fingerprint != fingerprint:
                raise AppError(
                    "GUACAMOLE_IDEMPOTENCY_KEY_REUSED",
                    "Launch idempotency key was used with different parameters",
                    409,
                )
            if existing.status == GuacamoleLaunchIntentStatus.FAILED:
                return _retry_failed_intent(
                    session,
                    lease=lease,
                    intent=existing,
                    user_id=user_id,
                    provider=provider,
                    source_ip=source_ip,
                )
            return _replay_intent(
                session,
                lease=lease,
                intent=existing,
                user_id=user_id,
                source_ip=source_ip,
            )

        active = session.scalar(
            select(RemoteSession)
            .where(
                RemoteSession.lease_id == lease.id,
                RemoteSession.disconnected_at.is_(None),
            )
            .order_by(RemoteSession.connected_at.desc())
        )
        latest_connected = session.scalar(
            select(GuacamoleLaunchIntent)
            .where(
                GuacamoleLaunchIntent.lease_id == lease.id,
                GuacamoleLaunchIntent.status == GuacamoleLaunchIntentStatus.CONNECTED,
            )
            .order_by(GuacamoleLaunchIntent.updated_at.desc())
        )
        pending = session.scalar(
            select(GuacamoleLaunchIntent)
            .where(
                GuacamoleLaunchIntent.lease_id == lease.id,
                GuacamoleLaunchIntent.status == GuacamoleLaunchIntentStatus.PENDING,
            )
            .order_by(GuacamoleLaunchIntent.created_at.desc())
        )
        if active is not None or lease.status == WorkspaceLeaseStatus.IN_USE:
            if latest_connected is None:
                raise AppError(
                    "WORKSPACE_SESSION_INCONSISTENT",
                    "Workspace session state requires administrator review",
                    409,
                )
            return _replay_intent(
                session,
                lease=lease,
                intent=latest_connected,
                user_id=user_id,
                source_ip=source_ip,
            )

        if lease.status == WorkspaceLeaseStatus.DISCONNECTED and pending is None:
            # A new entry after a witnessed disconnect must use a new launch
            # intent and browser session.  Invalidate the old connected
            # intent/claims first so a stale ticket cannot be redeemed while
            # the fresh provider launch is being created.
            cancel_guacamole_facts(
                session,
                lease_id=lease.id,
                reason="NEW_SESSION_AFTER_DISCONNECT",
                cancel_connected=True,
            )
        if pending is not None:
            return _replay_intent(
                session,
                lease=lease,
                intent=pending,
                user_id=user_id,
                source_ip=source_ip,
            )

        failed = session.scalar(
            select(GuacamoleLaunchIntent)
            .where(
                GuacamoleLaunchIntent.lease_id == lease.id,
                GuacamoleLaunchIntent.status == GuacamoleLaunchIntentStatus.FAILED,
            )
            .order_by(GuacamoleLaunchIntent.created_at.desc())
        )
        if failed is not None:
            if failed.expires_at <= _now():
                failed.status = GuacamoleLaunchIntentStatus.EXPIRED
                _audit(
                    session,
                    actor_user_id=user_id,
                    action="GUACAMOLE_LAUNCH_EXPIRED",
                    object_type="GUACAMOLE_LAUNCH_INTENT",
                    object_id=failed.id,
                    source_ip=source_ip,
                    summary={"lease_id": str(lease.id)},
                )
                session.commit()
                raise AppError("GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409)
            else:
                settings = get_settings()
                if failed.attempts >= settings.guacamole_launch_max_attempts:
                    raise AppError(
                        "GUACAMOLE_RETRY_LIMIT",
                        "Guacamole launch retry limit reached",
                        409,
                    )
                raise AppError(
                    "GUACAMOLE_RETRY_REQUIRED",
                    "Retry the original Guacamole idempotency key",
                    409,
                )

        _validate_external_status(instance)
        from app.collaboration.service import launch_tracking_allowed

        intent = GuacamoleLaunchIntent(
            lease_id=lease.id,
            idempotency_key_hash=key_hash,
            request_fingerprint=fingerprint,
            connection_id=instance.guacamole_connection_id,
            catalog_digest=catalog_digest,
            collaboration_tracking=(
                catalog_digest is None and launch_tracking_allowed(session, lease)
            ),
            # A unique provisional value avoids cross-lease collisions on the
            # unique launch_reference constraint before the generated intent
            # UUID is available after flush.
            launch_reference=f"pending:{uuid4()}",
            status=GuacamoleLaunchIntentStatus.PENDING,
            attempts=1,
            expires_at=_launch_expiry(lease),
        )
        session.add(intent)
        session.flush()
        intent.launch_reference = _launch_reference(intent.id)
        intent_id = intent.id
        session.commit()
        return _execute_provider_launch(
            session,
            lease=lease,
            intent=intent,
            user_id=user_id,
            provider=provider,
            source_ip=source_ip,
            audit_action="GUACAMOLE_LAUNCH_CREATED",
        )
    except AppError as error:
        if intent_id is None or error.code not in {
            "GUACAMOLE_UNAVAILABLE",
            "GUACAMOLE_NOT_CONFIGURED",
            "GUACAMOLE_SESSION_CONFLICT",
        }:
            _record_failure(
                session,
                actor_user_id=user_id,
                action="GUACAMOLE_LAUNCH_REJECTED",
                object_type="WORKSPACE_LEASE",
                object_id=lease_id,
                source_ip=source_ip,
                error=error,
            )
        raise


def _assert_ordinary_admission(session: Session, lease_id: UUID) -> None:
    from app.collaboration.service import admission_fenced

    if admission_fenced(session, lease_id):
        raise AppError("COLLABORATION_CONNECTION_REQUIRED", "Use the collaboration connection", 409)


def _require_endpoint_contract(
    session: Session, lease: WorkspaceLease, endpoint_contract: str | None
) -> None:
    """An old Gateway/extension pair must never receive an AUTO handoff.

    The Gateway advertises its live endpoint requirement on the authenticated
    control channel, not from a browser field. Recheck before either idempotent
    return, including a commit of a claim created on a different Gateway.
    """
    from app.workspaces.network import AssetNetwork

    policy = session.get(
        AssetNetwork, lease.workspace_instance_id, with_for_update=True, populate_existing=True
    )
    if policy is None or policy.mode == "MANUAL":
        return
    if policy.mode != "AUTO" or endpoint_contract != "live-v1":
        raise AppError(
            "GUACAMOLE_SESSION_CONFLICT", "Live desktop address contract required", 409
        )


def authorize_launch_claim(
    session: Session,
    *,
    lease_id: UUID,
    launch_reference: str,
    redeem_attempt_id: UUID,
    operation: str,
    endpoint_contract: str | None = None,
) -> GuacamoleAuthorizationResult:
    """Issue an API-owned one-time Gateway control claim.

    This endpoint is internal to the Gateway/API control plane.  It deliberately
    does not return connection credentials or browser tickets; the Gateway owns
    those opaque handoff values.
    """

    if operation not in CLAIM_OPERATIONS:
        raise AppError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
    lock_hospital_access(session)
    assert_new_activity_allowed(session)
    lease = _locked_lease(session, lease_id)
    require_lease_hospital_access(session, lease, locked=True)
    _assert_ordinary_admission(session, lease.id)
    _ensure_lease_not_expired(lease)
    _require_endpoint_contract(session, lease, endpoint_contract)
    instance = session.get(WorkspaceInstance, lease.workspace_instance_id)
    if instance is None:
        raise AppError("WORKSPACE_NOT_FOUND", "Workspace instance not found", 404)
    _validate_lease_mapping(session, lease=lease, instance=instance)
    intent = session.scalar(
        select(GuacamoleLaunchIntent)
        .where(
            GuacamoleLaunchIntent.lease_id == lease.id,
            GuacamoleLaunchIntent.launch_reference == launch_reference,
        )
        .with_for_update()
    )
    if intent is None or intent.expires_at <= _now():
        raise AppError("GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409)
    expected_intent_status = (
        GuacamoleLaunchIntentStatus.PENDING
        if operation == "INITIAL_REDEEM"
        else GuacamoleLaunchIntentStatus.CONNECTED
    )
    expected_lease_status = (
        {WorkspaceLeaseStatus.LEASED, WorkspaceLeaseStatus.DISCONNECTED}
        if operation == "INITIAL_REDEEM"
        else {WorkspaceLeaseStatus.DISCONNECTED}
    )
    if intent.status != expected_intent_status or lease.status not in expected_lease_status:
        raise AppError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
    if operation == "RECONNECT":
        active_session = session.scalar(
            select(RemoteSession.id)
            .where(
                RemoteSession.lease_id == lease.id,
                RemoteSession.disconnected_at.is_(None),
            )
            .with_for_update()
        )
        if active_session is not None:
            raise AppError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)

    existing = session.scalar(
        select(GuacamoleLaunchClaim)
        .where(
            GuacamoleLaunchClaim.launch_reference == launch_reference,
            GuacamoleLaunchClaim.redeem_attempt_id == redeem_attempt_id,
            GuacamoleLaunchClaim.operation == operation,
        )
        .with_for_update()
    )
    if existing is not None:
        if existing.lease_id != lease.id:
            raise AppError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
        if existing.claim_expires_at <= _now() or existing.state not in {
            "AUTHORIZED",
            "COMMITTED",
        }:
            raise AppError("GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409)
        return GuacamoleAuthorizationResult(claim=existing, lease=lease, intent=intent)

    active_claim = session.scalar(
        select(GuacamoleLaunchClaim)
        .where(
            GuacamoleLaunchClaim.launch_reference == launch_reference,
            GuacamoleLaunchClaim.operation == operation,
            GuacamoleLaunchClaim.state.in_(("AUTHORIZED", "COMMITTED")),
            GuacamoleLaunchClaim.claim_expires_at > _now(),
        )
        .with_for_update()
    )
    if active_claim is not None:
        raise AppError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
    settings = get_settings()
    claim = GuacamoleLaunchClaim(
        lease_id=lease.id,
        launch_reference=launch_reference,
        redeem_attempt_id=redeem_attempt_id,
        operation=operation,
        state="AUTHORIZED",
        claim_expires_at=min(
            intent.expires_at,
            _now() + timedelta(seconds=settings.guacamole_redeem_claim_ttl_seconds),
        ),
    )
    session.add(claim)
    session.flush()
    _audit(
        session,
        actor_user_id=None,
        action="GUACAMOLE_CLAIM_AUTHORIZED",
        object_type="GUACAMOLE_LAUNCH_CLAIM",
        object_id=claim.id,
        summary={"lease_id": str(lease.id), "operation": operation},
    )
    session.commit()
    return GuacamoleAuthorizationResult(claim=claim, lease=lease, intent=intent)


def commit_launch_claim(
    session: Session,
    *,
    authorization_id: UUID,
    lease_id: UUID,
    launch_reference: str,
    browser_session_digest: str,
    endpoint_contract: str | None = None,
) -> GuacamoleAuthorizationResult:
    """Commit exactly one Gateway-created browser session digest."""

    lock_hospital_access(session)
    assert_new_activity_allowed(session)
    lease = _locked_lease(session, lease_id)
    require_lease_hospital_access(session, lease, locked=True)
    _assert_ordinary_admission(session, lease.id)
    _ensure_lease_not_expired(lease)
    _require_endpoint_contract(session, lease, endpoint_contract)
    environment = session.get(RemoteEnvironment, lease.remote_environment_id)
    if environment is not None and environment.asset_list_enabled:
        instance = session.get(WorkspaceInstance, lease.workspace_instance_id)
        if instance is None:
            raise AppError("WORKSPACE_NOT_FOUND", "Workspace instance not found", 404)
        _validate_lease_mapping(session, lease=lease, instance=instance)
    intent = session.scalar(
        select(GuacamoleLaunchIntent)
        .where(
            GuacamoleLaunchIntent.lease_id == lease.id,
            GuacamoleLaunchIntent.launch_reference == launch_reference,
        )
        .with_for_update()
    )
    claim = session.scalar(
        select(GuacamoleLaunchClaim)
        .where(GuacamoleLaunchClaim.id == authorization_id)
        .with_for_update()
    )
    if (
        intent is None
        or claim is None
        or claim.lease_id != lease.id
        or claim.launch_reference != launch_reference
    ):
        raise AppError("GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409)
    if claim.state == "COMMITTED":
        if claim.browser_session_digest != browser_session_digest:
            raise AppError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
        session.commit()
        return GuacamoleAuthorizationResult(claim=claim, lease=lease, intent=intent)
    if (
        claim.state != "AUTHORIZED"
        or claim.claim_expires_at <= _now()
        or intent.expires_at <= _now()
        or lease.status not in {WorkspaceLeaseStatus.LEASED, WorkspaceLeaseStatus.DISCONNECTED}
    ):
        raise AppError("GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409)
    claim.state = "COMMITTED"
    claim.browser_session_digest = browser_session_digest
    _audit(
        session,
        actor_user_id=None,
        action="GUACAMOLE_CLAIM_COMMITTED",
        object_type="GUACAMOLE_LAUNCH_CLAIM",
        object_id=claim.id,
        summary={"lease_id": str(lease.id)},
    )
    session.commit()
    return GuacamoleAuthorizationResult(claim=claim, lease=lease, intent=intent)


def validate_open_claim(
    session: Session, *, authorization_id: UUID, lease_id: UUID, launch_reference: str,
    browser_session_digest: str, operation: str, connection_id: str, catalog_digest: str,
) -> tuple[UUID, datetime]:
    """Only an exact committed, unused claim may open a new physical RDP tunnel."""
    lock_hospital_access(session)
    assert_new_activity_allowed(session)
    lease = _locked_lease(session, lease_id)
    require_lease_hospital_access(session, lease, locked=True)
    _assert_ordinary_admission(session, lease.id)
    instance = session.get(WorkspaceInstance, lease.workspace_instance_id)
    slot = session.get(WorkspaceLeaseSlot, lease.workspace_instance_id, with_for_update=True)
    intent = session.scalar(select(GuacamoleLaunchIntent).where(
        GuacamoleLaunchIntent.lease_id == lease_id,
        GuacamoleLaunchIntent.launch_reference == launch_reference,
    ).with_for_update())
    claim = session.get(GuacamoleLaunchClaim, authorization_id, with_for_update=True)
    if (
        instance is None or slot is None or slot.lease_id != lease_id
        or instance.guacamole_connection_id != connection_id
        or (lease.allocated_proxmox_vm_id is not None
            and lease.allocated_proxmox_vm_id != instance.proxmox_vm_id)
        or lease.disconnect_requested_at is not None
        or lease.status not in {WorkspaceLeaseStatus.LEASED, WorkspaceLeaseStatus.DISCONNECTED}
        or claim is None or claim.state != "COMMITTED" or claim.operation != operation
        or claim.browser_session_digest != browser_session_digest
        or claim.lease_id != lease_id or claim.launch_reference != launch_reference
        or intent is None or intent.connection_id != connection_id
        or (intent.catalog_digest is not None and intent.catalog_digest != catalog_digest)
        or not (
            (operation == "INITIAL_REDEEM" and intent.status == GuacamoleLaunchIntentStatus.PENDING)
            or (operation == "RECONNECT" and intent.status == GuacamoleLaunchIntentStatus.CONNECTED
                and lease.status == WorkspaceLeaseStatus.DISCONNECTED)
        )
        or session.scalar(select(RemoteSession.id).where(
            RemoteSession.lease_id == lease_id, RemoteSession.disconnected_at.is_(None)
        ).with_for_update()) is not None
    ):
        raise AppError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
    _validate_lease_mapping(session, lease=lease, instance=instance)
    deadline = min(lease.expected_end_at, claim.claim_expires_at, intent.expires_at)
    if deadline <= _now():
        raise AppError("GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409)
    return instance.id, deadline


def record_connect_event(
    session: Session,
    *,
    lease_id: UUID,
    connection_id: str,
    launch_reference: str,
    guacamole_session_id: str,
    source_ip: str | None = None,
    event_id: UUID | None = None,
    ticket_digest: str | None = None,
    browser_session_digest: str | None = None,
    canonicalization_version: str | None = None,
    payload_sha256: str | None = None,
) -> GuacamoleEventResult:
    """Create RemoteSession only after an authenticated real connect event."""

    actor_user_id: UUID | None = None
    exact_v1_connect = False
    try:
        lock_hospital_access(session)
        assert_new_activity_allowed(session)
        lease = _locked_lease(session, lease_id)
        actor_user_id = lease.user_id
        v1 = event_id is not None
        # A possible scoped v1 handoff must prove its identity before a clock
        # error can discard an event that is needed to settle its transport.
        check_scope_before_expiry = v1 and hospital_access_enforced() and lease.status in {
            WorkspaceLeaseStatus.LEASED,
            WorkspaceLeaseStatus.DISCONNECTED,
        }
        # A tunnel event that belongs to an already fenced RELEASING handoff
        # is still accepted so its disconnect event can provide the positive
        # witness.  Any connect event for a lease that has not entered that
        # release state is a new/late entry and must obey the expiry fence.
        if lease.status != WorkspaceLeaseStatus.RELEASING and not check_scope_before_expiry:
            _ensure_lease_not_expired(lease)
        instance = session.get(WorkspaceInstance, lease.workspace_instance_id)
        if instance is None:
            raise AppError("WORKSPACE_NOT_FOUND", "Workspace instance not found", 404)
        _validate_lease_mapping(session, lease=lease, instance=instance)
        locked_sessions: list[RemoteSession] = []
        if (
            v1
            and lease.status == WorkspaceLeaseStatus.RELEASING
            and (lease.release_generation is None or lease.release_binding_fingerprint is None)
        ):
            raise AppError("EVENT_STATE_UNKNOWN", "Release fence state is unknown", 503)
        if v1:
            assert event_id is not None
            if (
                ticket_digest is None
                or browser_session_digest is None
                or canonicalization_version != "v1"
                or payload_sha256 is None
            ):
                raise AppError("EVENT_SCHEMA_VERSION_REQUIRED", "v1 event schema is required", 422)
            assert ticket_digest is not None
            assert browser_session_digest is not None
            assert payload_sha256 is not None
            _body, expected_hash = _canonical_event_payload(
                event_id=event_id,
                event_type="CONNECT",
                lease_id=lease.id,
                connection_id=connection_id,
                launch_reference=launch_reference,
                guacamole_session_id=guacamole_session_id,
                ticket_digest=ticket_digest,
                browser_session_digest=browser_session_digest,
            )
            if payload_sha256 != expected_hash:
                raise AppError("EVENT_PAYLOAD_CONFLICT", "Event payload conflicts", 409)
            _assert_event_semantic_identity(
                session,
                event_id=event_id,
                event_type="CONNECT",
                lease_id=lease.id,
                launch_reference=launch_reference,
                guacamole_session_id=guacamole_session_id,
            )
            receipt = _load_event_receipt(
                session,
                event_id=event_id,
                event_type="CONNECT",
                lease_id=lease.id,
                connection_id=connection_id,
                launch_reference=launch_reference,
                guacamole_session_id=guacamole_session_id,
                ticket_digest=ticket_digest,
                browser_session_digest=browser_session_digest,
                payload_sha256=payload_sha256,
            )
            if receipt is not None:
                if check_scope_before_expiry:
                    _ensure_lease_not_expired(lease)
                locked_sessions = _locked_remote_sessions(session, lease.id)
                replay = next(
                    (item for item in locked_sessions if item.id == receipt.remote_session_id),
                    None,
                )
                intent_replay = session.scalar(
                    select(GuacamoleLaunchIntent).where(
                        GuacamoleLaunchIntent.lease_id == lease.id,
                        GuacamoleLaunchIntent.launch_reference == launch_reference,
                    )
                )
                if replay is None or intent_replay is None:
                    raise AppError("EVENT_STATE_UNKNOWN", "Remote event state is unknown", 503)
                return GuacamoleEventResult(
                    lease=lease,
                    intent=intent_replay,
                    remote_session=replay,
                    replayed=True,
                    accepted_release_generation=receipt.accepted_release_generation,
                    current_release_generation=lease.release_generation,
                )
        _assert_ordinary_admission(session, lease.id)
        if (
            v1
            and session.scalar(
                select(GuacamoleEventReceipt.event_id)
                .where(
                    GuacamoleEventReceipt.event_type == "DISCONNECT",
                    GuacamoleEventReceipt.lease_id == lease.id,
                    GuacamoleEventReceipt.launch_reference == launch_reference,
                    GuacamoleEventReceipt.guacamole_session_id == guacamole_session_id,
                    GuacamoleEventReceipt.status == "COMMITTED",
                )
                .with_for_update()
            )
            is not None
        ):
            raise AppError(
                "REMOTE_EVENT_AFTER_TERMINAL_DISCONNECT",
                "Connect arrived after terminal disconnect",
                409,
            )
        locked_sessions = _locked_remote_sessions(session, lease.id)
        if (
            not instance.guacamole_connection_id
            or connection_id != instance.guacamole_connection_id
            or not launch_reference.strip()
            or not guacamole_session_id.strip()
            or len(guacamole_session_id) > 255
        ):
            raise AppError("REMOTE_EVENT_UNAUTHORIZED", "Remote event is not authorized", 401)
        intent = session.scalar(
            select(GuacamoleLaunchIntent)
            .where(
                GuacamoleLaunchIntent.lease_id == lease.id,
                GuacamoleLaunchIntent.launch_reference == launch_reference,
            )
            .with_for_update()
        )
        if intent is None or intent.connection_id != connection_id:
            raise AppError("REMOTE_EVENT_UNAUTHORIZED", "Remote event is not authorized", 401)
        authorized_claims = list(
            session.scalars(
                select(GuacamoleLaunchClaim)
                .where(
                    GuacamoleLaunchClaim.lease_id == lease.id,
                    GuacamoleLaunchClaim.launch_reference == launch_reference,
                    GuacamoleLaunchClaim.state == "COMMITTED",
                )
                .order_by(GuacamoleLaunchClaim.created_at, GuacamoleLaunchClaim.id)
                .with_for_update()
            ).all()
        )
        authorized_claim = authorized_claims[-1] if authorized_claims else None
        if authorized_claim is None and intent.status == GuacamoleLaunchIntentStatus.CONNECTED:
            replay = next(
                (
                    item
                    for item in locked_sessions
                    if item.guacamole_session_id == guacamole_session_id
                ),
                None,
            )
            if replay is not None:
                if v1 and (
                    replay.connection_id != connection_id
                    or replay.launch_reference != launch_reference
                    or replay.ticket_digest != ticket_digest
                    or replay.browser_session_digest != browser_session_digest
                ):
                    # A fresh v1 event may only replay a session whose
                    # immutable Gateway identity matches every authenticated
                    # witness field.  Legacy/v0 rows intentionally have NULL
                    # identity fields and must fail closed here.
                    raise AppError(
                        "REMOTE_EVENT_UNAUTHORIZED", "Remote event is not authorized", 401
                    )
                if check_scope_before_expiry:
                    _ensure_lease_not_expired(lease)
                _audit(
                    session,
                    actor_user_id=actor_user_id,
                    action="GUACAMOLE_CONNECT_EVENT_REPLAYED",
                    object_type="REMOTE_SESSION",
                    object_id=replay.id,
                    source_ip=source_ip,
                    summary={"lease_id": str(lease.id)},
                )
                session.commit()
                return GuacamoleEventResult(lease=lease, intent=intent, remote_session=replay)
        if authorized_claim is None:
            raise AppError("REMOTE_EVENT_UNAUTHORIZED", "Remote event is not authorized", 401)
        if v1 and (
            browser_session_digest is None
            or authorized_claim.browser_session_digest is None
            or authorized_claim.browser_session_digest != browser_session_digest
        ):
            # The Gateway session digest is an authenticated claim fact, not
            # a self-asserted event field.  A missing historical digest is
            # deliberately unusable for a v1 connect, including the delayed
            # connect/reconnect path.
            raise AppError("REMOTE_EVENT_UNAUTHORIZED", "Remote event is not authorized", 401)
        if (
            authorized_claim.claim_expires_at <= _now()
            and lease.status != WorkspaceLeaseStatus.RELEASING
            and not check_scope_before_expiry
        ):
            raise AppError("GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409)
        reconnecting = False
        if intent.status == GuacamoleLaunchIntentStatus.CONNECTED:
            existing = next(
                (
                    item
                    for item in locked_sessions
                    if item.guacamole_session_id == guacamole_session_id
                ),
                None,
            )
            if existing is not None:
                if check_scope_before_expiry:
                    _ensure_lease_not_expired(lease)
                    if authorized_claim.claim_expires_at <= _now():
                        raise AppError(
                            "GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409
                        )
                if authorized_claim.operation == "RECONNECT":
                    # A reconnect claim must create a new remote-session
                    # identity.  Reusing a disconnected tunnel ID would
                    # replay the old session while leaving the new claim
                    # COMMITTED and its lease state unchanged.
                    authorized_claim.state = "CANCELLED"
                    _audit(
                        session,
                        actor_user_id=actor_user_id,
                        action="GUACAMOLE_RECONNECT_SESSION_ID_REUSED",
                        object_type="GUACAMOLE_LAUNCH_CLAIM",
                        object_id=authorized_claim.id,
                        source_ip=source_ip,
                        result="FAILURE",
                        summary={"lease_id": str(lease.id)},
                    )
                    session.commit()
                    raise AppError(
                        "GUACAMOLE_SESSION_CONFLICT",
                        "Guacamole session conflicts",
                        409,
                    )
                if v1 and (
                    existing.connection_id != connection_id
                    or existing.launch_reference != launch_reference
                    or existing.ticket_digest != ticket_digest
                    or existing.browser_session_digest != browser_session_digest
                ):
                    raise AppError(
                        "REMOTE_EVENT_UNAUTHORIZED", "Remote event is not authorized", 401
                    )
                _audit(
                    session,
                    actor_user_id=actor_user_id,
                    action="GUACAMOLE_CONNECT_EVENT_REPLAYED",
                    object_type="REMOTE_SESSION",
                    object_id=existing.id,
                    source_ip=source_ip,
                    summary={"lease_id": str(lease.id)},
                )
                session.commit()
                return GuacamoleEventResult(lease=lease, intent=intent, remote_session=existing)
            active_after_disconnect = next(
                (item for item in locked_sessions if item.disconnected_at is None),
                None,
            )
            if active_after_disconnect is not None:
                raise AppError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
            fenced_reconnect_witness = (
                v1
                and hospital_access_enforced()
                and lease.status == WorkspaceLeaseStatus.RELEASING
                and authorized_claim.operation == "RECONNECT"
            )
            if lease.status != WorkspaceLeaseStatus.DISCONNECTED and not fenced_reconnect_witness:
                raise AppError(
                    "WORKSPACE_SESSION_INCONSISTENT",
                    "Workspace session state requires administrator review",
                    409,
                )
            # A lease may reconnect during the P2-001 grace period.  The
            # launch intent is retained as the idempotent provider entry,
            # while each authenticated connect event creates a new session row.
            reconnecting = True
        if lease.status != WorkspaceLeaseStatus.RELEASING and (
            (not check_scope_before_expiry and intent.expires_at <= _now())
            or (not reconnecting and intent.status != GuacamoleLaunchIntentStatus.PENDING)
        ):
            raise AppError("GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409)
        if lease.status not in {
            WorkspaceLeaseStatus.LEASED,
            WorkspaceLeaseStatus.DISCONNECTED,
            WorkspaceLeaseStatus.RELEASING,
        }:
            raise AppError("LEASE_NOT_ACTIVE", "Lease is no longer active", 409)
        other_active = next(
            (item for item in locked_sessions if item.disconnected_at is None),
            None,
        )
        if other_active is not None:
            raise AppError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
        duplicate = session.scalar(
            select(RemoteSession).where(RemoteSession.guacamole_session_id == guacamole_session_id)
        )
        if duplicate is not None:
            raise AppError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
        # At this point the authenticated v1 payload and durable committed
        # handoff agree on the lease, connection, launch and browser identity.
        exact_v1_connect = v1
        if lease.status != WorkspaceLeaseStatus.RELEASING:
            require_lease_hospital_access(session, lease, locked=True)
            if check_scope_before_expiry:
                _ensure_lease_not_expired(lease)
                if authorized_claim.claim_expires_at <= _now() or intent.expires_at <= _now():
                    raise AppError(
                        "GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409
                    )
        elif lease.release_reason == "hospital_access_revoked" and not v1:
            # A revoked lease can record a late connect only as a v1
            # release witness. Legacy events lack that durable identity.
            raise AppError("EVENT_SCHEMA_VERSION_REQUIRED", "v1 event schema is required", 422)
        remote_session = RemoteSession(
            lease_id=lease.id,
            guacamole_session_id=(
                guacamole_session_id if v1 else guacamole_session_id.strip()
            ),
            connected_at=_now(),
            connect_event_id=event_id if v1 else None,
            connection_id=connection_id if v1 else None,
            launch_reference=launch_reference,
            ticket_digest=ticket_digest if v1 else None,
            browser_session_digest=browser_session_digest if v1 else None,
            # A lease carries its binding snapshot from acquisition, but the
            # per-session release fence is created only when release starts.
            # Copy the pair for a connect that arrives during an already
            # fenced release; leave both NULL for an ordinary active lease.
            release_generation=(
                lease.release_generation
                if v1
                and lease.release_generation is not None
                and lease.release_binding_fingerprint is not None
                else None
            ),
            release_binding_fingerprint=(
                lease.release_binding_fingerprint
                if v1
                and lease.release_generation is not None
                and lease.release_binding_fingerprint is not None
                else None
            ),
        )
        intent.status = GuacamoleLaunchIntentStatus.CONNECTED
        authorized_claim.state = "CONSUMED"
        session.add(remote_session)
        try:
            session.flush()
        except IntegrityError as exc:
            raise AppError(
                "GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409
            ) from exc
        accepted_release_generation = lease.release_generation if v1 else None
        if v1:
            assert event_id is not None
            assert ticket_digest is not None
            assert browser_session_digest is not None
            assert payload_sha256 is not None
            _record_event_receipt(
                session,
                event_id=event_id,
                event_type="CONNECT",
                lease_id=lease.id,
                connection_id=connection_id,
                launch_reference=launch_reference,
                guacamole_session_id=guacamole_session_id,
                ticket_digest=ticket_digest,
                browser_session_digest=browser_session_digest,
                payload_sha256=payload_sha256,
                result_code="GUACAMOLE_CONNECT_RECORDED",
                remote_session_id=remote_session.id,
                accepted_release_generation=accepted_release_generation,
            )
        _audit(
            session,
            actor_user_id=actor_user_id,
            action="GUACAMOLE_CONNECT_EVENT_RECORDED",
            object_type="REMOTE_SESSION",
            object_id=remote_session.id,
            source_ip=source_ip,
            summary={"lease_id": str(lease.id)},
        )
        if lease.status == WorkspaceLeaseStatus.RELEASING:
            session.commit()
            return GuacamoleEventResult(
                lease=lease,
                intent=intent,
                remote_session=remote_session,
                accepted_release_generation=accepted_release_generation,
                current_release_generation=lease.release_generation if v1 else None,
            )
        marked = mark_in_use(session, lease.id, actor_user_id=actor_user_id)
        return GuacamoleEventResult(
            lease=marked,
            intent=intent,
            remote_session=remote_session,
            accepted_release_generation=accepted_release_generation,
            current_release_generation=marked.release_generation if v1 else None,
        )
    except AppError as error:
        if exact_v1_connect and error.code == "HOSPITAL_ACCESS_DENIED":
            # Keep the Gateway's ordered CONNECT/DISCONNECT chain retryable
            # until the release worker can fence this exact transport. No
            # session, receipt or repeated failure audit is committed here.
            session.rollback()
            raise AppError(
                "HOSPITAL_ACCESS_RELEASE_PENDING",
                "The remote session is awaiting its release fence",
                503,
            ) from error
        _record_failure(
            session,
            actor_user_id=actor_user_id,
            action="GUACAMOLE_CONNECT_EVENT_REJECTED",
            object_type="WORKSPACE_LEASE",
            object_id=lease_id,
            source_ip=source_ip,
            error=error,
        )
        raise
    except OperationalError as exc:
        session.rollback()
        raise AppError("EVENT_STATE_UNKNOWN", "Remote event state is unknown", 503) from exc
    except IntegrityError as exc:
        session.rollback()
        raise AppError("EVENT_ID_CONFLICT", "Event identity conflicts", 409) from exc


def _normalize_disconnect_reason(value: str | None) -> str:
    normalized = (value or "unknown").strip().lower()
    return normalized if normalized in EVENT_DISCONNECT_REASONS else "unknown"


def _canonical_event_payload(
    *,
    event_id: UUID,
    event_type: str,
    lease_id: UUID,
    connection_id: str,
    launch_reference: str,
    guacamole_session_id: str,
    ticket_digest: str,
    browser_session_digest: str,
    disconnect_reason: str | None = None,
) -> tuple[dict[str, object], str]:
    """Recreate the Gateway v1 body and verify its transport hash."""

    values: dict[str, object] = {
        "event_id": str(event_id).lower(),
        "event_type": event_type.upper(),
        "lease_id": str(lease_id).lower(),
        "connection_id": connection_id,
        "launch_reference": launch_reference,
        "guacamole_session_id": guacamole_session_id,
        "ticket_digest": ticket_digest,
        "browser_session_digest": browser_session_digest,
        "canonicalization_version": "v1",
    }
    if values["event_type"] == "DISCONNECT":
        values["disconnect_reason"] = disconnect_reason
    if values["event_type"] not in {"CONNECT", "DISCONNECT"}:
        raise AppError("EVENT_SCHEMA_VERSION_REQUIRED", "v1 event schema is required", 422)
    for field in ("connection_id", "launch_reference", "guacamole_session_id"):
        value = values[field]
        if (
            not isinstance(value, str)
            or not value
            or len(value) > 255
            or any(ord(char) < 0x20 for char in value)
        ):
            raise AppError("EVENT_SCHEMA_VERSION_REQUIRED", "v1 event schema is required", 422)
        if value[0] in " \t" or value[-1] in " \t":
            raise AppError("EVENT_SCHEMA_VERSION_REQUIRED", "v1 event schema is required", 422)
    if disconnect_reason is not None and (
        not disconnect_reason
        or len(disconnect_reason) > 64
        or any(ord(char) < 0x20 for char in disconnect_reason)
        or disconnect_reason[0] in " \t"
        or disconnect_reason[-1] in " \t"
    ):
        raise AppError("EVENT_SCHEMA_VERSION_REQUIRED", "v1 event schema is required", 422)
    if not re.fullmatch(r"[0-9a-f]{64}", ticket_digest) or not re.fullmatch(
        r"[0-9a-f]{64}", browser_session_digest
    ):
        raise AppError("EVENT_SCHEMA_VERSION_REQUIRED", "v1 event schema is required", 422)
    payload = json.dumps(values, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return values, _hash(payload)


def _load_event_receipt(
    session: Session,
    *,
    event_id: UUID,
    event_type: str,
    lease_id: UUID,
    connection_id: str,
    launch_reference: str,
    guacamole_session_id: str,
    ticket_digest: str,
    browser_session_digest: str,
    payload_sha256: str,
) -> GuacamoleEventReceipt | None:
    receipt = session.scalar(
        select(GuacamoleEventReceipt)
        .where(GuacamoleEventReceipt.event_id == event_id)
        .with_for_update()
    )
    if receipt is None:
        return None
    expected = (
        receipt.event_type == event_type
        and receipt.lease_id == lease_id
        and receipt.connection_id == connection_id
        and receipt.launch_reference == launch_reference
        and receipt.guacamole_session_id == guacamole_session_id
        and receipt.ticket_digest == ticket_digest
        and receipt.browser_session_digest == browser_session_digest
        and receipt.canonicalization_version == "v1"
        and receipt.payload_sha256 == payload_sha256
    )
    if not expected:
        raise AppError("EVENT_PAYLOAD_CONFLICT", "Event payload conflicts", 409)
    if receipt.status == "REJECTED_FINAL":
        raise AppError(
            receipt.result_code or "REMOTE_EVENT_REJECTED",
            "Remote event was rejected",
            409,
        )
    return receipt


def _assert_event_semantic_identity(
    session: Session,
    *,
    event_id: UUID,
    event_type: str,
    lease_id: UUID,
    launch_reference: str,
    guacamole_session_id: str,
) -> None:
    existing = session.scalar(
        select(GuacamoleEventReceipt)
        .where(
            GuacamoleEventReceipt.event_type == event_type,
            GuacamoleEventReceipt.lease_id == lease_id,
            GuacamoleEventReceipt.launch_reference == launch_reference,
            GuacamoleEventReceipt.guacamole_session_id == guacamole_session_id,
        )
        .with_for_update()
    )
    if existing is not None and existing.event_id != event_id:
        raise AppError("EVENT_ID_CONFLICT", "Event identity conflicts", 409)


def _record_event_receipt(
    session: Session,
    *,
    event_id: UUID,
    event_type: str,
    lease_id: UUID,
    connection_id: str,
    launch_reference: str,
    guacamole_session_id: str,
    ticket_digest: str,
    browser_session_digest: str,
    payload_sha256: str,
    status: str = "COMMITTED",
    result_http_status: int = 200,
    result_code: str,
    remote_session_id: UUID | None = None,
    accepted_release_generation: int | None = None,
    witness_recorded_at: datetime | None = None,
) -> GuacamoleEventReceipt:
    receipt = GuacamoleEventReceipt(
        event_id=event_id,
        event_type=event_type,
        lease_id=lease_id,
        connection_id=connection_id,
        launch_reference=launch_reference,
        guacamole_session_id=guacamole_session_id,
        ticket_digest=ticket_digest,
        browser_session_digest=browser_session_digest,
        canonicalization_version="v1",
        payload_sha256=payload_sha256,
        status=status,
        result_http_status=result_http_status,
        result_code=result_code,
        remote_session_id=remote_session_id,
        accepted_release_generation=accepted_release_generation,
        witness_recorded_at=witness_recorded_at,
        committed_at=_now() if status == "COMMITTED" else None,
    )
    session.add(receipt)
    return receipt


def _cancelled_user_disconnect_witness(
    session: Session,
    *,
    lease: WorkspaceLease,
    intent: GuacamoleLaunchIntent,
    claims: list[GuacamoleLaunchClaim],
    locked_sessions: list[RemoteSession],
    connection_id: str,
    launch_reference: str,
    guacamole_session_id: str,
    ticket_digest: str,
    browser_session_digest: str,
) -> bool:
    """Accept only the terminal witness of a proven, already connected session.

    User disconnect cancels claims atomically with its revoke. A successful
    persisted v1 CONNECT receipt proves the old session without restoring any
    authorization or allowing the no-session creation branch below.
    """
    if (
        lease.disconnect_requested_at is None
        or not lease.disconnect_request_key_hash
        or intent.status != GuacamoleLaunchIntentStatus.EXPIRED
        or not any(
            claim.state == "CANCELLED"
            and claim.operation in CLAIM_OPERATIONS
            and claim.browser_session_digest == browser_session_digest
            for claim in claims
        )
    ):
        return False
    existing = next(
        (row for row in locked_sessions if row.guacamole_session_id == guacamole_session_id),
        None,
    )
    identity = (lease.id, connection_id, launch_reference, guacamole_session_id,
                ticket_digest, browser_session_digest)
    if (
        existing is None
        or existing.connect_event_id is None
        or existing.disconnected_at is not None
        or (existing.lease_id, existing.connection_id, existing.launch_reference,
            existing.guacamole_session_id, existing.ticket_digest,
            existing.browser_session_digest) != identity
    ):
        return False
    connected = session.scalar(
        select(GuacamoleEventReceipt)
        .where(GuacamoleEventReceipt.event_id == existing.connect_event_id)
        .with_for_update()
    )
    if (
        connected is None
        or connected.event_type != "CONNECT"
        or connected.canonicalization_version != "v1"
        or connected.status != "COMMITTED"
        or connected.result_http_status != 200
        or connected.result_code != "GUACAMOLE_CONNECT_RECORDED"
        or connected.committed_at is None
        or connected.remote_session_id != existing.id
        or (connected.lease_id, connected.connection_id, connected.launch_reference,
            connected.guacamole_session_id, connected.ticket_digest,
            connected.browser_session_digest) != identity
    ):
        return False
    _body, connect_digest = _canonical_event_payload(
        event_id=connected.event_id, event_type="CONNECT", lease_id=lease.id,
        connection_id=connection_id, launch_reference=launch_reference,
        guacamole_session_id=guacamole_session_id, ticket_digest=ticket_digest,
        browser_session_digest=browser_session_digest,
    )
    if connected.payload_sha256 != connect_digest:
        return False
    revoke = session.scalar(
        select(GuacamoleRevokeOutbox)
        .where(GuacamoleRevokeOutbox.lease_id == lease.id,
               GuacamoleRevokeOutbox.launch_reference == launch_reference)
        .with_for_update()
    )
    if revoke is None or (revoke.reason != "USER_DISCONNECT" and not revoke.required_for_release):
        return False
    instance = session.scalar(
        select(WorkspaceInstance).where(WorkspaceInstance.id == lease.workspace_instance_id)
        .with_for_update()
    )
    return instance is not None and instance.guacamole_connection_id == connection_id


def record_disconnect_event(
    session: Session,
    *,
    lease_id: UUID,
    guacamole_session_id: str,
    disconnect_reason: str | None = None,
    source_ip: str | None = None,
    proxmox_provider: ProxmoxProvider | None = None,
    event_id: UUID | None = None,
    connection_id: str | None = None,
    launch_reference: str | None = None,
    ticket_digest: str | None = None,
    browser_session_digest: str | None = None,
    canonicalization_version: str | None = None,
    payload_sha256: str | None = None,
) -> GuacamoleDisconnectResult:
    """Close an authenticated Guacamole session and enter lease grace state."""

    actor_user_id: UUID | None = None
    try:
        lease = _locked_lease(session, lease_id)
        actor_user_id = lease.user_id
        v1 = event_id is not None
        locked_sessions: list[RemoteSession] = []
        if v1:
            assert event_id is not None
            if (
                connection_id is None
                or launch_reference is None
                or ticket_digest is None
                or browser_session_digest is None
                or canonicalization_version != "v1"
                or payload_sha256 is None
            ):
                raise AppError("EVENT_SCHEMA_VERSION_REQUIRED", "v1 event schema is required", 422)
            assert connection_id is not None
            assert launch_reference is not None
            assert ticket_digest is not None
            assert browser_session_digest is not None
            assert payload_sha256 is not None
            _body, expected_hash = _canonical_event_payload(
                event_id=event_id,
                event_type="DISCONNECT",
                lease_id=lease.id,
                connection_id=connection_id,
                launch_reference=launch_reference,
                guacamole_session_id=guacamole_session_id,
                ticket_digest=ticket_digest,
                browser_session_digest=browser_session_digest,
                disconnect_reason=disconnect_reason,
            )
            if payload_sha256 != expected_hash:
                raise AppError("EVENT_PAYLOAD_CONFLICT", "Event payload conflicts", 409)
        instance = session.get(WorkspaceInstance, lease.workspace_instance_id)
        if instance is None:
            raise AppError("WORKSPACE_NOT_FOUND", "Workspace not found", 404)
        _validate_lease_mapping(session, lease=lease, instance=instance, require_enabled=False)
        if v1:
            assert event_id is not None
            assert connection_id is not None
            assert launch_reference is not None
            assert ticket_digest is not None
            assert browser_session_digest is not None
            assert payload_sha256 is not None
            _assert_event_semantic_identity(
                session,
                event_id=event_id,
                event_type="DISCONNECT",
                lease_id=lease.id,
                launch_reference=launch_reference,
                guacamole_session_id=guacamole_session_id,
            )
            receipt = _load_event_receipt(
                session,
                event_id=event_id,
                event_type="DISCONNECT",
                lease_id=lease.id,
                connection_id=connection_id,
                launch_reference=launch_reference,
                guacamole_session_id=guacamole_session_id,
                ticket_digest=ticket_digest,
                browser_session_digest=browser_session_digest,
                payload_sha256=payload_sha256,
            )
            locked_sessions = _locked_remote_sessions(session, lease.id)
            if receipt is not None:
                replay = next(
                    (item for item in locked_sessions if item.id == receipt.remote_session_id),
                    None,
                )
                if replay is None:
                    raise AppError("EVENT_STATE_UNKNOWN", "Remote event state is unknown", 503)
                return GuacamoleDisconnectResult(
                    lease=lease,
                    remote_session=replay,
                    replayed=True,
                    accepted_release_generation=receipt.accepted_release_generation,
                    current_release_generation=lease.release_generation,
                )
            intent = session.scalar(
                select(GuacamoleLaunchIntent)
                .where(
                    GuacamoleLaunchIntent.lease_id == lease.id,
                    GuacamoleLaunchIntent.launch_reference == launch_reference,
                )
                .with_for_update()
            )
            if intent is None or intent.connection_id != connection_id:
                raise AppError("REMOTE_EVENT_UNAUTHORIZED", "Remote event is not authorized", 401)
            claims = list(
                session.scalars(
                    select(GuacamoleLaunchClaim)
                    .where(
                        GuacamoleLaunchClaim.lease_id == lease.id,
                        GuacamoleLaunchClaim.launch_reference == launch_reference,
                    )
                    .order_by(GuacamoleLaunchClaim.created_at, GuacamoleLaunchClaim.id)
                    .with_for_update()
                ).all()
            )
            if not any(
                claim.state in {"COMMITTED", "CONSUMED"}
                and claim.browser_session_digest is not None
                and claim.browser_session_digest == browser_session_digest
                for claim in claims
            ) and not _cancelled_user_disconnect_witness(
                session, lease=lease, intent=intent, claims=claims,
                locked_sessions=locked_sessions, connection_id=connection_id,
                launch_reference=launch_reference, guacamole_session_id=guacamole_session_id,
                ticket_digest=ticket_digest, browser_session_digest=browser_session_digest,
            ):
                raise AppError("REMOTE_EVENT_UNAUTHORIZED", "Remote event is not authorized", 401)
        if not locked_sessions:
            locked_sessions = _locked_remote_sessions(session, lease.id)
        remote_session = next(
            (item for item in locked_sessions if item.guacamole_session_id == guacamole_session_id),
            None,
        )
        if remote_session is None:
            remote_session = session.scalar(
                select(RemoteSession)
                .where(RemoteSession.guacamole_session_id == guacamole_session_id)
                .order_by(RemoteSession.connected_at, RemoteSession.id)
                .with_for_update()
            )
        if remote_session is None:
            if v1:
                assert launch_reference is not None
                revoke_queued = session.scalar(
                    select(GuacamoleRevokeOutbox)
                    .where(
                        GuacamoleRevokeOutbox.lease_id == lease.id,
                        GuacamoleRevokeOutbox.launch_reference == launch_reference,
                        GuacamoleRevokeOutbox.required_for_release.is_(True),
                        GuacamoleRevokeOutbox.release_generation == lease.release_generation,
                    )
                    .with_for_update()
                )
                fence_ok = (
                    lease.status == WorkspaceLeaseStatus.RELEASING
                    and lease.release_generation is not None
                    and lease.release_binding_fingerprint is not None
                    and revoke_queued is not None
                    and revoke_queued.status == "SUCCEEDED"
                )
            else:
                legacy_revoke_id = session.scalar(
                    select(GuacamoleRevokeOutbox.id)
                    .where(GuacamoleRevokeOutbox.lease_id == lease_id)
                    .limit(1)
                )
                fence_ok = (
                    lease.status == WorkspaceLeaseStatus.RELEASING and legacy_revoke_id is not None
                )
            if not fence_ok:
                raise AppError("REMOTE_SESSION_NOT_FOUND", "Remote session not found", 404)
            # The authenticated disconnect may overtake the asynchronously
            # delivered connect event.  Persist this positive closure witness
            # instead of treating the absence of a RemoteSession row as proof.
            now = _now()
            remote_session = RemoteSession(
                lease_id=lease.id,
                guacamole_session_id=(
                    guacamole_session_id if v1 else guacamole_session_id.strip()
                ),
                connected_at=now,
                disconnected_at=now,
                disconnect_reason=(
                    disconnect_reason if v1 else _normalize_disconnect_reason(disconnect_reason)
                ),
                disconnect_event_id=event_id if v1 else None,
                connection_id=connection_id if v1 else None,
                launch_reference=launch_reference if v1 else None,
                ticket_digest=ticket_digest if v1 else None,
                browser_session_digest=browser_session_digest if v1 else None,
                release_generation=lease.release_generation if v1 else None,
                release_binding_fingerprint=lease.release_binding_fingerprint if v1 else None,
            )
            session.add(remote_session)
            session.flush()
            accepted_release_generation = lease.release_generation if v1 else None
            if v1:
                assert event_id is not None
                assert connection_id is not None
                assert launch_reference is not None
                assert ticket_digest is not None
                assert browser_session_digest is not None
                assert payload_sha256 is not None
                _record_event_receipt(
                    session,
                    event_id=event_id,
                    event_type="DISCONNECT",
                    lease_id=lease.id,
                    connection_id=connection_id,
                    launch_reference=launch_reference,
                    guacamole_session_id=guacamole_session_id,
                    ticket_digest=ticket_digest,
                    browser_session_digest=browser_session_digest,
                    payload_sha256=payload_sha256,
                    result_code="GUACAMOLE_DISCONNECT_RECORDED",
                    remote_session_id=remote_session.id,
                    accepted_release_generation=accepted_release_generation,
                    witness_recorded_at=now,
                )
            _audit(
                session,
                actor_user_id=lease.user_id,
                action="GUACAMOLE_DISCONNECT_EVENT_RECORDED",
                object_type="REMOTE_SESSION",
                object_id=remote_session.id,
                source_ip=source_ip,
                summary={"lease_id": str(lease.id), "connect_event_delayed": True},
            )
            from app.workspaces.service import force_release_revoke_delivered

            if force_release_revoke_delivered(session, lease.id):
                # Persist the positive disconnect witness before the common
                # completion gate may roll back its read transaction to run a
                # bounded Proxmox refresh outside all row locks.
                session.commit()
                completed = complete_release(
                    session,
                    lease.id,
                    actor_user_id=lease.user_id,
                    source_ip=source_ip,
                    proxmox_provider=proxmox_provider,
                )
            else:
                session.commit()
                completed = lease
            return GuacamoleDisconnectResult(
                lease=completed,
                remote_session=remote_session,
                accepted_release_generation=accepted_release_generation,
                current_release_generation=completed.release_generation if v1 else None,
            )
        if remote_session.lease_id != lease_id:
            raise AppError("REMOTE_SESSION_NOT_FOUND", "Remote session not found", 404)
        actor_user_id = lease.user_id
        if v1 and (
            remote_session.connection_id != connection_id
            or remote_session.launch_reference != launch_reference
            or remote_session.ticket_digest != ticket_digest
            or remote_session.browser_session_digest != browser_session_digest
        ):
            raise AppError("REMOTE_EVENT_UNAUTHORIZED", "Remote event is not authorized", 401)
        from app.collaboration.service import open_collaboration

        collaboration = open_collaboration(session, lease.id, lock=True)
        if collaboration is not None and remote_session.id == collaboration.remote_session_id:
            if not v1 or collaboration.activated_at is not None:
                raise AppError(
                    "COLLABORATION_CLOSE_WITNESS_REQUIRED",
                    "The collaboration coordinator must attest remote closure",
                    409,
                )
            if collaboration.stop_generation is None:
                # The original authenticated close won before promotion.
                # Still fence any in-flight preparation while processing the
                # legitimate ordinary event below.
                cancel_guacamole_facts(
                    session, lease_id=lease.id, reason="USER_DISCONNECT", cancel_connected=True,
                )
        current_release_revoke: GuacamoleRevokeOutbox | None = None
        if v1 and lease.status == WorkspaceLeaseStatus.RELEASING:
            assert launch_reference is not None
            current_release_revoke = session.scalar(
                select(GuacamoleRevokeOutbox)
                .where(
                    GuacamoleRevokeOutbox.lease_id == lease.id,
                    GuacamoleRevokeOutbox.launch_reference == launch_reference,
                    GuacamoleRevokeOutbox.required_for_release.is_(True),
                    GuacamoleRevokeOutbox.release_generation == lease.release_generation,
                )
                .with_for_update()
            )
            if (
                lease.release_generation is None
                or lease.release_binding_fingerprint is None
                or current_release_revoke is None
                or current_release_revoke.status != "SUCCEEDED"
            ):
                # Lock and validate the current release-generation revoke even
                # for a replay.  A prior disconnect witness cannot be replayed
                # as proof after its current revoke row disappears.
                raise AppError(
                    "GUACAMOLE_REVOKE_PENDING",
                    "Remote session revocation is still pending",
                    409,
                )
        if remote_session.disconnected_at is not None:
            _audit(
                session,
                actor_user_id=actor_user_id,
                action="GUACAMOLE_DISCONNECT_EVENT_REPLAYED",
                object_type="REMOTE_SESSION",
                object_id=remote_session.id,
                source_ip=source_ip,
                summary={"lease_id": str(lease.id)},
            )
            session.commit()
            return GuacamoleDisconnectResult(lease=lease, remote_session=remote_session)
        if lease.status not in {
            WorkspaceLeaseStatus.IN_USE,
            WorkspaceLeaseStatus.DISCONNECTED,
            WorkspaceLeaseStatus.RELEASING,
        }:
            raise AppError("LEASE_NOT_ACTIVE", "Lease is no longer active", 409)
        accepted_release_generation = lease.release_generation if v1 else None
        remote_session.disconnected_at = _now()
        remote_session.disconnect_reason = (
            disconnect_reason if v1 else _normalize_disconnect_reason(disconnect_reason)
        )
        if v1:
            assert event_id is not None
            assert connection_id is not None
            assert launch_reference is not None
            assert ticket_digest is not None
            assert browser_session_digest is not None
            assert payload_sha256 is not None
            remote_session.disconnect_event_id = event_id
            if lease.status == WorkspaceLeaseStatus.RELEASING and (
                remote_session.release_generation != lease.release_generation
                or remote_session.release_binding_fingerprint != lease.release_binding_fingerprint
            ):
                raise AppError(
                    "PARTIAL_RELEASE_FENCE_BLOCKER",
                    "Remote session release fence is incomplete",
                    409,
                )
            _record_event_receipt(
                session,
                event_id=event_id,
                event_type="DISCONNECT",
                lease_id=lease.id,
                connection_id=connection_id,
                launch_reference=launch_reference,
                guacamole_session_id=guacamole_session_id,
                ticket_digest=ticket_digest,
                browser_session_digest=browser_session_digest,
                payload_sha256=payload_sha256,
                result_code="GUACAMOLE_DISCONNECT_RECORDED",
                remote_session_id=remote_session.id,
                accepted_release_generation=accepted_release_generation,
                witness_recorded_at=remote_session.disconnected_at,
            )
        _audit(
            session,
            actor_user_id=actor_user_id,
            action="GUACAMOLE_SESSION_DISCONNECTED",
            object_type="REMOTE_SESSION",
            object_id=remote_session.id,
            source_ip=source_ip,
            summary={
                "lease_id": str(lease.id),
                "disconnect_reason": remote_session.disconnect_reason,
            },
        )
        if lease.status == WorkspaceLeaseStatus.RELEASING:
            from app.workspaces.service import force_release_revoke_delivered

            revoke_required = current_release_revoke
            if not v1:
                revoke_required = session.scalar(
                    select(GuacamoleRevokeOutbox)
                    .where(GuacamoleRevokeOutbox.lease_id == lease.id)
                    .with_for_update()
                )
            if revoke_required is not None and not force_release_revoke_delivered(
                session, lease.id
            ):
                session.commit()
                completed = lease
            elif v1 and (revoke_required is None or revoke_required.status != "SUCCEEDED"):
                # The pre-mutation gate above normally catches this. Keep the
                # completion branch fail-closed if the ordering changes.
                raise AppError(
                    "GUACAMOLE_REVOKE_PENDING",
                    "Remote session revocation is still pending",
                    409,
                )
            else:
                # See the delayed-connect branch above: completion may need
                # to release this transaction before external status I/O.
                session.commit()
                completed = complete_release(
                    session,
                    lease.id,
                    actor_user_id=actor_user_id,
                    source_ip=source_ip,
                    proxmox_provider=proxmox_provider,
                )
        elif lease.status == WorkspaceLeaseStatus.IN_USE:
            completed = mark_disconnected(session, lease.id, actor_user_id=actor_user_id)
        else:
            session.commit()
            completed = lease
        return GuacamoleDisconnectResult(
            lease=completed,
            remote_session=remote_session,
            accepted_release_generation=accepted_release_generation,
            current_release_generation=completed.release_generation if v1 else None,
        )
    except AppError as error:
        _record_failure(
            session,
            actor_user_id=actor_user_id,
            action="GUACAMOLE_DISCONNECT_EVENT_REJECTED",
            object_type="WORKSPACE_LEASE",
            object_id=lease_id,
            source_ip=source_ip,
            error=error,
        )
        raise
    except OperationalError as exc:
        session.rollback()
        raise AppError("EVENT_STATE_UNKNOWN", "Remote event state is unknown", 503) from exc
    except IntegrityError as exc:
        session.rollback()
        raise AppError("EVENT_ID_CONFLICT", "Event identity conflicts", 409) from exc


__all__ = [
    "GuacamoleAuthorizationResult",
    "GuacamoleDisconnectResult",
    "GuacamoleEventResult",
    "GuacamoleLaunchResult",
    "authorize_launch_claim",
    "commit_launch_claim",
    "launch_lease",
    "record_connect_event",
    "record_disconnect_event",
]
