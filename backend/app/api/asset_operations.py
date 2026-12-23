"""Administrator-only, paginated Windows asset operation history."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import exists, func, literal, or_, select
from sqlalchemy.orm import Session

from app.api.auth import require_admin
from app.api.dependencies import get_db
from app.api.schema import ApiModel
from app.db.models import AuditLog, ResourceOnboardingOperation, User
from app.onboarding_contract import REASON_CODES, OnboardingMode, OnboardingStatus
from app.workspaces.asset_overview import operation_issue_filter
from app.workspaces.bindings import ACTION as REBIND

router = APIRouter()


class AssetRecord(ApiModel):
    id: UUID
    instance_id: UUID | None
    kind: Literal["CREATE", "CREDENTIAL_UPDATE", "IMPORT", "REBIND"]
    occurred_at: datetime
    actor_name: str | None
    vm_id: int | None
    previous_vm_id: int | None = None
    status: OnboardingStatus
    reason_code: str | None


class AssetRecordPage(ApiModel):
    items: list[AssetRecord]
    total: int
    offset: int
    limit: int


def _vm_number(value: object) -> int | None:
    return value if type(value) is int and 0 <= value < 2**31 else None


def _audit_record(row: AuditLog, actor: str | None) -> AssetRecord:
    summary = row.change_summary if isinstance(row.change_summary, dict) else {}
    rebind = row.action == REBIND
    before = summary.get("before")
    after = summary.get("after") if rebind else summary
    captured = summary.get("actor")
    if rebind and isinstance(captured, dict) and isinstance(captured.get("name"), str):
        actor = captured["name"]
    return AssetRecord(
        id=row.id,
        instance_id=row.object_id,
        kind="REBIND" if rebind else "IMPORT",
        occurred_at=row.occurred_at,
        actor_name=actor,
        vm_id=_vm_number(after.get("proxmox_vm_id")) if isinstance(after, dict) else None,
        previous_vm_id=(
            _vm_number(before.get("proxmox_vm_id")) if rebind and isinstance(before, dict) else None
        ),
        status=OnboardingStatus.COMPLETED,
        reason_code=None,
    )


@router.get("/admin/windows-assets/operations", response_model=AssetRecordPage)
def asset_operations(
    session: Annotated[Session, Depends(get_db)],
    _admin: Annotated[User, Depends(require_admin)],
    response: Response,
    status: OnboardingStatus | Literal["ISSUES"] | None = None,
    instance_id: UUID | None = None,
    offset: int = Query(0, ge=0, le=100_000),
    limit: int = Query(20, ge=1, le=100),
) -> AssetRecordPage:
    response.headers["Cache-Control"] = "no-store"
    task = ResourceOnboardingOperation
    jobs = select(
        task.id.label("id"), task.created_at.label("at"), literal("job").label("source")
    )
    if status == "ISSUES":
        jobs = jobs.where(operation_issue_filter())
    elif status:
        jobs = jobs.where(task.status == status)
    if instance_id:
        jobs = jobs.where(
            or_(task.instance_id == instance_id, task.result_instance_id == instance_id)
        )
    if status in {None, OnboardingStatus.COMPLETED}:
        created_by_wizard = exists().where(
            task.mode == OnboardingMode.CREATE, task.result_instance_id == AuditLog.object_id
        )
        records = select(
            AuditLog.id.label("id"),
            AuditLog.occurred_at.label("at"),
            literal("audit").label("source"),
        ).where(
            AuditLog.object_type == "WORKSPACE_INSTANCE",
            AuditLog.result == "SUCCESS",
            AuditLog.object_id.is_not(None),
            or_(
                AuditLog.action == REBIND,
                (AuditLog.action == "WORKSPACE_INSTANCE_CREATED") & ~created_by_wizard,
            ),
        )
        if instance_id:
            records = records.where(AuditLog.object_id == instance_id)
        events = jobs.union_all(records).subquery()
    else:
        events = jobs.subquery()
    total = session.scalar(select(func.count()).select_from(events)) or 0
    page = session.execute(
        select(events)
        .order_by(events.c.at.desc(), events.c.id.desc(), events.c.source)
        .offset(offset)
        .limit(limit)
    ).all()
    items: dict[tuple[str, UUID], AssetRecord] = {}
    job_ids = [event.id for event in page if event.source == "job"]
    audit_ids = [event.id for event in page if event.source == "audit"]
    if job_ids:
        for operation, actor in session.execute(
            select(task, User.name)
            .outerjoin(User, User.id == task.actor_user_id)
            .where(task.id.in_(job_ids))
        ):
            items["job", operation.id] = AssetRecord(
                id=operation.id,
                instance_id=operation.instance_id or operation.result_instance_id,
                kind=operation.mode.value,
                occurred_at=operation.created_at,
                actor_name=actor,
                vm_id=operation.proxmox_vm_id,
                status=operation.status,
                reason_code=(
                    operation.reason_code if operation.reason_code in REASON_CODES else "UNKNOWN"
                ),
            )
    if audit_ids:
        for record, actor in session.execute(
            select(AuditLog, User.name)
            .outerjoin(User, User.id == AuditLog.actor_user_id)
            .where(AuditLog.id.in_(audit_ids))
        ):
            items["audit", record.id] = _audit_record(record, actor)
    return AssetRecordPage(
        items=[items[event.source, event.id] for event in page],
        offset=offset,
        limit=limit,
        total=total,
    )
