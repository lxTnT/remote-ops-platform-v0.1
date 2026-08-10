"""Administrator workspace dashboard and audit queries for P2-004.

The read models in this module intentionally expose only de-identified
workspace facts.  Connection parameters, VM addresses, Proxmox identifiers,
request bodies and audit JSON are never returned by these endpoints.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import and_, exists, func, select
from sqlalchemy.orm import Session
from sqlalchemy.sql import Select
from sqlalchemy.sql.elements import ColumnElement

from app.api.auth import require_admin
from app.api.dependencies import get_db
from app.core.config import Settings, get_settings
from app.db.models import (
    AuditLog,
    Hospital,
    ProxmoxStatus,
    RemoteEnvironment,
    RemoteSession,
    User,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
    utcnow,
)

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])
DBSession = Annotated[Session, Depends(get_db)]
AdminUser = Annotated[User, Depends(require_admin)]
SettingsDependency = Annotated[Settings, Depends(get_settings)]

ACTIVE_LEASE_STATUSES = (
    WorkspaceLeaseStatus.LEASED,
    WorkspaceLeaseStatus.IN_USE,
    WorkspaceLeaseStatus.DISCONNECTED,
    WorkspaceLeaseStatus.RELEASING,
)
OCCUPIED_INSTANCE_STATUSES = {
    WorkspaceInstanceStatus.LEASED,
    WorkspaceInstanceStatus.IN_USE,
    WorkspaceInstanceStatus.DISCONNECTED,
    WorkspaceInstanceStatus.RELEASING,
}


class AdminWorkspaceSummaryResponse(BaseModel):
    workspace_total: int
    available_count: int
    occupied_count: int
    maintenance_count: int
    offline_count: int
    error_count: int
    abnormal_count: int
    snapshot_stale_count: int
    active_lease_count: int


class AdminSnapshotResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: Literal["FRESH", "STALE", "MISSING", "ERROR"]
    status: ProxmoxStatus | None
    last_synced_at: datetime | None
    last_error_at: datetime | None
    error_code: str | None


class AdminWorkspaceLeaseResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lease_id: UUID
    workspace_instance_id: UUID
    remote_environment_id: UUID
    hospital_id: UUID
    user_id: UUID
    user_name: str
    hospital_name: str
    remote_environment_name: str
    vm_name: str
    status: WorkspaceLeaseStatus
    started_at: datetime
    expected_end_at: datetime
    last_activity_at: datetime | None
    released_at: datetime | None
    occupied_seconds: int
    current_occupancy: bool
    consistency: Literal[
        "CONSISTENT",
        "ORPHAN_ACTIVE_LEASE",
        "INSTANCE_STATUS_MISMATCH",
        "ORPHAN_ACTIVE_SESSION",
    ]
    proxmox: AdminSnapshotResponse


class AdminWorkspaceLeaseListResponse(BaseModel):
    items: list[AdminWorkspaceLeaseResponse]
    offset: int
    limit: int
    total: int


class AdminAuditLogResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    actor_user_id: UUID | None
    actor_name: str | None
    action: str
    object_type: str
    object_id: UUID | None
    result: str
    occurred_at: datetime


class AdminAuditLogListResponse(BaseModel):
    items: list[AdminAuditLogResponse]
    offset: int
    limit: int
    total: int


def _snapshot_state(instance: WorkspaceInstance, settings: Settings) -> Literal[
    "FRESH", "STALE", "MISSING", "ERROR"
]:
    if instance.proxmox_last_error_at is not None and (
        instance.proxmox_last_synced_at is None
        or instance.proxmox_last_error_at > instance.proxmox_last_synced_at
    ):
        return "ERROR"
    if instance.proxmox_last_synced_at is None:
        return "MISSING"
    age_seconds = (utcnow() - instance.proxmox_last_synced_at).total_seconds()
    return "STALE" if age_seconds > settings.proxmox_snapshot_max_age_seconds else "FRESH"


def _snapshot_response(instance: WorkspaceInstance, settings: Settings) -> AdminSnapshotResponse:
    return AdminSnapshotResponse(
        state=_snapshot_state(instance, settings),
        status=instance.proxmox_status,
        last_synced_at=instance.proxmox_last_synced_at,
        last_error_at=instance.proxmox_last_error_at,
        error_code=instance.proxmox_last_error_code,
    )


def _summary_counts(
    session: Session,
) -> tuple[dict[WorkspaceInstanceStatus, int], int, dict[UUID, WorkspaceInstanceStatus]]:
    """Read instance/active-lease state in two bounded queries.

    The active instance set is included so an inconsistent ``AVAILABLE`` row
    with an active lease cannot be counted as free capacity.
    """

    instance_rows = session.execute(
        select(WorkspaceInstance.id, WorkspaceInstance.status, WorkspaceLease.id)
        .outerjoin(
            WorkspaceLease,
            and_(
                WorkspaceLease.workspace_instance_id == WorkspaceInstance.id,
                WorkspaceLease.status.in_(ACTIVE_LEASE_STATUSES),
            ),
        )
    ).all()
    status_counts: dict[WorkspaceInstanceStatus, int] = {}
    active_instance_statuses: dict[UUID, WorkspaceInstanceStatus] = {}
    for instance_id, status, active_lease_id in instance_rows:
        status_counts[status] = status_counts.get(status, 0) + 1
        if active_lease_id is not None:
            active_instance_statuses[instance_id] = status
    active_lease_count = int(
        session.scalar(
            select(func.count(WorkspaceLease.id)).where(
                WorkspaceLease.status.in_(ACTIVE_LEASE_STATUSES)
            )
        )
        or 0
    )
    return status_counts, active_lease_count, active_instance_statuses


@router.get("/workspaces/summary", response_model=AdminWorkspaceSummaryResponse)
def workspace_summary(
    session: DBSession,
    _admin: AdminUser,
    settings: SettingsDependency,
) -> AdminWorkspaceSummaryResponse:
    counts, active_lease_count, active_instance_statuses = _summary_counts(session)
    available = counts.get(WorkspaceInstanceStatus.AVAILABLE, 0) - sum(
        1
        for status in active_instance_statuses.values()
        if status == WorkspaceInstanceStatus.AVAILABLE
    )
    occupied = sum(counts.get(status, 0) for status in OCCUPIED_INSTANCE_STATUSES) + sum(
        1
        for status in active_instance_statuses.values()
        if status not in OCCUPIED_INSTANCE_STATUSES
    )
    maintenance = counts.get(WorkspaceInstanceStatus.MAINTENANCE, 0)
    offline = counts.get(WorkspaceInstanceStatus.OFFLINE, 0)
    error = counts.get(WorkspaceInstanceStatus.ERROR, 0)
    total = sum(counts.values())
    abnormal = total - available - occupied - maintenance - offline

    snapshot_rows = session.scalars(select(WorkspaceInstance)).all()
    snapshot_stale_count = sum(
        _snapshot_state(instance, settings) != "FRESH" for instance in snapshot_rows
    )
    return AdminWorkspaceSummaryResponse(
        workspace_total=total,
        available_count=available,
        occupied_count=occupied,
        maintenance_count=maintenance,
        offline_count=offline,
        error_count=error,
        abnormal_count=abnormal,
        snapshot_stale_count=snapshot_stale_count,
        active_lease_count=active_lease_count,
    )


def _lease_filters(
    *,
    status: WorkspaceLeaseStatus | None,
    user_id: UUID | None,
    hospital_id: UUID | None,
    remote_environment_id: UUID | None,
    workspace_instance_id: UUID | None,
    started_from: datetime | None,
    started_to: datetime | None,
    current_only: bool,
) -> list[ColumnElement[bool]]:
    conditions: list[ColumnElement[bool]] = []
    if current_only:
        conditions.append(WorkspaceLease.status.in_(ACTIVE_LEASE_STATUSES))
    if status is not None:
        conditions.append(WorkspaceLease.status == status)
    if user_id is not None:
        conditions.append(WorkspaceLease.user_id == user_id)
    if hospital_id is not None:
        conditions.append(RemoteEnvironment.hospital_id == hospital_id)
    if remote_environment_id is not None:
        conditions.append(WorkspaceLease.remote_environment_id == remote_environment_id)
    if workspace_instance_id is not None:
        conditions.append(WorkspaceLease.workspace_instance_id == workspace_instance_id)
    if started_from is not None:
        conditions.append(WorkspaceLease.started_at >= started_from)
    if started_to is not None:
        conditions.append(WorkspaceLease.started_at < started_to)
    return conditions


def _lease_select(conditions: list[ColumnElement[bool]]) -> Select[Any]:
    active_session = exists(
        select(RemoteSession.id).where(
            RemoteSession.lease_id == WorkspaceLease.id,
            RemoteSession.disconnected_at.is_(None),
        )
    ).label("has_active_session")
    statement = (
        select(
            WorkspaceLease,
            WorkspaceInstance,
            RemoteEnvironment,
            Hospital,
            User,
            WorkspaceLeaseSlot,
            active_session,
        )
        .join(WorkspaceInstance, WorkspaceInstance.id == WorkspaceLease.workspace_instance_id)
        .join(
            RemoteEnvironment,
            RemoteEnvironment.id == WorkspaceLease.remote_environment_id,
        )
        .join(Hospital, Hospital.id == RemoteEnvironment.hospital_id)
        .join(User, User.id == WorkspaceLease.user_id)
        .outerjoin(WorkspaceLeaseSlot, WorkspaceLeaseSlot.lease_id == WorkspaceLease.id)
    )
    if conditions:
        statement = statement.where(and_(*conditions))
    return statement


def _lease_response(
    *,
    lease: WorkspaceLease,
    instance: WorkspaceInstance,
    environment: RemoteEnvironment,
    hospital: Hospital,
    user: User,
    slot: WorkspaceLeaseSlot | None,
    has_active_session: bool,
    settings: Settings,
) -> AdminWorkspaceLeaseResponse:
    is_active = lease.status in ACTIVE_LEASE_STATUSES
    if has_active_session and not is_active:
        consistency: Literal[
            "CONSISTENT",
            "ORPHAN_ACTIVE_LEASE",
            "INSTANCE_STATUS_MISMATCH",
            "ORPHAN_ACTIVE_SESSION",
        ] = "ORPHAN_ACTIVE_SESSION"
    elif is_active and slot is None:
        consistency = "ORPHAN_ACTIVE_LEASE"
    elif is_active and instance.status not in OCCUPIED_INSTANCE_STATUSES:
        consistency = "INSTANCE_STATUS_MISMATCH"
    else:
        consistency = "CONSISTENT"
    end_at = lease.released_at or utcnow()
    occupied_seconds = max(0, int((end_at - lease.started_at).total_seconds()))
    return AdminWorkspaceLeaseResponse(
        lease_id=lease.id,
        workspace_instance_id=instance.id,
        remote_environment_id=environment.id,
        hospital_id=hospital.id,
        user_id=user.id,
        user_name=user.name,
        hospital_name=hospital.name,
        remote_environment_name=environment.name,
        vm_name=instance.vm_name,
        status=lease.status,
        started_at=lease.started_at,
        expected_end_at=lease.expected_end_at,
        last_activity_at=lease.last_activity_at,
        released_at=lease.released_at,
        occupied_seconds=occupied_seconds,
        current_occupancy=is_active,
        consistency=consistency,
        proxmox=_snapshot_response(instance, settings),
    )


@router.get("/workspace-leases", response_model=AdminWorkspaceLeaseListResponse)
def list_workspace_leases(
    session: DBSession,
    _admin: AdminUser,
    settings: SettingsDependency,
    status: WorkspaceLeaseStatus | None = None,
    user_id: UUID | None = None,
    hospital_id: UUID | None = None,
    remote_environment_id: UUID | None = None,
    workspace_instance_id: UUID | None = None,
    started_from: datetime | None = None,
    started_to: datetime | None = None,
    current_only: bool = False,
    offset: int = Query(default=0, ge=0, le=100_000),
    limit: int = Query(default=50, ge=1, le=100),
) -> AdminWorkspaceLeaseListResponse:
    conditions = _lease_filters(
        status=status,
        user_id=user_id,
        hospital_id=hospital_id,
        remote_environment_id=remote_environment_id,
        workspace_instance_id=workspace_instance_id,
        started_from=started_from,
        started_to=started_to,
        current_only=current_only,
    )
    total_subquery = _lease_select(conditions).subquery()
    total = int(session.scalar(select(func.count()).select_from(total_subquery)) or 0)
    rows = session.execute(
        _lease_select(conditions)
        .order_by(WorkspaceLease.started_at.desc(), WorkspaceLease.id.desc())
        .offset(offset)
        .limit(limit)
    ).all()
    items = [
        _lease_response(
            lease=lease,
            instance=instance,
            environment=environment,
            hospital=hospital,
            user=user,
            slot=slot,
            has_active_session=bool(has_active_session),
            settings=settings,
        )
        for lease, instance, environment, hospital, user, slot, has_active_session in rows
    ]
    return AdminWorkspaceLeaseListResponse(items=items, offset=offset, limit=limit, total=total)


@router.get("/audit-logs", response_model=AdminAuditLogListResponse)
def list_audit_logs(
    session: DBSession,
    _admin: AdminUser,
    actor_user_id: UUID | None = None,
    action: Annotated[str | None, Query(max_length=128)] = None,
    result: Annotated[str | None, Query(max_length=32)] = None,
    object_type: Annotated[str | None, Query(max_length=128)] = None,
    object_id: UUID | None = None,
    occurred_from: datetime | None = None,
    occurred_to: datetime | None = None,
    offset: int = Query(default=0, ge=0, le=100_000),
    limit: int = Query(default=50, ge=1, le=100),
) -> AdminAuditLogListResponse:
    conditions: list[ColumnElement[bool]] = []
    if actor_user_id is not None:
        conditions.append(AuditLog.actor_user_id == actor_user_id)
    if action is not None:
        conditions.append(AuditLog.action == action)
    if result is not None:
        conditions.append(AuditLog.result == result)
    if object_type is not None:
        conditions.append(AuditLog.object_type == object_type)
    if object_id is not None:
        conditions.append(AuditLog.object_id == object_id)
    if occurred_from is not None:
        conditions.append(AuditLog.occurred_at >= occurred_from)
    if occurred_to is not None:
        conditions.append(AuditLog.occurred_at < occurred_to)
    base = select(AuditLog.id).select_from(AuditLog)
    if conditions:
        base = base.where(and_(*conditions))
    total = int(session.scalar(select(func.count()).select_from(base.subquery())) or 0)
    statement = select(AuditLog, User).outerjoin(User, User.id == AuditLog.actor_user_id)
    if conditions:
        statement = statement.where(and_(*conditions))
    rows = session.execute(
        statement.order_by(AuditLog.occurred_at.desc(), AuditLog.id.desc())
        .offset(offset)
        .limit(limit)
    ).all()
    items = [
        AdminAuditLogResponse(
            id=audit.id,
            actor_user_id=audit.actor_user_id,
            actor_name=actor.name if actor is not None else None,
            action=audit.action,
            object_type=audit.object_type,
            object_id=audit.object_id,
            result=audit.result,
            occurred_at=audit.occurred_at,
        )
        for audit, actor in rows
    ]
    return AdminAuditLogListResponse(items=items, offset=offset, limit=limit, total=total)


__all__ = ["router"]
