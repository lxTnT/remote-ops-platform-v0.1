"""Application service for administrator-triggered Proxmox status refreshes."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.errors import AppError
from app.db.models import AuditLog, WorkspaceInstance
from app.proxmox.provider import (
    ProxmoxFailureReason,
    ProxmoxProvider,
    ProxmoxProviderError,
    ProxmoxVmSnapshot,
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _refresh_error(reason: ProxmoxFailureReason) -> AppError:
    if reason == ProxmoxFailureReason.NOT_CONFIGURED:
        return AppError(
            "PROXMOX_NOT_CONFIGURED", "Proxmox status refresh is not configured", status_code=503
        )
    if reason == ProxmoxFailureReason.NOT_FOUND:
        return AppError("PROXMOX_VM_NOT_FOUND", "Proxmox VM status could not be found", 502)
    if reason in {
        ProxmoxFailureReason.UNAUTHORIZED,
        ProxmoxFailureReason.FORBIDDEN,
    }:
        return AppError("PROXMOX_ACCESS_DENIED", "Proxmox status refresh was denied", 502)
    if reason == ProxmoxFailureReason.MALFORMED_RESPONSE:
        return AppError("PROXMOX_RESPONSE_INVALID", "Proxmox returned an invalid status", 502)
    return AppError("PROXMOX_UNAVAILABLE", "Proxmox status refresh is unavailable", 503)


def _audit(
    session: Session,
    *,
    actor_user_id: UUID,
    action: str,
    object_id: UUID,
    result: str,
    source_ip: str | None,
    summary: dict[str, object],
) -> None:
    # Summary is assembled from stable categories and identifiers only.  Never
    # add provider URLs, Authorization headers, or raw response bodies here.
    session.add(
        AuditLog(
            actor_user_id=actor_user_id,
            action=action,
            object_type="WORKSPACE_INSTANCE",
            object_id=object_id,
            result=result,
            source_ip=source_ip,
            change_summary=summary,
        )
    )


def _locked_instance(session: Session, instance_id: UUID) -> WorkspaceInstance:
    instance = session.scalar(
        select(WorkspaceInstance).where(WorkspaceInstance.id == instance_id).with_for_update()
    )
    if instance is None:
        raise AppError("WORKSPACE_NOT_FOUND", "Workspace instance not found", 404)
    return instance


def _validate_snapshot(instance: WorkspaceInstance, snapshot: ProxmoxVmSnapshot) -> None:
    if snapshot.node != instance.proxmox_node or snapshot.vm_id != instance.proxmox_vm_id:
        raise ProxmoxProviderError(ProxmoxFailureReason.MALFORMED_RESPONSE)


def _apply_snapshot(instance: WorkspaceInstance, snapshot: ProxmoxVmSnapshot) -> None:
    instance.proxmox_status = snapshot.status
    instance.proxmox_status_reason = (
        "provider_status_unknown" if snapshot.status.value == "UNKNOWN" else "provider_status"
    )
    instance.proxmox_observed_name = snapshot.name
    instance.proxmox_uptime_seconds = snapshot.uptime_seconds
    instance.proxmox_cpu_usage = snapshot.cpu_usage
    instance.proxmox_memory_used_bytes = snapshot.memory_used_bytes
    instance.proxmox_memory_max_bytes = snapshot.memory_max_bytes
    instance.proxmox_last_synced_at = snapshot.collected_at
    # Keep last-error fields as historical evidence.  A successful refresh must
    # not erase the fact that an earlier refresh failed.


def refresh_workspace_instance(
    session: Session,
    *,
    instance_id: UUID,
    actor_user_id: UUID,
    provider: ProxmoxProvider,
    timeout_seconds: float | None = None,
    source_ip: str | None = None,
) -> WorkspaceInstance:
    """Refresh one instance from Proxmox without changing lease state."""

    instance = session.get(WorkspaceInstance, instance_id)
    if instance is None:
        raise AppError("WORKSPACE_NOT_FOUND", "Workspace instance not found", 404)
    node = instance.proxmox_node
    vm_id = instance.proxmox_vm_id
    # Close the read-only lookup transaction before waiting on external I/O.
    # The write-side validation below reacquires the instance lock only after
    # the provider has returned.
    session.rollback()
    try:
        snapshot = provider.get_vm_status(
            node=node,
            vm_id=vm_id,
            timeout_seconds=timeout_seconds,
        )
        _validate_snapshot(instance, snapshot)
    except ProxmoxProviderError as exc:
        locked = _locked_instance(session, instance_id)
        locked.proxmox_last_error_at = _utcnow()
        locked.proxmox_last_error_code = exc.reason.value
        _audit(
            session,
            actor_user_id=actor_user_id,
            action="PROXMOX_STATUS_REFRESH_FAILED",
            object_id=instance_id,
            result="FAILURE",
            source_ip=source_ip,
            summary={"reason": exc.reason.value},
        )
        session.commit()
        raise _refresh_error(exc.reason) from exc
    except Exception as exc:
        # Do not expose adapter/library details to the API caller.  A provider
        # implementation or transport failure is still recorded as a stable,
        # redacted availability category.
        reason = ProxmoxFailureReason.PROVIDER_UNAVAILABLE
        locked = _locked_instance(session, instance_id)
        locked.proxmox_last_error_at = _utcnow()
        locked.proxmox_last_error_code = reason.value
        _audit(
            session,
            actor_user_id=actor_user_id,
            action="PROXMOX_STATUS_REFRESH_FAILED",
            object_id=instance_id,
            result="FAILURE",
            source_ip=source_ip,
            summary={"reason": reason.value},
        )
        session.commit()
        raise _refresh_error(reason) from exc

    locked = _locked_instance(session, instance_id)
    if locked.proxmox_node != snapshot.node or locked.proxmox_vm_id != snapshot.vm_id:
        reason = ProxmoxFailureReason.MALFORMED_RESPONSE
        locked.proxmox_last_error_at = _utcnow()
        locked.proxmox_last_error_code = reason.value
        _audit(
            session,
            actor_user_id=actor_user_id,
            action="PROXMOX_STATUS_REFRESH_FAILED",
            object_id=instance_id,
            result="FAILURE",
            source_ip=source_ip,
            summary={"reason": reason.value},
        )
        session.commit()
        raise _refresh_error(reason)

    business_status = locked.status
    _apply_snapshot(locked, snapshot)
    _audit(
        session,
        actor_user_id=actor_user_id,
        action="PROXMOX_STATUS_REFRESHED",
        object_id=instance_id,
        result="SUCCESS",
        source_ip=source_ip,
        summary={
            "proxmox_node": snapshot.node,
            "proxmox_vm_id": snapshot.vm_id,
            "proxmox_status": snapshot.status.value,
            "snapshot_at": snapshot.collected_at.isoformat(),
        },
    )
    if locked.status != business_status:
        session.rollback()
        raise AppError("PROXMOX_STATUS_STATE_MUTATION", "Workspace state was not changed", 500)
    session.commit()
    return locked


__all__ = ["refresh_workspace_instance"]
