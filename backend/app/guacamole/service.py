"""Guacamole launch intents and session lifecycle coupled to lease state."""

from __future__ import annotations

import hashlib
import json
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
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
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
from app.workspaces.service import (
    _locked_lease,
    _proxmox_status_is_allocatable,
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


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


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


def _fingerprint(*, connection_id: str) -> str:
    payload = json.dumps(
        {"connection_id": connection_id}, ensure_ascii=False, sort_keys=True, separators=(",", ":")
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
    if not _proxmox_status_is_allocatable(
        instance,
        now=_now(),
        max_age_seconds=settings.proxmox_snapshot_max_age_seconds,
    ):
        raise AppError(
            "VM_EXTERNAL_STATUS_UNSAFE",
            "Workspace external status is not currently safe",
            409,
        )


def _launch_expiry(lease: WorkspaceLease) -> datetime:
    settings = get_settings()
    return min(
        lease.expected_end_at,
        _now() + timedelta(seconds=settings.guacamole_launch_ttl_seconds),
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
    if persisted is None or persisted.status not in {
        GuacamoleLaunchIntentStatus.PENDING,
        GuacamoleLaunchIntentStatus.CONNECTED,
    }:
        raise AppError("GUACAMOLE_LAUNCH_STATE_LOST", "Guacamole launch state is unavailable", 503)
    if persisted.expires_at <= _now():
        persisted.status = GuacamoleLaunchIntentStatus.EXPIRED
        _audit(
            session,
            actor_user_id=user_id,
            action="GUACAMOLE_LAUNCH_EXPIRED",
            object_type="GUACAMOLE_LAUNCH_INTENT",
            object_id=persisted.id,
            source_ip=source_ip,
            summary={"lease_id": str(lease.id)},
        )
        session.commit()
        raise AppError("GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409)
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
    source_ip: str | None = None,
) -> GuacamoleLaunchResult:
    """Persist an idempotent pending launch; connect event creates the session."""

    intent_id: UUID | None = None
    try:
        key = idempotency_key.strip()
        if not key:
            raise AppError("GUACAMOLE_IDEMPOTENCY_KEY_REQUIRED", "Idempotency key is required", 422)
        lease = _locked_lease(session, lease_id)
        if lease.user_id != user_id:
            raise AppError("LEASE_FORBIDDEN", "Lease belongs to another user", 403)
        if lease.status not in ACTIVE_LEASE_STATUSES:
            raise AppError("LEASE_NOT_ACTIVE", "Lease is no longer active", 409)
        instance = session.get(WorkspaceInstance, lease.workspace_instance_id)
        if instance is None:
            raise AppError("WORKSPACE_NOT_FOUND", "Workspace instance not found", 404)
        _validate_lease_mapping(session, lease=lease, instance=instance)
        if not instance.guacamole_connection_id:
            raise AppError("GUACAMOLE_NOT_CONFIGURED", "Guacamole is not configured", 503)

        key_hash = _hash(key)
        fingerprint = _fingerprint(connection_id=instance.guacamole_connection_id)
        existing = session.scalar(
            select(GuacamoleLaunchIntent)
            .where(
                GuacamoleLaunchIntent.lease_id == lease.id,
                GuacamoleLaunchIntent.idempotency_key_hash == key_hash,
            )
            .with_for_update()
        )
        if existing is not None:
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

        pending = session.scalar(
            select(GuacamoleLaunchIntent)
            .where(
                GuacamoleLaunchIntent.lease_id == lease.id,
                GuacamoleLaunchIntent.status == GuacamoleLaunchIntentStatus.PENDING,
            )
            .order_by(GuacamoleLaunchIntent.created_at.desc())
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
        reconnecting = False
        if intent.status == GuacamoleLaunchIntentStatus.CONNECTED:
            existing = session.scalar(
                select(RemoteSession).where(
                    RemoteSession.lease_id == lease.id,
                    RemoteSession.guacamole_session_id == guacamole_session_id,
                )
            )
            if existing is not None:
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
        if intent.expires_at <= _now() or (
            not reconnecting and intent.status != GuacamoleLaunchIntentStatus.PENDING
        ):
            raise AppError("GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409)
        if lease.status not in {WorkspaceLeaseStatus.LEASED, WorkspaceLeaseStatus.DISCONNECTED}:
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
) -> GuacamoleDisconnectResult:
    """Close an authenticated Guacamole session and enter lease grace state."""

    actor_user_id: UUID | None = None
    try:
        remote_session = session.scalar(
            select(RemoteSession)
            .where(RemoteSession.guacamole_session_id == guacamole_session_id)
            .with_for_update()
        )
        if remote_session is None or remote_session.lease_id != lease_id:
            raise AppError("REMOTE_SESSION_NOT_FOUND", "Remote session not found", 404)
        lease = _locked_lease(session, lease_id)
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
            completed = complete_release(
                session,
                lease.id,
                actor_user_id=actor_user_id,
                source_ip=source_ip,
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
    "GuacamoleDisconnectResult",
    "GuacamoleEventResult",
    "GuacamoleLaunchResult",
    "launch_lease",
    "record_connect_event",
    "record_disconnect_event",
]
