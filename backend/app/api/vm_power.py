"""Administrative admission and recovery for the explicitly deployed VM power policy."""

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.admin_access import AccessWriter, AdminUser, DBSession, _no_store
from app.api.errors import AppError
from app.api.schema import ApiModel
from app.db.models import ProxmoxStatus, WorkspaceInstance, WorkspaceInstanceStatus, utcnow
from app.workspaces.onboarding import lock_maintenance_fence
from app.workspaces.vm_power import (
    DEFAULT_IDLE_MINUTES,
    VmPowerControl,
    VmPowerOperation,
    VmPowerPolicy,
    audit_power,
    dedicated_scope,
    matches,
    power_control,
    worker_online,
)

router = APIRouter(prefix="/api/v1/admin", tags=["vm-power"], dependencies=[Depends(_no_store)])
CONTROL_PATH = "/workspace-instances/{instance_id}/vm-power"


class Policy(ApiModel):
    model_config = ConfigDict(extra="forbid")
    idle_minutes: int = Field(ge=5, le=1440, strict=True)
    revision: int = Field(ge=0, strict=True)


class Admission(ApiModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = Field(strict=True)
    revision: int = Field(ge=0, strict=True)


class ControlView(Admission):
    phase: str
    worker_available: bool
    target_allowed: bool
    idle_due_at: datetime | None
    last_error: str | None
    operation_id: UUID | None


def _instance(session: Session, instance_id: UUID, lock: bool = False) -> WorkspaceInstance:
    query = select(WorkspaceInstance).where(WorkspaceInstance.id == instance_id)
    if lock:
        fence = lock_maintenance_fence(session)
        if fence.phase != "IDLE":
            raise AppError("WORKSPACE_CONFIGURATION_MAINTENANCE", "Maintenance in progress", 409)
        query = query.with_for_update().execution_options(populate_existing=True)
    row = session.scalar(query)
    if row is None:
        raise AppError("WORKSPACE_NOT_FOUND", "Windows asset not found", 404)
    return row


def _view(control: VmPowerControl | None, instance: WorkspaceInstance) -> ControlView:
    online = bool(control and worker_online(control, utcnow()))
    return ControlView(
        revision=control.revision if control else 0,
        enabled=bool(control and control.enabled),
        phase=control.phase if control else "ONLINE",
        worker_available=online,
        target_allowed=bool(
            online
            and control
            and control.last_error != "POWER_SCOPE_CHANGED"
            and matches(control, instance)
        ),
        idle_due_at=control.idle_due_at if control else None,
        last_error=control.last_error if control else None,
        operation_id=control.operation_id if control else None,
    )


def _conflict() -> AppError:
    return AppError("POWER_POLICY_CONFLICT", "Reload the current power policy", 409)


@router.get("/settings/vm-power")
def vm_power_policy(session: DBSession, _admin: AdminUser) -> Policy:
    row = session.get(VmPowerPolicy, 1)
    return Policy(
        idle_minutes=row.idle_minutes if row else DEFAULT_IDLE_MINUTES,
        revision=row.revision if row else 0,
    )


@router.put("/settings/vm-power")
def edit_vm_power_policy(data: Policy, session: DBSession, admin: AccessWriter) -> Policy:
    row = session.get(VmPowerPolicy, 1, with_for_update=True)
    revision = row.revision if row else 0
    if revision != data.revision:
        raise _conflict()
    if row is None:
        row = VmPowerPolicy(id=1)
        session.add(row)
    row.revision, row.idle_minutes = revision + 1, data.idle_minutes
    audit_power(
        session,
        "VM_POWER_POLICY_UPDATED",
        None,
        "SUCCESS",
        {"idle_minutes": data.idle_minutes, "revision": revision + 1},
        admin.id,
    )
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise _conflict() from None
    return Policy(idle_minutes=data.idle_minutes, revision=revision + 1)


@router.get(CONTROL_PATH)
def power_settings(instance_id: UUID, session: DBSession, _admin: AdminUser) -> ControlView:
    instance = _instance(session, instance_id)
    return _view(power_control(session, instance_id), instance)


@router.put(CONTROL_PATH)
def set_power_settings(
    instance_id: UUID, data: Admission, session: DBSession, admin: AccessWriter
) -> ControlView:
    instance = _instance(session, instance_id, lock=True)
    ctl = power_control(session, instance_id, lock=True)
    if not ctl:
        if not data.enabled and data.revision == 0:
            return _view(None, instance)
        raise AppError("POWER_WORKER_UNAVAILABLE", "Target has no verified power worker", 503)
    if data.revision != ctl.revision:
        raise _conflict()
    if ctl.enabled == data.enabled:
        return _view(ctl, instance)
    op = session.get(VmPowerOperation, ctl.operation_id) if ctl.operation_id else None
    if (
        ctl.wake_request_id
        or ctl.phase in {"STARTING", "STOPPING", "READY"}
        or (op and op.state not in {"FAILED", "SUCCEEDED"})
    ):
        raise AppError("WORKSPACE_POWER_BUSY", "The existing power task must finish", 409)
    scope_id = None
    if data.enabled:
        scope_id = dedicated_scope(session, instance)
        if not _view(ctl, instance).target_allowed:
            raise AppError("POWER_WORKER_UNAVAILABLE", "Target has no verified power worker", 503)
        if (
            scope_id is None
            or instance.status != WorkspaceInstanceStatus.AVAILABLE
            or instance.proxmox_status != ProxmoxStatus.RUNNING
        ):
            raise AppError(
                "POWER_TARGET_INELIGIBLE", "An available dedicated running asset is required", 409
            )
    ctl.scope_environment_id = scope_id
    ctl.revision += 1
    ctl.enabled = data.enabled
    ctl.phase = "ONLINE"
    ctl.idle_due_at = ctl.operation_id = ctl.last_error = None
    audit_power(
        session,
        "VM_POWER_MANAGEMENT_CHANGED",
        instance_id,
        "SUCCESS",
        {"enabled": data.enabled, "revision": ctl.revision},
        admin.id,
    )
    session.commit()
    return _view(ctl, instance)
