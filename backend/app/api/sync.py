"""Read-only hospital cache and administrator-controlled Feishu sync APIs."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.auth import get_current_user, require_admin
from app.api.dependencies import get_db
from app.api.errors import AppError
from app.core.config import get_settings
from app.db.models import Hospital, SyncError, SyncRun, SyncRunStatus, User
from app.sync.provider import (
    FeishuBaseProvider,
    FeishuBaseProviderError,
    HttpFeishuBaseProvider,
)
from app.sync.service import (
    FeishuHospitalSyncService,
    SyncAlreadyRunning,
    SyncSourceUnavailable,
)

router = APIRouter(prefix="/api/v1", tags=["sync"])
DBSession = Annotated[Session, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]
AdminUser = Annotated[User, Depends(require_admin)]


class HospitalResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    external_hospital_id: str
    feishu_record_id: str | None
    name: str
    region: str | None
    source_status: str
    enabled: bool
    source_updated_at: datetime | None
    last_synced_at: datetime | None


class SyncRunResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    provider: str
    trigger: str
    status: SyncRunStatus
    started_at: datetime
    finished_at: datetime | None
    records_read: int
    records_created: int
    records_updated: int
    records_deactivated: int
    records_failed: int
    error_code: str | None


class SyncErrorResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    sync_run_id: UUID
    feishu_record_id: str | None
    external_hospital_id: str | None
    field_name: str | None
    error_code: str
    message: str
    created_at: datetime


class SyncTriggerResponse(BaseModel):
    run: SyncRunResponse


def get_feishu_base_provider() -> FeishuBaseProvider:
    return HttpFeishuBaseProvider(get_settings())


BaseProviderDependency = Annotated[FeishuBaseProvider, Depends(get_feishu_base_provider)]


@router.get("/hospitals", response_model=list[HospitalResponse], summary="List cached hospitals")
def list_hospitals(
    session: DBSession,
    _user: CurrentUser,
    q: str | None = Query(default=None, max_length=128),
    enabled: bool | None = None,
    offset: int = Query(default=0, ge=0, le=100_000),
    limit: int = Query(default=50, ge=1, le=100),
) -> list[Hospital]:
    query = select(Hospital).order_by(Hospital.name, Hospital.external_hospital_id)
    if q:
        pattern = f"%{q.strip()}%"
        query = query.where(
            Hospital.name.like(pattern) | Hospital.external_hospital_id.like(pattern)
        )
    if enabled is not None:
        query = query.where(Hospital.enabled.is_(enabled))
    return list(session.scalars(query.offset(offset).limit(limit)).all())


@router.get(
    "/hospitals/{hospital_id}", response_model=HospitalResponse, summary="Get cached hospital"
)
def get_hospital(hospital_id: UUID, session: DBSession, _user: CurrentUser) -> Hospital:
    hospital = session.get(Hospital, hospital_id)
    if hospital is None:
        raise AppError("HOSPITAL_NOT_FOUND", "Hospital not found", status_code=404)
    return hospital


@router.post("/sync/feishu", response_model=SyncTriggerResponse, summary="Trigger Feishu sync")
def trigger_feishu_sync(
    session: DBSession,
    admin: AdminUser,
    provider: BaseProviderDependency,
) -> SyncTriggerResponse:
    try:
        service = FeishuHospitalSyncService(session, provider)
        result = service.sync(trigger="manual", actor_user_id=admin.id)
    except SyncAlreadyRunning as exc:
        raise AppError("SYNC_ALREADY_RUNNING", "A Feishu sync is already running", 409) from exc
    except SyncSourceUnavailable as exc:
        raise AppError("SYNC_SOURCE_UNAVAILABLE", "Feishu source unavailable", 503) from exc
    except FeishuBaseProviderError as exc:
        raise AppError("SYNC_SOURCE_UNAVAILABLE", "Feishu source unavailable", 503) from exc
    run = session.get(SyncRun, UUID(result.run_id))
    if run is None:
        raise AppError("SYNC_RUN_NOT_FOUND", "Sync run not found", 500)
    return SyncTriggerResponse(run=run)


@router.get("/sync/runs", response_model=list[SyncRunResponse], summary="List sync runs")
def list_sync_runs(
    session: DBSession,
    _admin: AdminUser,
    offset: int = Query(default=0, ge=0, le=100_000),
    limit: int = Query(default=20, ge=1, le=100),
) -> list[SyncRun]:
    return list(
        session.scalars(
            select(SyncRun).order_by(SyncRun.started_at.desc()).offset(offset).limit(limit)
        ).all()
    )


@router.get("/sync/errors", response_model=list[SyncErrorResponse], summary="List sync errors")
def list_sync_errors(
    session: DBSession,
    _admin: AdminUser,
    run_id: UUID | None = None,
    offset: int = Query(default=0, ge=0, le=100_000),
    limit: int = Query(default=100, ge=1, le=100),
) -> list[SyncError]:
    query = select(SyncError).order_by(SyncError.created_at.desc())
    if run_id is not None:
        query = query.where(SyncError.sync_run_id == run_id)
    return list(session.scalars(query.offset(offset).limit(limit)).all())
