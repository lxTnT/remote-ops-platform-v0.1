"""Persistent VM power state, separate from workspace occupancy and PVE observations."""

from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import Boolean, ForeignKey, Index, Integer, String, or_, select
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.orm import Mapped, Session, mapped_column
from sqlalchemy.sql.elements import ColumnElement

from app.api.errors import AppError
from app.db.base import Base
from app.db.models import (
    AuditLog,
    Hospital,
    RemoteEnvironment,
    RemoteEnvironmentAsset,
    RemoteEnvironmentStatus,
    WorkspaceInstance,
    WorkspacePolicy,
    table_args,
    utcnow,
    uuid_column,
)
from app.db.types import UUIDBinary
from app.workspaces.capacity import PowerEnrollment

DEFAULT_IDLE_MINUTES = 30
HEARTBEAT_SECONDS = 90


class VmPowerPolicy(Base):
    __tablename__ = "vm_power_policy"
    __table_args__ = table_args()
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    idle_minutes: Mapped[int] = mapped_column(Integer, nullable=False)


class VmPowerControl(Base):
    __tablename__ = "vm_power_controls"
    __table_args__ = table_args(Index("ix_vm_power_due", "phase", "idle_due_at"))
    instance_id: Mapped[UUID] = mapped_column(
        UUIDBinary(), ForeignKey("workspace_instances.id", ondelete="RESTRICT"), primary_key=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    node: Mapped[str] = mapped_column(String(128), nullable=False)
    vm_id: Mapped[int] = mapped_column(Integer, nullable=False)
    connection_id: Mapped[str] = mapped_column(String(255), nullable=False)
    target_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    scope_environment_id: Mapped[UUID | None] = mapped_column(UUIDBinary())
    capability_observed_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False)
    phase: Mapped[str] = mapped_column(String(16), nullable=False, default="ONLINE")
    idle_due_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    wake_request_id: Mapped[UUID | None] = mapped_column(UUIDBinary())
    operation_id: Mapped[UUID | None] = mapped_column(UUIDBinary())
    last_error: Mapped[str | None] = mapped_column(String(64))


