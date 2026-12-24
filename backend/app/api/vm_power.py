"""Administrative admission and recovery for the explicitly deployed VM power policy."""

from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.admin_access import AccessWriter, AdminUser, DBSession, _no_store
from app.api.errors import AppError
from app.api.schema import ApiModel
from app.db.models import (
    ProxmoxStatus,
    RemoteEnvironment,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLeaseSlot,
    WorkspaceReuseStatus,
    utcnow,
)
from app.workspaces.capacity import (
    PENDING,
    CapacityNode,
    CapacitySample,
    NodePolicy,
    PowerEnrollment,
    enrollment_matches,
    fresh,
    queued,
)
from app.workspaces.onboarding import assert_new_activity_allowed, require_connection_update_target
from app.workspaces.registration import admission_reason
from app.workspaces.vm_power import (
    DEFAULT_IDLE_MINUTES,
    VmPowerControl,
    VmPowerOperation,
    VmPowerPolicy,
    audit_power,
    dedicated_scope,
    matches,
    power_control,
    set_asset_power_preference,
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
    mode: Literal["AUTO", "ALWAYS_ON", "MANUAL"] | None = None
    exclusive: bool = Field(default=False, strict=True)
    confirm_enrollment: bool = Field(default=False, strict=True)


class ControlView(Admission):
    enrolled: bool = False
    effective_status: Literal["ACTIVE", "DISABLED", "PENDING", "REVIEW"]
    effective_reason: str | None
    phase: str
    worker_available: bool
    target_allowed: bool
    idle_due_at: datetime | None
    last_error: str | None
    operation_id: UUID | None


def _instance(session: Session, instance_id: UUID, lock: bool = False) -> WorkspaceInstance:
    query = select(WorkspaceInstance).where(WorkspaceInstance.id == instance_id)
    if lock:
        assert_new_activity_allowed(session, target_instance_id=instance_id)
        query = query.with_for_update().execution_options(populate_existing=True)
    row = session.scalar(query)
    if row is None:
        raise AppError("WORKSPACE_NOT_FOUND", "Windows asset not found", 404)
    return row


def _view(
    session: Session, control: VmPowerControl | None, instance: WorkspaceInstance
) -> ControlView:
    online = bool(control and worker_online(control, utcnow()))
    scope = dedicated_scope(
        session, instance, staging=instance.proxmox_status == ProxmoxStatus.STOPPED
    )
    entry = session.get(PowerEnrollment, instance.id)
    enrolled = bool(
        entry
        and control
        and enrollment_matches(entry, control.target_digest, scope)
        and matches(control, instance)
        and instance.vm_power_enabled
    )
    allowed = bool(
        online
        and control
        and matches(control, instance)
        and control.last_error != "POWER_SCOPE_CHANGED"
    )
    status: Literal["ACTIVE", "DISABLED", "PENDING", "REVIEW"]
    if not instance.vm_power_enabled:
        status, reason = "DISABLED", None
    elif control and (
        not matches(control, instance) or control.last_error == "POWER_SCOPE_CHANGED"
    ):
        status, reason = "REVIEW", "TARGET_BINDING_CHANGED"
    elif control and control.phase == "REVIEW":
        status, reason = "REVIEW", "POWER_REVIEW_REQUIRED"
    elif scope is None:
        status, reason = "PENDING", "DEDICATED_SCOPE_REQUIRED"
    elif instance.status == WorkspaceInstanceStatus.MAINTENANCE:
        status, reason = "PENDING", "ASSET_MAINTENANCE"
    elif entry and not enrolled:
        status, reason = "REVIEW", "TARGET_BINDING_CHANGED"
    elif not allowed:
        status, reason = "PENDING", "WORKER_OR_TARGET_UNAVAILABLE"
    elif not control or not control.enabled or control.scope_environment_id != scope:
        status, reason = "PENDING", "AWAITING_WORKER"
    else:
        status, reason = "ACTIVE", None
    return ControlView(
        revision=instance.vm_power_revision,
        enabled=instance.vm_power_enabled,
        mode=(
            "MANUAL"
            if not instance.vm_power_enabled
            else "ALWAYS_ON"
            if entry and entry.mode == "ALWAYS_ON"
            else "AUTO"
        ),
        enrolled=enrolled,
        exclusive=bool(entry and entry.exclusive and enrolled),
        effective_status=status,
        effective_reason=reason,
        phase=control.phase if control else "ONLINE",
        worker_available=online,
        target_allowed=allowed,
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
    assert_new_activity_allowed(session)
    if any(
        NodePolicy.model_validate(p).pressure_idle_minutes > data.idle_minutes
        for p in session.scalars(select(CapacityNode.policy).where(CapacityNode.revision > 0))
    ):
        raise _conflict()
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
    return _view(session, power_control(session, instance_id), instance)


@router.put(CONTROL_PATH)
def set_power_settings(
    instance_id: UUID, data: Admission, session: DBSession, admin: AccessWriter
) -> ControlView:
    instance = _instance(session, instance_id, lock=True)
    if data.mode and (data.mode != "MANUAL") != data.enabled:
        raise _conflict()
    if data.mode in {"AUTO", "ALWAYS_ON"}:
        if not data.confirm_enrollment or (data.mode == "AUTO" and not data.exclusive):
            raise AppError("POWER_ENROLLMENT_REQUIRED", "Confirm managed use", 409)
        scope = dedicated_scope(
            session, instance, staging=instance.proxmox_status == ProxmoxStatus.STOPPED
        )
        control = power_control(session, instance_id, lock=True)
        if (
            not scope
            or not control
            or not matches(control, instance)
            or not worker_online(control, utcnow())
        ):
            raise AppError("POWER_SCOPE_CHANGED", "Refresh the power target", 409)
        if (
            instance.status != WorkspaceInstanceStatus.AVAILABLE
            or instance.reuse_status != WorkspaceReuseStatus.READY
            or control.phase not in {"IDLE", "ONLINE", "PARKED", "DORMANT"}
        ):
            raise AppError("POWER_TARGET_BUSY", "Asset is not idle", 409)
        require_connection_update_target(session, instance)
        if admission_reason(instance, environment=session.get(RemoteEnvironment, scope)):
            raise AppError("POWER_SCOPE_CHANGED", "Verify current connection registration", 409)
        set_asset_power_preference(session, instance, True, admin.id, data.revision)
        instance.vm_power_revision = data.revision + 1
        session.merge(
            PowerEnrollment(
                instance_id=instance.id,
                mode=data.mode,
                exclusive=data.exclusive,
                environment_id=scope,
                target_digest=control.target_digest,
                confirmed_at=utcnow(),
            )
        )
        if data.mode == "ALWAYS_ON" and control.phase == "IDLE":
            control.phase, control.idle_due_at = "ONLINE", None
        if (
            instance.proxmox_status == ProxmoxStatus.STOPPED
            and control.phase == "ONLINE"
            and not control.operation_id
        ):
            control.phase = "DORMANT"
        control.scope_environment_id = scope
        control.enabled = True
        audit_power(
            session,
            "VM_POWER_ENROLLED",
            instance_id,
            "SUCCESS",
            {
                "mode": data.mode,
                "revision": instance.vm_power_revision,
                "exclusive": data.exclusive,
            },
            admin.id,
        )
    else:
        set_asset_power_preference(session, instance, data.enabled, admin.id, data.revision)
    session.commit()
    return _view(session, power_control(session, instance_id), instance)


class CapacityEdit(ApiModel):
    model_config = ConfigDict(extra="forbid")
    node: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9.-]{0,126}$")
    revision: int = Field(ge=0, strict=True)
    policy: NodePolicy


class CapacityPoint(ApiModel):
    bucket_at: datetime
    running: int
    cpu_percent: float
    available_bytes: int
    waiting: int


class CapacityView(CapacityEdit):
    sampled_at: datetime | None
    metrics: dict[str, int | float | str | None] | None
    waiting: int
    idle: int
    starting: int
    in_use: int
    history: list[CapacityPoint]


def _node_view(session: Session, row: CapacityNode) -> CapacityView:
    now = utcnow()
    node = row.node
    controls = session.scalars(select(VmPowerControl).where(VmPowerControl.node == node)).all()
    in_use = session.scalar(
        select(func.count())
        .select_from(WorkspaceLeaseSlot)
        .join(WorkspaceInstance, WorkspaceInstance.id == WorkspaceLeaseSlot.workspace_instance_id)
        .where(WorkspaceInstance.proxmox_node == node)
    )
    visible = (
        "running",
        "external_running",
        "total_bytes",
        "available_bytes",
        "reserve_bytes",
        "committed_bytes",
        "slots",
        "cpu_percent",
        "storage_percent",
        "reason",
    )
    metrics = None
    if fresh(row, now) and all(k in row.observation for k in visible):
        metrics = {k: row.observation[k] for k in visible}
        if not row.revision:
            metrics.update(reason="UNCONFIRMED", slots=0)
    history = session.scalars(
        select(CapacitySample)
        .where(CapacitySample.node == node, CapacitySample.bucket_at >= now - timedelta(days=7))
        .order_by(CapacitySample.bucket_at)
    )
    return CapacityView(
        node=node,
        revision=row.revision,
        policy=NodePolicy.model_validate(row.policy),
        sampled_at=row.sampled_at,
        metrics=metrics,
        waiting=len(queued(session, node)),
        idle=sum(c.phase == "IDLE" for c in controls),
        in_use=in_use or 0,
        starting=session.scalar(
            select(func.count())
            .select_from(VmPowerOperation)
            .where(
                VmPowerOperation.node == node,
                VmPowerOperation.action == "START",
                VmPowerOperation.state.in_(PENDING),
            )
        )
        or 0,
        history=[CapacityPoint(bucket_at=h.bucket_at, **h.metrics) for h in history],
    )


@router.get("/settings/vm-capacity")
def capacity_overview(session: DBSession, _admin: AdminUser) -> dict[str, list[CapacityView]]:
    nodes = session.scalars(select(CapacityNode).order_by(CapacityNode.node)).all()
    return {"nodes": [_node_view(session, row) for row in nodes]}


@router.put("/settings/vm-capacity")
def save_capacity(data: CapacityEdit, session: DBSession, admin: AccessWriter) -> CapacityView:
    assert_new_activity_allowed(session)
    row = session.get(CapacityNode, data.node, with_for_update=True, populate_existing=True)
    idle = session.get(VmPowerPolicy, 1)
    if (
        not row
        or row.node != data.node
        or row.revision != data.revision
        or not fresh(row, utcnow())
        or not row.observation.get("total_bytes")
        or data.policy.pressure_idle_minutes > (idle.idle_minutes if idle else DEFAULT_IDLE_MINUTES)
    ):
        raise _conflict()
    old = row.policy
    row.policy = data.policy.model_dump()
    row.revision += 1
    row.sampled_at = None
    row.dispatch = {"budget": row.dispatch.get("budget", {}), "changed": utcnow().isoformat()}
    row.observation = {**row.observation, "cpu_since": None}
    audit_power(
        session,
        "VM_CAPACITY_UPDATED",
        None,
        "SUCCESS",
        {"node": row.node, "revision": row.revision, "previous": old, "policy": row.policy},
        admin.id,
    )
    session.commit()
    return _node_view(session, row)
