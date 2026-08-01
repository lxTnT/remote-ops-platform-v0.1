"""Guacamole launch/session lifecycle coupled to the workspace lease state machine."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.errors import AppError
from app.db.models import (
    AuditLog,
    RemoteEnvironment,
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
    remote_session: RemoteSession
    launch_reference: str


@dataclass(frozen=True)
class GuacamoleDisconnectResult:
    lease: WorkspaceLease
    remote_session: RemoteSession


def _now() -> datetime:
    from datetime import timezone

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


def _launch_response_reference(remote_session: RemoteSession) -> str:
    """Return a platform-owned opaque reference, never an external token."""

    return f"remote-session:{remote_session.id}"


def _validate_launch_result(result: GuacamoleLaunch) -> None:
    if (
        not isinstance(result.guacamole_session_id, str)
        or not result.guacamole_session_id.strip()
        or len(result.guacamole_session_id) > 255
    ):
        raise GuacamoleProviderError(GuacamoleFailureReason.MALFORMED_RESPONSE)


def _validate_external_status(instance: WorkspaceInstance) -> None:
    from app.core.config import get_settings

    if not _proxmox_status_is_allocatable(
        instance,
        now=_now(),
        max_age_seconds=get_settings().proxmox_snapshot_max_age_seconds,
    ):
        raise AppError(
            "VM_EXTERNAL_STATUS_UNSAFE",
            "Workspace external status is not currently safe",
            409,
        )


def _validate_lease_mapping(
    session: Session, *, lease: WorkspaceLease, instance: WorkspaceInstance
) -> None:
    environment = session.get(RemoteEnvironment, lease.remote_environment_id)
    if environment is None:
        raise AppError("REMOTE_ENVIRONMENT_NOT_FOUND", "Remote environment is not available", 404)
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


def launch_lease(
    session: Session,
    *,
    lease_id: UUID,
    user_id: UUID,
    provider: GuacamoleProvider,
    source_ip: str | None = None,
) -> GuacamoleLaunchResult:
    """Launch the mapped Guacamole connection for the caller's lease."""

    try:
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

        active = session.scalar(
            select(RemoteSession)
            .where(
                RemoteSession.lease_id == lease.id,
                RemoteSession.disconnected_at.is_(None),
            )
            .order_by(RemoteSession.connected_at.desc())
        )
        if active is not None:
            if lease.status != WorkspaceLeaseStatus.IN_USE:
                raise AppError(
                    "WORKSPACE_SESSION_INCONSISTENT",
                    "Workspace session state requires administrator review",
                    409,
                )
            _audit(
                session,
                actor_user_id=user_id,
                action="GUACAMOLE_SESSION_LAUNCH_REPLAYED",
                object_type="REMOTE_SESSION",
                object_id=active.id,
                source_ip=source_ip,
                summary={"lease_id": str(lease.id)},
            )
            session.commit()
            return GuacamoleLaunchResult(
                lease=lease,
                remote_session=active,
                launch_reference=_launch_response_reference(active),
            )
        if lease.status == WorkspaceLeaseStatus.IN_USE:
            raise AppError(
                "WORKSPACE_SESSION_INCONSISTENT",
                "Workspace session state requires administrator review",
                409,
            )
        _validate_external_status(instance)

        try:
            result = provider.launch(
                connection_id=instance.guacamole_connection_id,
                lease_id=lease.id,
                expires_at=lease.expected_end_at,
            )
            _validate_launch_result(result)
        except GuacamoleProviderError as exc:
            raise _error_for_provider(exc.reason) from exc
        except Exception as exc:
            raise AppError(
                "GUACAMOLE_UNAVAILABLE", "Guacamole is temporarily unavailable", 503
            ) from exc

        duplicate = session.scalar(
            select(RemoteSession).where(
                RemoteSession.guacamole_session_id == result.guacamole_session_id
            )
        )
        if duplicate is not None:
            raise AppError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)

        remote_session = RemoteSession(
            lease_id=lease.id,
            guacamole_session_id=result.guacamole_session_id.strip(),
            connected_at=_now(),
        )
        session.add(remote_session)
        try:
            session.flush()
        except IntegrityError as exc:
            raise AppError(
                "GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409
            ) from exc

        _audit(
            session,
            actor_user_id=user_id,
            action="GUACAMOLE_SESSION_LAUNCHED",
            object_type="REMOTE_SESSION",
            object_id=remote_session.id,
            source_ip=source_ip,
            summary={"lease_id": str(lease.id)},
        )
        # The existing state transition owns the lease/instance mutation and
        # commits this transaction, so the session row and IN_USE state are atomic.
        marked = mark_in_use(session, lease.id, actor_user_id=user_id)
        return GuacamoleLaunchResult(
            lease=marked,
            remote_session=remote_session,
            launch_reference=_launch_response_reference(remote_session),
        )
    except AppError as error:
        _record_failure(
            session,
            actor_user_id=user_id,
            action="GUACAMOLE_SESSION_LAUNCH_FAILED",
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
    guacamole_session_id: str,
    source_ip: str | None = None,
) -> GuacamoleLaunchResult:
    """Record an authenticated Guacamole connect event idempotently."""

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
        ):
            raise AppError("REMOTE_EVENT_UNAUTHORIZED", "Remote event is not authorized", 401)
        if not guacamole_session_id.strip() or len(guacamole_session_id) > 255:
            raise AppError("REMOTE_EVENT_UNAUTHORIZED", "Remote event is not authorized", 401)

        existing = session.scalar(
            select(RemoteSession).where(RemoteSession.guacamole_session_id == guacamole_session_id)
        )
        if existing is not None:
            if (
                existing.lease_id != lease.id
                or existing.disconnected_at is not None
                or lease.status != WorkspaceLeaseStatus.IN_USE
            ):
                raise AppError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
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
            return GuacamoleLaunchResult(
                lease=lease,
                remote_session=existing,
                launch_reference=_launch_response_reference(existing),
            )

        if lease.status not in {
            WorkspaceLeaseStatus.LEASED,
            WorkspaceLeaseStatus.DISCONNECTED,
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

        remote_session = RemoteSession(
            lease_id=lease.id,
            guacamole_session_id=guacamole_session_id.strip(),
            connected_at=_now(),
        )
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
        return GuacamoleLaunchResult(
            lease=marked,
            remote_session=remote_session,
            launch_reference=_launch_response_reference(remote_session),
        )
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
    "GuacamoleLaunchResult",
    "launch_lease",
    "record_connect_event",
    "record_disconnect_event",
]
