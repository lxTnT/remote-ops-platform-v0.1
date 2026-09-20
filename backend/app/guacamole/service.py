"""Guacamole launch intents and session lifecycle coupled to lease state."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.errors import AppError
from app.core.config import get_settings
from app.db.models import (
    AuditLog,
    GuacamoleLaunchClaim,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    GuacamoleRevokeOutbox,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    RemoteSession,
    WorkspaceInstance,
    WorkspaceLease,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
)
from app.guacamole.provider import (
    GuacamoleFailureReason,
    GuacamoleLaunch,
    GuacamoleProvider,
    GuacamoleProviderError,
)
from app.proxmox.provider import ProxmoxProvider
from app.proxmox.service import refresh_workspace_instance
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


@dataclass(frozen=True)
class GuacamoleDisconnectResult:
    lease: WorkspaceLease
    remote_session: RemoteSession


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
    environment = session.get(RemoteEnvironment, lease.remote_environment_id)
    if environment is None:
        raise AppError("REMOTE_ENVIRONMENT_NOT_FOUND", "Remote environment is not available", 404)
    if require_enabled and environment.status != RemoteEnvironmentStatus.ENABLED:
        raise AppError(
            "REMOTE_ENVIRONMENT_NOT_ENABLED",
            "Remote environment is not enabled",
            409,
        )
    if environment.workspace_policy == WorkspacePolicy.DEDICATED:
        matches = instance.dedicated_environment_id == environment.id
    else:
        matches = instance.pool_id is not None and instance.pool_id == environment.workspace_pool_id
    if not matches:
        raise AppError(
            "WORKSPACE_SESSION_INCONSISTENT",
            "Workspace session state requires administrator review",
            409,
        )
    return environment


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
    try:
        refresh_workspace_instance(
            session,
            instance_id=instance.id,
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

    try:
        result = provider.launch(
            connection_id=intent.connection_id,
            lease_id=lease.id,
            launch_reference=intent.launch_reference,
            expires_at=intent.expires_at,
            catalog_digest=intent.catalog_digest,
        )
        _validate_launch_result(result, expected_reference=intent.launch_reference)
    except GuacamoleProviderError as exc:
        error = _error_for_provider(exc.reason)
        _mark_intent_failed(
            session,
            intent_id=intent.id,
            lease_id=lease.id,
            user_id=user_id,
            source_ip=source_ip,
            error=error,
        )
        raise error from exc
    except Exception as exc:
        error = AppError("GUACAMOLE_UNAVAILABLE", "Guacamole is temporarily unavailable", 503)
        _mark_intent_failed(
            session,
            intent_id=intent.id,
            lease_id=lease.id,
            user_id=user_id,
            source_ip=source_ip,
            error=error,
        )
        raise error from exc

    session.rollback()
    persisted = session.get(GuacamoleLaunchIntent, intent.id)
    lease_state = session.get(WorkspaceLease, lease.id)
    should_revoke = (
        persisted is None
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
    if should_revoke:
        # Provider I/O ran outside all database locks.  Reacquire the common
        # lease -> instance order before writing the compensating revoke so a
        # release/slot transition cannot race this post-launch cleanup.
        lease_state = _locked_lease(session, lease.id)
        lease = lease_state
        persisted = session.get(GuacamoleLaunchIntent, intent.id)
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
                lease_id=lease.id,
                launch_reference=persisted.launch_reference,
                reason="LEASE_EXPIRED" if expired_by_lease else "FORCE_RELEASED",
                force_requeue=True,
            )
        session.commit()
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
        lease = _locked_lease(session, lease_id)
        if lease.user_id != user_id:
            raise AppError("LEASE_FORBIDDEN", "Lease belongs to another user", 403)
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
        intent = GuacamoleLaunchIntent(
            lease_id=lease.id,
            idempotency_key_hash=key_hash,
            request_fingerprint=fingerprint,
            connection_id=instance.guacamole_connection_id,
            catalog_digest=catalog_digest,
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


def authorize_launch_claim(
    session: Session,
    *,
    lease_id: UUID,
    launch_reference: str,
    redeem_attempt_id: UUID,
    operation: str,
) -> GuacamoleAuthorizationResult:
    """Issue an API-owned one-time Gateway control claim.

    This endpoint is internal to the Gateway/API control plane.  It deliberately
    does not return connection credentials or browser tickets; the Gateway owns
    those opaque handoff values.
    """

    if operation not in CLAIM_OPERATIONS:
        raise AppError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
    lease = _locked_lease(session, lease_id)
    _ensure_lease_not_expired(lease)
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
) -> GuacamoleAuthorizationResult:
    """Commit exactly one Gateway-created browser session digest."""

    lease = _locked_lease(session, lease_id)
    _ensure_lease_not_expired(lease)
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


def record_connect_event(
    session: Session,
    *,
    lease_id: UUID,
    connection_id: str,
    launch_reference: str,
    guacamole_session_id: str,
    source_ip: str | None = None,
) -> GuacamoleEventResult:
    """Create RemoteSession only after an authenticated real connect event."""

    actor_user_id: UUID | None = None
    try:
        lease = _locked_lease(session, lease_id)
        actor_user_id = lease.user_id
        # A tunnel event that belongs to an already fenced RELEASING handoff
        # is still accepted so its disconnect event can provide the positive
        # witness.  Any connect event for a lease that has not entered that
        # release state is a new/late entry and must obey the expiry fence.
        if lease.status != WorkspaceLeaseStatus.RELEASING:
            _ensure_lease_not_expired(lease)
        instance = session.get(WorkspaceInstance, lease.workspace_instance_id)
        if instance is None:
            raise AppError("WORKSPACE_NOT_FOUND", "Workspace instance not found", 404)
        _validate_lease_mapping(session, lease=lease, instance=instance)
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
        authorized_claim = session.scalar(
            select(GuacamoleLaunchClaim)
            .where(
                GuacamoleLaunchClaim.lease_id == lease.id,
                GuacamoleLaunchClaim.launch_reference == launch_reference,
                GuacamoleLaunchClaim.state == "COMMITTED",
            )
            .order_by(GuacamoleLaunchClaim.created_at.desc())
            .with_for_update()
        )
        if authorized_claim is None and intent.status == GuacamoleLaunchIntentStatus.CONNECTED:
            replay = session.scalar(
                select(RemoteSession).where(
                    RemoteSession.lease_id == lease.id,
                    RemoteSession.guacamole_session_id == guacamole_session_id,
                )
            )
            if replay is not None:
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
        if (
            authorized_claim.claim_expires_at <= _now()
            and lease.status != WorkspaceLeaseStatus.RELEASING
        ):
            raise AppError("GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409)
        reconnecting = False
        if intent.status == GuacamoleLaunchIntentStatus.CONNECTED:
            existing = session.scalar(
                select(RemoteSession).where(
                    RemoteSession.lease_id == lease.id,
                    RemoteSession.guacamole_session_id == guacamole_session_id,
                )
            )
            if existing is not None:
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
            active_after_disconnect = session.scalar(
                select(RemoteSession).where(
                    RemoteSession.lease_id == lease.id,
                    RemoteSession.disconnected_at.is_(None),
                )
            )
            if active_after_disconnect is not None:
                raise AppError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
            if lease.status != WorkspaceLeaseStatus.DISCONNECTED:
                raise AppError(
                    "WORKSPACE_SESSION_INCONSISTENT",
                    "Workspace session state requires administrator review",
                    409,
                )
            # A lease may reconnect during the P2-001 grace period.  The
            # launch intent is retained as the idempotent provider entry,
            # while each authenticated connect event creates a new session row.
            intent.status = GuacamoleLaunchIntentStatus.CONNECTED
            reconnecting = True
        if lease.status != WorkspaceLeaseStatus.RELEASING and (
            intent.expires_at <= _now()
            or (not reconnecting and intent.status != GuacamoleLaunchIntentStatus.PENDING)
        ):
            raise AppError("GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409)
        if lease.status not in {
            WorkspaceLeaseStatus.LEASED,
            WorkspaceLeaseStatus.DISCONNECTED,
            WorkspaceLeaseStatus.RELEASING,
        }:
            raise AppError("LEASE_NOT_ACTIVE", "Lease is no longer active", 409)
        other_active = session.scalar(
            select(RemoteSession).where(
                RemoteSession.lease_id == lease.id,
                RemoteSession.disconnected_at.is_(None),
            )
        )
        if other_active is not None:
            raise AppError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
        duplicate = session.scalar(
            select(RemoteSession).where(RemoteSession.guacamole_session_id == guacamole_session_id)
        )
        if duplicate is not None:
            raise AppError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
        remote_session = RemoteSession(
            lease_id=lease.id,
            guacamole_session_id=guacamole_session_id.strip(),
            connected_at=_now(),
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
            return GuacamoleEventResult(lease=lease, intent=intent, remote_session=remote_session)
        marked = mark_in_use(session, lease.id, actor_user_id=actor_user_id)
        return GuacamoleEventResult(lease=marked, intent=intent, remote_session=remote_session)
    except AppError as error:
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


def _normalize_disconnect_reason(value: str | None) -> str:
    normalized = (value or "unknown").strip().lower()
    return normalized if normalized in EVENT_DISCONNECT_REASONS else "unknown"


def record_disconnect_event(
    session: Session,
    *,
    lease_id: UUID,
    guacamole_session_id: str,
    disconnect_reason: str | None = None,
    source_ip: str | None = None,
    proxmox_provider: ProxmoxProvider | None = None,
) -> GuacamoleDisconnectResult:
    """Close an authenticated Guacamole session and enter lease grace state."""

    actor_user_id: UUID | None = None
    try:
        lease = _locked_lease(session, lease_id)
        remote_session = session.scalar(
            select(RemoteSession)
            .where(RemoteSession.guacamole_session_id == guacamole_session_id)
            .with_for_update()
        )
        if remote_session is None:
            revoke_queued = session.scalar(
                select(GuacamoleRevokeOutbox.id)
                .where(GuacamoleRevokeOutbox.lease_id == lease_id)
                .limit(1)
            )
            if not (lease.status == WorkspaceLeaseStatus.RELEASING and revoke_queued is not None):
                raise AppError("REMOTE_SESSION_NOT_FOUND", "Remote session not found", 404)
            # The authenticated disconnect may overtake the asynchronously
            # delivered connect event.  Persist this positive closure witness
            # instead of treating the absence of a RemoteSession row as proof.
            now = _now()
            remote_session = RemoteSession(
                lease_id=lease.id,
                guacamole_session_id=guacamole_session_id.strip(),
                connected_at=now,
                disconnected_at=now,
                disconnect_reason=_normalize_disconnect_reason(disconnect_reason),
            )
            session.add(remote_session)
            session.flush()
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
            return GuacamoleDisconnectResult(lease=completed, remote_session=remote_session)
        if remote_session.lease_id != lease_id:
            raise AppError("REMOTE_SESSION_NOT_FOUND", "Remote session not found", 404)
        actor_user_id = lease.user_id
        instance = session.get(WorkspaceInstance, lease.workspace_instance_id)
        if instance is None:
            raise AppError("WORKSPACE_NOT_FOUND", "Workspace instance not found", 404)
        _validate_lease_mapping(
            session,
            lease=lease,
            instance=instance,
            require_enabled=False,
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
        remote_session.disconnected_at = _now()
        remote_session.disconnect_reason = _normalize_disconnect_reason(disconnect_reason)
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

            revoke_required = session.scalar(
                select(GuacamoleRevokeOutbox.id)
                .where(GuacamoleRevokeOutbox.lease_id == lease.id)
                .limit(1)
            )
            if revoke_required is not None and not force_release_revoke_delivered(
                session, lease.id
            ):
                session.commit()
                completed = lease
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
        return GuacamoleDisconnectResult(lease=completed, remote_session=remote_session)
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
