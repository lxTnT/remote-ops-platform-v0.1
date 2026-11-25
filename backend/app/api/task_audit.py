"""Read-only administrator view of existing task records."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import Select, case, func, literal, null, select
from sqlalchemy.orm import Session

from app.api.admin_workspaces import _utc_query_time
from app.api.auth import require_admin
from app.api.dependencies import get_db
from app.api.errors import AppError
from app.api.ops_health import SYNC_REASON_CODES
from app.api.schema import ApiModel
from app.db.models import (
    AuditLog,
    RemoteEnvironment,
    SyncRun,
    SyncRunStatus,
    User,
    WorkspaceInstance,
    WorkspaceLease,
)
from app.proxmox.provider import ProxmoxFailureReason
from app.sync.service import FeishuHospitalSyncService

router = APIRouter(prefix="/api/v1/admin", tags=["task-audit"])
DBSession = Annotated[Session, Depends(get_db)]
AdminUser = Annotated[User, Depends(require_admin)]
TaskKind = Literal["FEISHU_SYNC", "PVE_REFRESH", "LEASE_RELEASE"]
TaskResult = Literal[
    "RUNNING", "SUCCEEDED", "FAILED", "PARTIAL", "UNAVAILABLE", "REQUESTED", "DISCARDED", "UNKNOWN"
]

PVE_ACTIONS = ("PROXMOX_STATUS_REFRESHED", "PROXMOX_STATUS_REFRESH_FAILED")
LEASE_REQUEST_ACTIONS = (
    "LEASE_EXPIRY_RELEASE_REQUESTED",
    "LEASE_HOSPITAL_ACCESS_RELEASE_REQUESTED",
    "LEASE_RELEASE_RETRY_REQUESTED",
)
LEASE_ACTIONS = (*LEASE_REQUEST_ACTIONS, "LEASE_EXPIRED", "LEASE_RELEASE_FAILED")
PVE_REASON_CODES = frozenset(reason.value for reason in ProxmoxFailureReason) | {
    "abandoned",
    "SUPERSEDED",
    "TIME_ANOMALY",
    "DEADLINE_EXCEEDED",
    "ELIGIBILITY_CHANGED",
}
LEASE_REASON_CODES = frozenset(
    {
        "lease_expired",
        "hospital_access_revoked",
        "LEASE_NOT_FOUND",
        "LEASE_FORBIDDEN",
        "LEASE_DISCONNECT_REQUIRED",
        "LEASE_RELEASE_REASON_REQUIRED",
        "LEASE_STATE_CONFLICT",
        "WORKSPACE_NOT_FOUND",
        "WORKSPACE_STATE_CONFLICT",
        "GUACAMOLE_REVOKE_PENDING",
        "LEASE_DISCONNECT_WITNESS_REQUIRED",
        "LEASE_SESSIONS_ACTIVE",
        "FILE_TRANSFER_PENDING",
    }
)
SAFE_REASON_CODES = {
    "FEISHU_SYNC": SYNC_REASON_CODES,
    "PVE_REFRESH": PVE_REASON_CODES,
    "LEASE_RELEASE": LEASE_REASON_CODES,
}


class TaskAuditItem(ApiModel):
    id: UUID
    kind: TaskKind
    action: str
    result: TaskResult
    occurred_at: datetime
    finished_at: datetime | None
    target_id: UUID | None
    target_name: str | None
    reason_code: str | None


class TaskAuditPage(ApiModel):
    items: list[TaskAuditItem]
    total: int
    offset: int
    limit: int


def _sync_records() -> Select[Any]:
    result = case(
        {
            SyncRunStatus.RUNNING: "RUNNING",
            SyncRunStatus.SUCCEEDED: "SUCCEEDED",
            SyncRunStatus.FAILED: "FAILED",
            SyncRunStatus.PARTIAL: "PARTIAL",
            SyncRunStatus.SOURCE_UNAVAILABLE: "UNAVAILABLE",
        },
        value=SyncRun.status,
        else_="UNKNOWN",
    )
    return select(
        SyncRun.id,
        literal("FEISHU_SYNC").label("action"),
        result.label("result"),
        SyncRun.started_at.label("occurred_at"),
        SyncRun.finished_at,
        SyncRun.id.label("target_id"),
        null().label("target_name"),
        SyncRun.error_code.label("reason_code"),
    ).where(SyncRun.provider == FeishuHospitalSyncService.provider_name)


def _pve_records() -> Select[Any]:
    result = case(
        (
            AuditLog.action == "PROXMOX_STATUS_REFRESHED",
            case((AuditLog.result == "SUCCESS", "SUCCEEDED"), else_="UNKNOWN"),
        ),
        (AuditLog.result == "FAILURE", "FAILED"),
        (AuditLog.result == "DISCARDED", "DISCARDED"),
        else_="UNKNOWN",
    )
    return (
        select(
            AuditLog.id,
            AuditLog.action,
            result.label("result"),
            AuditLog.occurred_at,
            null().label("finished_at"),
            AuditLog.object_id.label("target_id"),
            WorkspaceInstance.vm_name.label("target_name"),
            AuditLog.change_summary["reason"].as_string().label("reason_code"),
        )
        .select_from(AuditLog)
        .outerjoin(WorkspaceInstance, WorkspaceInstance.id == AuditLog.object_id)
        .where(AuditLog.object_type == "WORKSPACE_INSTANCE", AuditLog.action.in_(PVE_ACTIONS))
    )


def _lease_records() -> Select[Any]:
    result = case(
        (AuditLog.result == "FAILURE", "FAILED"),
        (
            (AuditLog.result == "SUCCESS") & AuditLog.action.in_(LEASE_REQUEST_ACTIONS),
            "REQUESTED",
        ),
        ((AuditLog.result == "SUCCESS") & (AuditLog.action == "LEASE_EXPIRED"), "SUCCEEDED"),
        else_="UNKNOWN",
    )
    reason = case(
        (
            AuditLog.action.in_(
                ("LEASE_EXPIRY_RELEASE_REQUESTED", "LEASE_HOSPITAL_ACCESS_RELEASE_REQUESTED")
            ),
            AuditLog.change_summary["reason"].as_string(),
        ),
        (
            AuditLog.action == "LEASE_RELEASE_FAILED",
            AuditLog.change_summary["error_code"].as_string(),
        ),
    )
    return (
        select(
            AuditLog.id,
            AuditLog.action,
            result.label("result"),
            AuditLog.occurred_at,
            null().label("finished_at"),
            AuditLog.object_id.label("target_id"),
            RemoteEnvironment.name.label("target_name"),
            reason.label("reason_code"),
        )
        .select_from(AuditLog)
        .outerjoin(WorkspaceLease, WorkspaceLease.id == AuditLog.object_id)
        .outerjoin(RemoteEnvironment, RemoteEnvironment.id == WorkspaceLease.remote_environment_id)
        .where(AuditLog.object_type == "WORKSPACE_LEASE", AuditLog.action.in_(LEASE_ACTIONS))
    )


@router.get("/task-audit", response_model=TaskAuditPage)
def list_task_audit(
    session: DBSession,
    _admin: AdminUser,
    response: Response,
    kind: TaskKind = "FEISHU_SYNC",
    target_id: UUID | None = None,
    occurred_from: datetime | None = None,
    occurred_to: datetime | None = None,
    result: TaskResult | None = None,
    offset: int = Query(default=0, ge=0, le=100_000),
    limit: int = Query(default=20, ge=1, le=100),
) -> TaskAuditPage:
    response.headers["Cache-Control"] = "no-store"
    source = {
        "FEISHU_SYNC": _sync_records,
        "PVE_REFRESH": _pve_records,
        "LEASE_RELEASE": _lease_records,
    }
    statement = source[kind]()
    fields = statement.selected_columns

    try:
        if occurred_from is not None:
            statement = statement.where(fields.occurred_at >= _utc_query_time(occurred_from))
        if occurred_to is not None:
            statement = statement.where(fields.occurred_at < _utc_query_time(occurred_to))
    except OverflowError as exc:
        raise AppError("VALIDATION_ERROR", "Task audit time is outside UTC range", 422) from exc
    if result is not None:
        statement = statement.where(fields.result == result)
    if target_id is not None:
        statement = statement.where(fields.target_id == target_id)

    with session.no_autoflush:
        total = int(session.scalar(select(func.count()).select_from(statement.subquery())) or 0)
        rows = session.execute(
            statement.order_by(fields.occurred_at.desc(), fields.id.desc())
            .offset(offset)
            .limit(limit)
        ).mappings()
        items = [
            TaskAuditItem.model_validate(
                {
                    **row,
                    "kind": kind,
                    "reason_code": (
                        row.reason_code if row.reason_code in SAFE_REASON_CODES[kind] else None
                    ),
                }
            )
            for row in rows
        ]
    return TaskAuditPage(items=items, total=total, offset=offset, limit=limit)
