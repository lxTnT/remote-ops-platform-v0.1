"""Redacted file-transfer audit queries and bounded CSV exports."""

import csv
import io
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from sqlalchemy.sql import Select

from app.api.admin_workspaces import _utc_query_time
from app.api.auth import require_admin
from app.api.dependencies import get_db
from app.api.errors import AppError
from app.api.private_search import PrivateFilters, body_only
from app.api.schema import ApiModel
from app.db.models import (
    AuditLog,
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

_MAX_CSV_PERIOD = timedelta(days=31)
_MAX_CSV_ROWS = 5000
_CSV_COLUMNS = ("开始时间（UTC）", "方向", "结果", "字节数", "租约编号")
_CSV_DIRECTIONS = {TransferDirection.UPLOAD: "上传", TransferDirection.DOWNLOAD: "下载"}
_CSV_RESULTS = {
    TransferStatus.STARTED: "进行中",
    TransferStatus.COMPLETED: "已完成",
    TransferStatus.FAILED: "失败",
    TransferStatus.CANCELLED: "已取消",
}

# Terminal reasons can originate outside the API, so only publish fixed protocol codes.
SAFE_TRANSFER_REASON_CODES = frozenset(
    {
        "GLOBAL_TRANSFER_DISABLED",
        "COLLABORATION_TRANSPORT_CLOSED",
        "FILE_TRANSFER_DIRECTION_DISABLED",
        "FILE_TRANSFER_GLOBAL_DISABLED",
        "FILE_TRANSFER_LEASE_DISABLED",
        "FILE_TRANSFER_STATUS_STALE",
        "FILE_TRANSFER_STATUS_UNAVAILABLE",
        "FILE_TRANSFER_VERSION_FENCE",
        "HOSPITAL_ACCESS_REVOKED",
        "INVALID_BLOB_BASE64",
        "TRANSFER_BLOCKED",
        "TRANSFER_CANCELLED",
        "TRANSFER_COMPLETED",
        "TRANSFER_END_WRITE_FAILED",
        "TRANSFER_NO_BLOB",
        "TRANSFER_ZERO_BYTES",
        "TRANSFER_STATUS_UNAVAILABLE",
        "TRANSFER_STATUS_STALE",
        "TRANSFER_START_AUDIT_FAILED",
        "TRANSFER_COMPLETE_AUDIT_FAILED",
        "TRANSFER_EXPIRED",
        "TRANSFER_FAILED",
        "TRANSFER_FORCE_CANCELLED",
        "TRANSFER_RELEASE_TIMEOUT",
        "TRANSFER_STARTED",
        "TUNNEL_CLOSED",
        "TUNNEL_DISCONNECTED",
    }
)


def safe_transfer_reason(code: str | None) -> str | None:
    if code in SAFE_TRANSFER_REASON_CODES:
        return code
    if code and re.fullmatch(r"GUAC_(ACK|ERROR)_[0-9]{1,5}", code):
        return "GUAC_ACK_FAILED" if code.startswith("GUAC_ACK_") else "GUAC_PROTOCOL_ERROR"
    return None


def observed_bytes(count: int, status: TransferStatus, reason: str | None) -> int | None:
    if count > 0 or (
        count == 0 and status == TransferStatus.COMPLETED and reason == "TRANSFER_ZERO_BYTES"
    ):
        return count
    return None


class FileTransferAuditItem(ApiModel):
    id: UUID
    lease_id: UUID
    hospital_name: str
    environment_name: str
    operator_name: str | None
    direction: TransferDirection
    status: TransferStatus
    byte_count: int | None
    started_at: datetime
    finished_at: datetime | None
    reason_code: str | None


class FileTransferAuditPage(ApiModel):
    items: list[FileTransferAuditItem]
    total: int
    offset: int
    limit: int


class TransferSearch(PrivateFilters):
    started_from: datetime | None = None
    started_to: datetime | None = None
    hospital_name: str | None = Field(None, max_length=120)
    operator_name: str | None = Field(None, max_length=120)
    direction: TransferDirection | None = None
    status: TransferStatus | None = None
    lease_id: UUID | None = None


class TransferPageSearch(TransferSearch):
    offset: int = Field(0, ge=0, le=100_000)
    limit: int = Field(20, ge=1, le=100)


@router.post("/file-transfer-audit/search", dependencies=[Depends(body_only)])
def search_transfers(
    session: DBSession, admin: AdminUser, response: Response, filters: TransferPageSearch
) -> FileTransferAuditPage:
    criteria = _TransferFilters(**filters.model_dump(exclude={"offset", "limit"}))
    return list_file_transfer_audit(session, admin, response, criteria, filters.offset, filters.limit)


@router.post("/file-transfer-audit/export/search", dependencies=[Depends(body_only)])
def export_transfers(session: DBSession, admin: AdminUser, filters: TransferSearch) -> Response:
    return export_file_transfer_audit(session, admin, _TransferFilters(**filters.model_dump()))


@dataclass(frozen=True)
class _TransferFilters:
    started_from: datetime | None = None
    started_to: datetime | None = None
    hospital_name: Annotated[str | None, Query(max_length=120)] = None
    operator_name: Annotated[str | None, Query(max_length=120)] = None
    direction: TransferDirection | None = None
    status: TransferStatus | None = None
    lease_id: UUID | None = None


TransferFilters = Annotated[_TransferFilters, Depends()]


def _utc_bounds(filters: _TransferFilters) -> tuple[datetime | None, datetime | None]:
    return (
        _utc_query_time(filters.started_from) if filters.started_from is not None else None,
        _utc_query_time(filters.started_to) if filters.started_to is not None else None,
    )


def _transfer_query(
    filters: _TransferFilters, started_from: datetime | None, started_to: datetime | None
) -> Select[tuple[object, ...]]:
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
    if started_from is not None:
        statement = statement.where(FileTransferRecord.started_at >= started_from)
    if started_to is not None:
        statement = statement.where(FileTransferRecord.started_at < started_to)

    if filters.hospital_name and filters.hospital_name.strip():
        statement = statement.where(
            Hospital.name.icontains(filters.hospital_name.strip(), autoescape=True)
        )
    if filters.operator_name and filters.operator_name.strip():
        statement = statement.where(
            User.name.icontains(filters.operator_name.strip(), autoescape=True)
        )
    if filters.direction is not None:
        statement = statement.where(FileTransferRecord.direction == filters.direction)
    if filters.status is not None:
        statement = statement.where(FileTransferRecord.status == filters.status)
    if filters.lease_id is not None:
        statement = statement.where(FileTransferRecord.lease_id == filters.lease_id)
    return statement.order_by(FileTransferRecord.started_at.desc(), FileTransferRecord.id.desc())


@router.get("/file-transfer-audit", response_model=FileTransferAuditPage)
def list_file_transfer_audit(
    session: DBSession,
    _admin: AdminUser,
    response: Response,
    filters: TransferFilters,
    offset: int = Query(default=0, ge=0, le=100_000),
    limit: int = Query(default=20, ge=1, le=100),
) -> FileTransferAuditPage:
    response.headers["Cache-Control"] = "no-store"
    try:
        started_from, started_to = _utc_bounds(filters)
    except OverflowError as exc:
        raise AppError("VALIDATION_ERROR", "Transfer audit time is outside UTC range", 422) from exc
    statement = _transfer_query(filters, started_from, started_to)
    with session.no_autoflush:
        total = int(
            session.scalar(select(func.count()).select_from(statement.order_by(None).subquery()))
            or 0
        )
        rows = session.execute(statement.offset(offset).limit(limit)).mappings()
        items = [
            FileTransferAuditItem.model_validate(
                {
                    **row,
                    "reason_code": safe_transfer_reason(row.reason_code),
                    "byte_count": observed_bytes(row.byte_count, row.status, row.reason_code),
                }
            )
            for row in rows
        ]
    return FileTransferAuditPage(items=items, total=total, offset=offset, limit=limit)


def _record_export(
    session: Session,
    admin: User,
    filters: _TransferFilters,
    started_from: datetime | None,
    started_to: datetime | None,
    *,
    row_count: int,
    reason_code: str | None = None,
) -> None:
    session.add(
        AuditLog(
            actor_user_id=admin.id,
            action="FILE_TRANSFER_AUDIT_EXPORTED",
            object_type="FILE_TRANSFER_AUDIT",
            result="FAILURE" if reason_code else "SUCCESS",
            change_summary={
                "started_from": started_from.isoformat() + "Z" if started_from else None,
                "started_to": started_to.isoformat() + "Z" if started_to else None,
                "row_count": row_count,
                "hospital_filter": bool(filters.hospital_name and filters.hospital_name.strip()),
                "operator_filter": bool(filters.operator_name and filters.operator_name.strip()),
                "lease_filter": filters.lease_id is not None,
                "direction": filters.direction.value if filters.direction else None,
                "status": filters.status.value if filters.status else None,
                "reason_code": reason_code,
            },
        )
    )
    session.commit()


@router.post("/file-transfer-audit/export", response_class=Response)
def export_file_transfer_audit(
    session: DBSession, admin: AdminUser, filters: TransferFilters
) -> Response:
    try:
        started_from, started_to = _utc_bounds(filters)
    except OverflowError:
        started_from = started_to = None
    if (
        started_from is None
        or started_to is None
        or started_from.year < 1000
        or started_from >= started_to
        or started_to - started_from > _MAX_CSV_PERIOD
    ):
        _record_export(
            session,
            admin,
            filters,
            started_from,
            started_to,
            row_count=0,
            reason_code="AUDIT_EXPORT_TIME_RANGE",
        )
        raise AppError(
            "AUDIT_EXPORT_TIME_RANGE", "Select an export time range of at most 31 days", 422
        )

    statement = _transfer_query(filters, started_from, started_to).with_only_columns(
        FileTransferRecord.started_at,
        FileTransferRecord.direction,
        FileTransferRecord.status,
        FileTransferRecord.byte_count,
        FileTransferRecord.lease_id,
        FileTransferRecord.reason_code,
    )
    with session.no_autoflush:
        rows = session.execute(statement.limit(_MAX_CSV_ROWS + 1)).all()
    if len(rows) > _MAX_CSV_ROWS:
        _record_export(
            session,
            admin,
            filters,
            started_from,
            started_to,
            row_count=0,
            reason_code="AUDIT_EXPORT_TOO_MANY_ROWS",
        )
        raise AppError(
            "AUDIT_EXPORT_TOO_MANY_ROWS", "Narrow the filters to export at most 5000 rows", 422
        )

    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(_CSV_COLUMNS)
    for started_at, direction, status, byte_count, lease_id, reason in rows:
        count = observed_bytes(byte_count, status, reason)
        writer.writerow(
            (
                _utc_query_time(started_at).isoformat() + "Z",
                _CSV_DIRECTIONS[direction],
                _CSV_RESULTS[status],
                count if count is not None else "未确认",
                str(lease_id),
            )
        )
    content = output.getvalue().encode("utf-8-sig")
    _record_export(session, admin, filters, started_from, started_to, row_count=len(rows))
    return Response(
        content,
        media_type="text/csv",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": 'attachment; filename="file-transfer-audit.csv"',
        },
    )
