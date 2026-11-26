"""Administrator scheduling controls. Only the worker connects to Feishu."""

from datetime import datetime, timedelta
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from pydantic import ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.admin_access import AccessWriter, AdminUser, DBSession, _no_store
from app.api.errors import AppError
from app.api.schema import ApiModel
from app.core.config import get_settings
from app.db.models import AuditLog, FeishuSyncSchedule, SyncRun, SyncRunStatus, utcnow
from app.sync.schedule import effective_interval, locked_schedule

router = APIRouter(
    prefix="/api/v1/admin/settings/feishu-sync",
    tags=["settings"],
    dependencies=[Depends(_no_store)],
)
REQUEST_ACTION = "FEISHU_SYNC_REQUESTED"


class RunSummary(ApiModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    trigger: str
    status: SyncRunStatus
    started_at: datetime
    finished_at: datetime | None
    error_code: str | None


class FeishuScheduleView(ApiModel):
    interval_seconds: int
    revision: int
    next_run_at: datetime | None
    pending_request_id: UUID | None
    pending_requested_at: datetime | None
    latest_run: RunSummary | None


class IntervalChange(ApiModel):
    model_config = ConfigDict(extra="forbid")
    interval_seconds: int = Field(ge=60, le=86400)
    expected_revision: int = Field(ge=0)


class SyncRequest(ApiModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID


def _view(session: Session) -> FeishuScheduleView:
    schedule = session.get(FeishuSyncSchedule, 1)
    latest = session.scalar(
        select(SyncRun)
        .where(SyncRun.provider == "feishu_base")
        .order_by(
            (SyncRun.status == SyncRunStatus.RUNNING).desc(),
            SyncRun.started_at.desc(),
            SyncRun.id.desc(),
        )
        .limit(1)
    )
    return FeishuScheduleView(
        interval_seconds=effective_interval(schedule, get_settings().feishu_sync_interval_seconds),
        revision=schedule.revision if schedule else 0,
        next_run_at=schedule.next_run_at if schedule else None,
        pending_request_id=schedule.pending_request_id if schedule else None,
        pending_requested_at=schedule.pending_requested_at if schedule else None,
        latest_run=RunSummary.model_validate(latest) if latest else None,
    )


@router.get("", response_model=FeishuScheduleView)
def get_schedule(session: DBSession, _admin: AdminUser) -> FeishuScheduleView:
    return _view(session)


@router.patch("", response_model=FeishuScheduleView)
def update_schedule(
    payload: IntervalChange, session: DBSession, admin: AccessWriter
) -> FeishuScheduleView:
    schedule = locked_schedule(session)
    if payload.expected_revision != schedule.revision:
        raise AppError(
            "SETTINGS_REVISION_CONFLICT", "Settings were changed. Refresh and retry.", 409
        )
    previous = effective_interval(schedule, get_settings().feishu_sync_interval_seconds)
    if payload.interval_seconds != previous or schedule.interval_seconds is None:
        schedule.interval_seconds = payload.interval_seconds
        schedule.revision += 1
        schedule.next_run_at = utcnow() + timedelta(seconds=payload.interval_seconds)
        session.add(
            AuditLog(
                actor_user_id=admin.id,
                action="FEISHU_SYNC_INTERVAL_UPDATED",
                object_type="FEISHU_SYNC_SCHEDULE",
                result="SUCCESS",
                change_summary={
                    "previous_seconds": previous,
                    "interval_seconds": schedule.interval_seconds,
                    "revision": schedule.revision,
                },
            )
        )
    session.commit()
    return _view(session)


@router.post("/requests", status_code=202, response_model=FeishuScheduleView)
def request_sync(
    payload: SyncRequest, session: DBSession, admin: AccessWriter
) -> FeishuScheduleView:
    schedule = locked_schedule(session)
    existing = session.scalar(
        select(AuditLog.id)
        .where(
            AuditLog.action == REQUEST_ACTION,
            AuditLog.object_type == "FEISHU_SYNC_REQUEST",
            AuditLog.object_id == payload.request_id,
            AuditLog.actor_user_id == admin.id,
        )
        .with_for_update()
        .limit(1)
    )
    if existing is None:
        running = session.scalar(
            select(SyncRun.id)
            .where(SyncRun.provider == "feishu_base", SyncRun.status == SyncRunStatus.RUNNING)
            .with_for_update()
            .limit(1)
        )
        run_id = schedule.pending_request_id or running
        merged = run_id is not None
        if run_id is None:
            run_id = uuid4()
            schedule.pending_request_id = run_id
            schedule.pending_requested_at = utcnow()
            schedule.pending_actor_id = admin.id
        session.add(
            AuditLog(
                actor_user_id=admin.id,
                action=REQUEST_ACTION,
                object_type="FEISHU_SYNC_REQUEST",
                object_id=payload.request_id,
                result="SUCCESS",
                change_summary={"run_id": str(run_id), "coalesced": merged},
            )
        )
    session.commit()
    return _view(session)
