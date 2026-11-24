"""Read-only, redacted file-transfer records across workspace leases."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.admin_workspaces import _utc_query_time
from app.api.auth import require_admin
from app.api.dependencies import get_db
from app.api.errors import AppError
from app.api.schema import ApiModel
from app.db.models import (
    FileTransferRecord,
    Hospital,
    RemoteEnvironment,
    TransferDirection,
    TransferStatus,
    User,
    WorkspaceLease,
)

router = APIRouter(prefix="/api/v1/admin", tags=["file-transfer-audit"])
DBSession = Annotated[Session, Depends(get_db)]
AdminUser = Annotated[User, Depends(require_admin)]

# Terminal reasons can originate outside the API, so only publish fixed protocol codes.
SAFE_TRANSFER_REASON_CODES = frozenset(
    {
        "GLOBAL_TRANSFER_DISABLED",
        "INVALID_BLOB_BASE64",
        "TRANSFER_BLOCKED",
        "TRANSFER_CANCELLED",
        "TRANSFER_COMPLETED",
        "TRANSFER_EXPIRED",
        "TRANSFER_FAILED",
        "TRANSFER_FORCE_CANCELLED",
        "TRANSFER_RELEASE_TIMEOUT",
        "TRANSFER_STARTED",
        "TUNNEL_CLOSED",
        "TUNNEL_DISCONNECTED",
    }
)


class FileTransferAuditItem(ApiModel):
    id: UUID
    lease_id: UUID
    hospital_name: str
    environment_name: str
    operator_name: str | None
    direction: TransferDirection
    status: TransferStatus
    byte_count: int
    started_at: datetime
    finished_at: datetime | None
    reason_code: str | None


class FileTransferAuditPage(ApiModel):
    items: list[FileTransferAuditItem]
    total: int
    offset: int
    limit: int


@router.get("/file-transfer-audit", response_model=FileTransferAuditPage)
def list_file_transfer_audit(
    session: DBSession,
    _admin: AdminUser,
    response: Response,
    started_from: datetime | None = None,
    started_to: datetime | None = None,
    hospital_name: Annotated[str | None, Query(max_length=120)] = None,
    operator_name: Annotated[str | None, Query(max_length=120)] = None,
    direction: TransferDirection | None = None,
    status: TransferStatus | None = None,
    lease_id: UUID | None = None,
    offset: int = Query(default=0, ge=0, le=100_000),
    limit: int = Query(default=20, ge=1, le=100),
) -> FileTransferAuditPage:
    response.headers["Cache-Control"] = "no-store"
    statement = (
        select(
            FileTransferRecord.id,
            FileTransferRecord.lease_id,
            Hospital.name.label("hospital_name"),
            RemoteEnvironment.name.label("environment_name"),
            User.name.label("operator_name"),
            FileTransferRecord.direction,
            FileTransferRecord.status,
            FileTransferRecord.byte_count,
            FileTransferRecord.started_at,
            FileTransferRecord.finished_at,
            FileTransferRecord.reason_code,
        )
        .select_from(FileTransferRecord)
        .join(WorkspaceLease, WorkspaceLease.id == FileTransferRecord.lease_id)
        .join(RemoteEnvironment, RemoteEnvironment.id == WorkspaceLease.remote_environment_id)
        .join(Hospital, Hospital.id == RemoteEnvironment.hospital_id)
        .outerjoin(User, User.id == FileTransferRecord.operator_id)
    )
    try:
        if started_from is not None:
            statement = statement.where(
                FileTransferRecord.started_at >= _utc_query_time(started_from)
            )
        if started_to is not None:
            statement = statement.where(FileTransferRecord.started_at < _utc_query_time(started_to))
    except OverflowError as exc:
        raise AppError("VALIDATION_ERROR", "Transfer audit time is outside UTC range", 422) from exc

    if hospital_name and hospital_name.strip():
        statement = statement.where(Hospital.name.icontains(hospital_name.strip(), autoescape=True))
    if operator_name and operator_name.strip():
        statement = statement.where(User.name.icontains(operator_name.strip(), autoescape=True))
    if direction is not None:
        statement = statement.where(FileTransferRecord.direction == direction)
    if status is not None:
        statement = statement.where(FileTransferRecord.status == status)
    if lease_id is not None:
        statement = statement.where(FileTransferRecord.lease_id == lease_id)

    with session.no_autoflush:
        total = int(session.scalar(select(func.count()).select_from(statement.subquery())) or 0)
        rows = session.execute(
            statement.order_by(FileTransferRecord.started_at.desc(), FileTransferRecord.id.desc())
            .offset(offset)
            .limit(limit)
        ).mappings()
        items = [
            FileTransferAuditItem.model_validate(
                {
                    **row,
                    "reason_code": (
                        row.reason_code if row.reason_code in SAFE_TRANSFER_REASON_CODES else None
                    ),
                }
            )
            for row in rows
        ]
    return FileTransferAuditPage(items=items, total=total, offset=offset, limit=limit)
