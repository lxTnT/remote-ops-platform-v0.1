"""Persistent node policy, enrollment and owner-scoped cold-start queue."""

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import JSON, Boolean, Integer, String, select
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.db.base import Base
from app.db.models import WorkspaceInstance, WorkspaceLeaseAcquisition, table_args, utcnow
from app.db.types import UUIDBinary

if TYPE_CHECKING:
    from app.workspaces.wake_request import WorkspaceWakeRequest

PENDING = ("ISSUING", "TRACKING", "WAIT_RDP", "UNKNOWN")


class NodePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    max_running: int = Field(default=14, ge=1, le=256)
    reserve_gib: int = Field(default=32, ge=1, le=4096)
    reserve_percent: int = Field(default=15, ge=1, le=80)
    overhead_mib: int = Field(default=512, ge=0, le=8192)
    cpu_pause: int = Field(default=85, ge=1, le=100)
    cpu_resume: int = Field(default=70, ge=1, le=100)
    cpu_seconds: int = Field(default=60, ge=10, le=600)
    storage_pause: int = Field(default=90, ge=1, le=100)
    storage_resume: int = Field(default=85, ge=1, le=100)
    pressure_idle_minutes: int = Field(default=5, ge=1, le=1440)
    queue_minutes: int = Field(default=10, ge=1, le=10)

    @model_validator(mode="after")
    def valid_thresholds(self) -> "NodePolicy":
        if self.cpu_resume >= self.cpu_pause or self.storage_resume >= self.storage_pause:
            raise ValueError("Recovery thresholds must be lower than pause thresholds")
        return self


class CapacityNode(Base):
    __tablename__ = "vm_capacity_nodes"
    __table_args__ = table_args()
    node: Mapped[str] = mapped_column(String(128), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, default=0)
    policy: Mapped[dict[str, int]] = mapped_column(JSON, default=lambda: NodePolicy().model_dump())
    observation: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    sampled_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    dispatch: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class CapacitySample(Base):
    __tablename__ = "vm_capacity_samples"
    __table_args__ = table_args()
    node: Mapped[str] = mapped_column(String(128), primary_key=True)
    bucket_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), primary_key=True)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON)


class PowerEnrollment(Base):
    __tablename__ = "vm_power_enrollments"
    __table_args__ = table_args()
    instance_id: Mapped[UUID] = mapped_column(UUIDBinary(), primary_key=True)
    mode: Mapped[str] = mapped_column(String(16))
    target_digest: Mapped[str] = mapped_column(String(64))
    environment_id: Mapped[UUID] = mapped_column(UUIDBinary())
    confirmed_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6))
    exclusive: Mapped[bool] = mapped_column(Boolean)


def fresh(row: CapacityNode, now: datetime) -> bool:
    return bool(row.sampled_at and now - timedelta(seconds=30) <= row.sampled_at <= now)


def enrollment_matches(entry: PowerEnrollment, digest: str, scope: UUID | None) -> bool:
    return (
        entry.target_digest == digest
        and entry.environment_id == scope
        and (entry.mode == "ALWAYS_ON" or (entry.mode == "AUTO" and entry.exclusive))
    )


def queued(db: Session, node: str) -> list[tuple["WorkspaceWakeRequest", datetime]]:
    from app.workspaces.vm_power import VmPowerControl, VmPowerOperation
    from app.workspaces.wake_request import STARTING, WorkspaceWakeRequest

    rows = db.execute(
        select(WorkspaceWakeRequest, WorkspaceLeaseAcquisition.created_at)
        .join(WorkspaceLeaseAcquisition, WorkspaceLeaseAcquisition.id == WorkspaceWakeRequest.id)
        .join(VmPowerControl, VmPowerControl.wake_request_id == WorkspaceWakeRequest.id)
        .outerjoin(VmPowerOperation, VmPowerOperation.id == VmPowerControl.operation_id)
        .where(
            VmPowerControl.phase.in_(("STARTING", "STOPPING")),
            (
                VmPowerOperation.id.is_(None)
                | (VmPowerOperation.action != "START")
                | VmPowerOperation.state.not_in(PENDING)
            ),
            VmPowerControl.node == node,
            VmPowerControl.instance_id == WorkspaceWakeRequest.instance_id,
            WorkspaceLeaseAcquisition.result_error_code == STARTING,
            WorkspaceLeaseAcquisition.lease_id.is_(None),
        )
        .order_by(WorkspaceLeaseAcquisition.created_at, WorkspaceWakeRequest.id)
    ).all()
    return [(req, created) for req, created in rows]


def queue_deadline(
    request: "WorkspaceWakeRequest", created: datetime, node: CapacityNode | None
) -> datetime:
    minutes = NodePolicy.model_validate(node.policy).queue_minutes if node else 10
    return min(request.deadline_at - timedelta(minutes=5), created + timedelta(minutes=minutes))


def queue_progress(db: Session, request_id: UUID) -> dict[str, Any]:
    from app.workspaces.vm_power import VmPowerControl, VmPowerOperation
    from app.workspaces.wake_request import WorkspaceWakeRequest

    request = db.get(WorkspaceWakeRequest, request_id)
    if not request:
        return {}
    ctl = db.get(VmPowerControl, request.instance_id)
    if not ctl or ctl.wake_request_id != request_id:
        return {}
    node = db.get(CapacityNode, ctl.node)
    pending = queued(db, ctl.node)
    position = next((i for i, (r, _) in enumerate(pending) if r.id == request_id), None)
    operation = db.get(VmPowerOperation, ctl.operation_id) if ctl.operation_id else None
    deadline = request.deadline_at
    reason = None
    if ctl.phase == "READY" or (
        operation and operation.action == "START" and operation.state == "WAIT_RDP"
    ):
        stage = "WAIT_RDP"
    elif (
        operation and operation.action == "START" and operation.state not in {"SUCCEEDED", "FAILED"}
    ):
        stage = "STARTING"
    else:
        if position is None:
            return {}
        stage = "QUEUED"
        deadline = queue_deadline(request, pending[position][1], node)
        if not node or not node.revision:
            reason = "UNCONFIRMED"
        elif not fresh(node, utcnow()):
            reason = "UNKNOWN"
        else:
            reason = node.dispatch.get("waiting", {}).get(str(request_id)) or "BUSY"
            if node.dispatch.get("reclaim_for") == str(request_id) and reason in {
                "COUNT",
                "MEMORY",
            }:
                stage = "RECLAIMING"
    return dict(
        stage=stage,
        ahead=position if stage in {"QUEUED", "RECLAIMING"} else 0,
        deadline_at=deadline,
        reason=reason,
        cancellable=True,
    )


def registered_ids(db: Session, node: str) -> set[int]:
    return set(
        db.scalars(
            select(WorkspaceInstance.proxmox_vm_id).where(WorkspaceInstance.proxmox_node == node)
        )
    )
