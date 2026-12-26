"""Original application retained while an explicitly managed desktop wakes up."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import ForeignKey, Integer, String, select
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.api.errors import AppError
from app.auth.hospital_access import require_hospital_access
from app.db.base import Base
from app.db.models import (
    Hospital,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    User,
    UserStatus,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLeaseAcquisition,
    WorkspaceReuseStatus,
    table_args,
)
from app.db.types import UUIDBinary
from app.workspaces.asset_membership import asset_is_member
from app.workspaces.vm_power import power_control

STARTING = "WORKSPACE_STARTING"
FAILED = "WORKSPACE_START_FAILED"


class WorkspaceWakeRequest(Base):
    __tablename__ = "workspace_wake_requests"
    __table_args__ = table_args()

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(), ForeignKey("workspace_lease_acquisitions.id"), primary_key=True
    )
    instance_id: Mapped[UUID] = mapped_column(UUIDBinary(), ForeignKey("workspace_instances.id"))
    environment_id: Mapped[UUID] = mapped_column(UUIDBinary(), ForeignKey("remote_environments.id"))
    duration_minutes: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(String(500))
    ticket_no: Mapped[str | None] = mapped_column(String(128))
    deadline_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6))


class WakeQueued(Exception):
    def __init__(self, request_id: UUID):
        super().__init__(STARTING)
        self.request_id = request_id


def assert_power_edit_allowed(
    session: Session, instance_id: UUID, *, status_only: bool = False
) -> None:
    """Called after the asset lock; an operation must finish before changing its target."""
    from app.workspaces.vm_snapshots import snapshot_operation
    from app.workspaces.network import AssetNetwork

    network = session.get(AssetNetwork, instance_id, with_for_update=True)
    if network and network.reservation:
        raise AppError("INSTANCE_POWER_OPERATION", "Network verification in progress", 409)
    if snapshot_operation(session, instance_id, lock=True):
        raise AppError("SNAPSHOT_IN_PROGRESS", "This asset has a pending snapshot operation", 409)
    control = power_control(session, instance_id, lock=True)
    if control and (
        control.wake_request_id
        or control.phase in {"STOPPING", "STARTING", "READY", "REVIEW"}
        or (control.phase == "PARKED" and not status_only)
    ):
        raise AppError(
            "INSTANCE_POWER_OPERATION", "Managed power operation requires resolution", 409
        )


def wake_authorized(
    session: Session, request_id: UUID, instance_id: UUID, now: datetime, *, locked: bool = False
) -> bool:
    """Re-check the original person and target, never an owner supplied by the browser."""
    row = session.execute(
        select(WorkspaceWakeRequest, WorkspaceLeaseAcquisition.user_id)
        .join(WorkspaceLeaseAcquisition, WorkspaceLeaseAcquisition.id == WorkspaceWakeRequest.id)
        .join(User, User.id == WorkspaceLeaseAcquisition.user_id)
        .where(
            WorkspaceWakeRequest.id == request_id,
            WorkspaceWakeRequest.instance_id == instance_id,
            WorkspaceWakeRequest.deadline_at > now,
            WorkspaceLeaseAcquisition.result_error_code == STARTING,
            WorkspaceLeaseAcquisition.lease_id.is_(None),
            User.status == UserStatus.ACTIVE,
        )
    ).one_or_none()
    if row is None:
        return False
    request, user_id = row
    env = session.get(RemoteEnvironment, request.environment_id)
    instance = session.get(WorkspaceInstance, instance_id)
    if env is None or env.status != RemoteEnvironmentStatus.ENABLED or instance is None:
        return False
    hospital = session.get(Hospital, env.hospital_id)
    if not hospital or not hospital.enabled or hospital.feishu_record_id is None:
        return False
    if (
        instance.status != WorkspaceInstanceStatus.AVAILABLE
        or instance.reuse_status != WorkspaceReuseStatus.READY
    ):
        return False
    if not asset_is_member(session, env, instance):
        return False
    try:
        require_hospital_access(session, user_id, env.hospital_id, locked=locked)
    except AppError as exc:
        if exc.code == "HOSPITAL_ACCESS_DENIED":
            return False
        raise
    return True