class VmPowerOperation(Base):
    __tablename__ = "vm_power_operations"
    __table_args__ = table_args(Index("ix_vm_power_node_running", "node", "action", "state"))
    id = uuid_column()
    instance_id: Mapped[UUID] = mapped_column(
        UUIDBinary(), ForeignKey("workspace_instances.id", ondelete="RESTRICT"), nullable=False
    )
    node: Mapped[str] = mapped_column(String(128), nullable=False)
    vm_id: Mapped[int] = mapped_column(Integer, nullable=False)
    target_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    action: Mapped[Literal["START", "SHUTDOWN"]] = mapped_column(String(8), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    issued_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    task_upid: Mapped[str | None] = mapped_column(String(255))
    error: Mapped[str | None] = mapped_column(String(64))


def power_control(
    session: Session, instance_id: UUID, *, lock: bool = False
) -> VmPowerControl | None:
    query = select(VmPowerControl).where(VmPowerControl.instance_id == instance_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return session.scalar(query)


def matches(control: VmPowerControl, instance: WorkspaceInstance) -> bool:
    return (control.node, control.vm_id, control.connection_id) == (
        instance.proxmox_node,
        instance.proxmox_vm_id,
        instance.guacamole_connection_id,
    )


def worker_online(control: VmPowerControl, now: datetime) -> bool:
    return now - timedelta(seconds=HEARTBEAT_SECONDS) <= control.capability_observed_at <= now


def set_asset_power_preference(
    session: Session,
    instance: WorkspaceInstance,
    enabled: bool,
    actor_id: UUID,
    expected_revision: int | None = None,
) -> None:
    """The caller holds the asset lock. Changing a preference never issues a PVE task."""
    if expected_revision is not None and expected_revision != instance.vm_power_revision:
        raise AppError("POWER_POLICY_CONFLICT", "Reload the current power policy", 409)
    if instance.vm_power_enabled == enabled:
        return
    instance.vm_power_enabled = enabled
    instance.vm_power_revision += 1
    ctl = power_control(session, instance.id, lock=True)
    if not enabled:
        entry = session.get(PowerEnrollment, instance.id, with_for_update=True)
        if entry:
            session.delete(entry)
    if ctl and not enabled:
        ctl.enabled = False
        if ctl.phase in {"IDLE", "DORMANT"}:
            ctl.phase, ctl.idle_due_at = "ONLINE", None
        elif ctl.phase == "REVIEW" and not ctl.wake_request_id:
            operation = (
                session.get(VmPowerOperation, ctl.operation_id) if ctl.operation_id else None
            )
            if operation and operation.action == "SHUTDOWN" and operation.state == "SUCCEEDED":
                ctl.phase, ctl.idle_due_at = "PARKED", None
                ctl.last_error = None
            elif operation is None or operation.state in {"FAILED", "SUCCEEDED"}:
                # Keep uncertain submissions for original-task recovery. Once a
                # known outcome is disarmed, a future shutdown needs a new release.
                ctl.phase, ctl.idle_due_at = "ONLINE", None
                ctl.operation_id = ctl.last_error = None
    audit_power(
        session,
        "VM_POWER_MANAGEMENT_CHANGED",
        instance.id,
        "SUCCESS",
        {
            "enabled": enabled,
            "revision": instance.vm_power_revision,
        },
        actor_id,
    )


def dedicated_scope(
    session: Session, instance: WorkspaceInstance, *, staging: bool = False
) -> UUID | None:
    """Every link counts, including dormant hospitals that could later be enabled."""
    linked = select(RemoteEnvironmentAsset.remote_environment_id).where(
        RemoteEnvironmentAsset.workspace_instance_id == instance.id
    )
    clauses: list[ColumnElement[bool]] = [RemoteEnvironment.id.in_(linked)]
    if instance.dedicated_environment_id is not None:
        clauses.append(RemoteEnvironment.id == instance.dedicated_environment_id)
    if instance.pool_id is not None:
        clauses.append(
            (RemoteEnvironment.workspace_pool_id == instance.pool_id)
            & RemoteEnvironment.asset_list_enabled.is_(False)
        )
    rows = session.scalars(select(RemoteEnvironment).where(or_(*clauses)).limit(2)).all()
    if len(rows) != 1 or not (
        rows[0].status == RemoteEnvironmentStatus.ENABLED
        or (staging and rows[0].asset_list_enabled
            and rows[0].status == RemoteEnvironmentStatus.CONFIGURING)
    ):
        return None
    env = rows[0]
    hospital = session.get(Hospital, env.hospital_id)
    if hospital is None or not hospital.enabled or hospital.feishu_record_id is None:
        return None
    if env.asset_list_enabled:
        members = session.scalars(
            select(RemoteEnvironmentAsset.workspace_instance_id)
            .where(RemoteEnvironmentAsset.remote_environment_id == env.id)
            .limit(2)
        ).all()
        return env.id if list(members) == [instance.id] else None
    return (
        env.id
        if env.workspace_policy == WorkspacePolicy.DEDICATED
        and instance.dedicated_environment_id == env.id
        else None
    )


def audit_power(
    session: Session,
    action: str,
    object_id: UUID | None,
    result: str,
    summary: dict[str, object],
    actor_id: UUID | None = None,
) -> None:
    session.add(
        AuditLog(
            actor_user_id=actor_id,
            action=action,
            object_type="VM_POWER",
            object_id=object_id,
            result=result,
            change_summary=summary,
        )
    )


def power_admission(
    control: VmPowerControl | None, instance: WorkspaceInstance, wake_request_id: UUID | None = None
) -> Literal["WARM", "COLD", "BLOCKED"]:
    if control is None:
        return "WARM"
    if not control.enabled or not instance.vm_power_enabled:
        if (
            control.phase == "READY"
            and wake_request_id
            and wake_request_id == control.wake_request_id
        ):
            return "WARM"
        if control.phase in {"STARTING", "STOPPING", "READY", "REVIEW"} or control.wake_request_id:
            return "BLOCKED"
        return "WARM"
    if not matches(control, instance):
        return "BLOCKED"
    if control.phase in {"ONLINE", "IDLE"} and control.wake_request_id is None:
        return "WARM"
    if not worker_online(control, utcnow()):
        return "BLOCKED"
    if control.phase == "READY" and wake_request_id and control.wake_request_id == wake_request_id:
        return "WARM"
    if control.phase in {"PARKED", "DORMANT", "STOPPING"} and control.wake_request_id is None:
        return "COLD"
    return "BLOCKED"


def mark_released(session: Session, instance: WorkspaceInstance, now: datetime) -> None:
    control = power_control(session, instance.id, lock=True)
    if (
        instance.vm_power_enabled
        and control
        and control.enabled
        and matches(control, instance)
        and control.phase == "ONLINE"
        and worker_online(control, utcnow())
        and control.scope_environment_id is not None
        and control.scope_environment_id == dedicated_scope(session, instance)
    ):
        enrollment = session.get(PowerEnrollment, instance.id)
        if enrollment and enrollment.mode != "AUTO":
            return
        policy = session.get(VmPowerPolicy, 1)
        control.phase = "IDLE"
        control.idle_due_at = now + timedelta(
            minutes=policy.idle_minutes if policy else DEFAULT_IDLE_MINUTES
        )


def cancel_idle(session: Session, instance: WorkspaceInstance) -> None:
    control = power_control(session, instance.id, lock=True)
    if control and control.phase == "IDLE":
        control.phase = "ONLINE"
        control.idle_due_at = None


def reserve_wake(
    session: Session, instance: WorkspaceInstance, request_id: UUID, now: datetime
) -> None:
    control = power_control(session, instance.id, lock=True)
    if not control or power_admission(control, instance) != "COLD":
        raise AppError("WORKSPACE_BUSY", "The workspace is no longer available", 409)
    control.wake_request_id = request_id
    if control.phase in {"PARKED", "DORMANT"}:
        control.phase = "STARTING"


def release_wake(session: Session, instance_id: UUID, request_id: UUID) -> None:
    from app.workspaces.network import AssetNetwork, NetworkWait

    session.flush()
    waiting = session.get(NetworkWait, request_id, with_for_update=True, populate_existing=True)
    if waiting and waiting.instance_id != instance_id:
        raise AppError("POWER_QUEUE_CONFLICT", "Request target changed", 409)
    if waiting and waiting.instance_id == instance_id:
        waiting.finished = True
        network = session.get(
            AssetNetwork, instance_id, with_for_update=True, populate_existing=True
        )
        if network and network.reservation == request_id:
            network.reservation = None
    control = power_control(session, instance_id, lock=True)
    if control is None or control.wake_request_id != request_id:
        return
    control.wake_request_id = None
    if control.phase == "STARTING":
        operation = (
            session.get(VmPowerOperation, control.operation_id) if control.operation_id else None
        )
        if operation and operation.action == "SHUTDOWN" and operation.state == "SUCCEEDED":
            control.phase = "PARKED"
        elif not operation or operation.state in {"SUCCEEDED", "FAILED"}:
            control.phase = "DORMANT" if control.enabled else "ONLINE"
    if control.phase == "READY":
        control.phase = "ONLINE"
        instance = session.get(WorkspaceInstance, instance_id)
        if instance:
            session.flush()
            mark_released(session, instance, utcnow())


def finish_wake(session: Session, instance: WorkspaceInstance, request_id: UUID) -> None:
    control = power_control(session, instance.id, lock=True)
    if not control or control.phase != "READY" or control.wake_request_id != request_id:
        raise AppError("WORKSPACE_START_FAILED", "The wake reservation changed", 409)
    control.phase = "ONLINE"
    control.wake_request_id = None
    control.idle_due_at = None
