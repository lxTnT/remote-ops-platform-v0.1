"""Read-only hospital cache and administrator-controlled Feishu sync APIs."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import ConfigDict, Field
from sqlalchemy import case, exists, func, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.api.auth import get_current_user, require_admin
from app.api.dependencies import get_db
from app.api.errors import AppError
from app.api.remote_environments import (
    RemoteEnvironmentResponse,
    remote_environment_response,
    visible_environments,
)
from app.api.schema import ApiModel
from app.core.config import get_settings
from app.db.models import (
    Hospital,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    SyncError,
    SyncRun,
    SyncRunStatus,
    User,
    UserRole,
)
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


class DirectoryRemoteStatus(str, Enum):
    UNCONFIGURED = "UNCONFIGURED"
    CONFIGURING = "CONFIGURING"
    ENABLED = "ENABLED"
    PAUSED = "PAUSED"


class HospitalResponse(ApiModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    external_hospital_id: str
    feishu_record_id: str | None
    name: str
    region: str | None
    source_status: str
    enabled: bool
    remote_status: DirectoryRemoteStatus = DirectoryRemoteStatus.UNCONFIGURED
    source_updated_at: datetime | None
    last_synced_at: datetime | None


class HospitalDetailResponse(HospitalResponse):
    remote_environments: list[RemoteEnvironmentResponse] = Field(default_factory=list)


class HospitalListResponse(ApiModel):
    items: list[HospitalResponse]
    offset: int
    limit: int
    total: int


class SyncRunResponse(ApiModel):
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


class SyncErrorResponse(ApiModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    sync_run_id: UUID
    feishu_record_id: str | None
    external_hospital_id: str | None
    field_name: str | None
    error_code: str
    message: str
    created_at: datetime


class SyncTriggerResponse(ApiModel):
    run: SyncRunResponse


def _has_remote_environment(
    status: RemoteEnvironmentStatus | None = None,
) -> ColumnElement[bool]:
    predicates = [RemoteEnvironment.hospital_id == Hospital.id]
    if status is not None:
        predicates.append(RemoteEnvironment.status == status)
    return exists(select(RemoteEnvironment.id).where(*predicates))


def _remote_status_expression() -> ColumnElement[str]:
    enabled = _has_remote_environment(RemoteEnvironmentStatus.ENABLED)
    configuring = _has_remote_environment(RemoteEnvironmentStatus.CONFIGURING)
    any_environment = _has_remote_environment()
    return case(
        (enabled, DirectoryRemoteStatus.ENABLED.value),
        (configuring, DirectoryRemoteStatus.CONFIGURING.value),
        (any_environment, DirectoryRemoteStatus.PAUSED.value),
        else_=DirectoryRemoteStatus.UNCONFIGURED.value,
    )


def _hospital_response(
    hospital: Hospital,
    remote_status: str,
) -> HospitalResponse:
    return HospitalResponse(
        id=hospital.id,
        external_hospital_id=hospital.external_hospital_id,
        feishu_record_id=hospital.feishu_record_id,
        name=hospital.name,
        region=hospital.region,
        source_status=hospital.source_status,
        enabled=hospital.enabled,
        remote_status=DirectoryRemoteStatus(remote_status),
        source_updated_at=hospital.source_updated_at,
        last_synced_at=hospital.last_synced_at,
    )


def get_feishu_base_provider() -> FeishuBaseProvider:
    return HttpFeishuBaseProvider(get_settings())


BaseProviderDependency = Annotated[FeishuBaseProvider, Depends(get_feishu_base_provider)]


@router.get("/hospitals", response_model=HospitalListResponse, summary="List cached hospitals")
def list_hospitals(
    session: DBSession,
    user: CurrentUser,
    q: str | None = Query(default=None, max_length=128),
    enabled: bool | None = None,
    remote_status: DirectoryRemoteStatus | None = None,
    region: str | None = Query(default=None, max_length=128),
    offset: int = Query(default=0, ge=0, le=100_000),
    limit: int = Query(default=50, ge=1, le=100),
) -> HospitalListResponse:
    status_expression = _remote_status_expression()
    query = select(Hospital, status_expression.label("remote_status")).order_by(
        Hospital.name, Hospital.external_hospital_id
    )
    query = query.where(Hospital.feishu_record_id.is_not(None))
    if q:
        pattern = f"%{q.strip()}%"
        query = query.where(
            Hospital.name.like(pattern) | Hospital.external_hospital_id.like(pattern)
        )
    if enabled is not None:
        query = query.where(Hospital.enabled.is_(enabled))
    if user.role != UserRole.ADMIN:
        query = query.where(
            Hospital.enabled.is_(True), _has_remote_environment(RemoteEnvironmentStatus.ENABLED)
        )
    if remote_status is not None:
        query = query.where(status_expression == remote_status.value)
    if region:
        query = query.where(Hospital.region == region.strip())
    total = int(
        session.scalar(select(func.count()).select_from(query.order_by(None).subquery())) or 0
    )
    rows = session.execute(query.offset(offset).limit(limit)).all()
    return HospitalListResponse(
        items=[_hospital_response(hospital, status) for hospital, status in rows],
        offset=offset,
        limit=limit,
        total=total,
    )


@router.get(
    "/hospitals/{hospital_id}",
    response_model=HospitalDetailResponse,
    summary="Get cached hospital",
)
def get_hospital(
    hospital_id: UUID, session: DBSession, user: CurrentUser
) -> HospitalDetailResponse:
    query = select(Hospital, _remote_status_expression().label("remote_status")).where(
        Hospital.id == hospital_id, Hospital.feishu_record_id.is_not(None)
    )
    if user.role != UserRole.ADMIN:
        query = query.where(
            Hospital.enabled.is_(True), _has_remote_environment(RemoteEnvironmentStatus.ENABLED)
        )
    row = session.execute(query).one_or_none()
    if row is None:
        raise AppError(
            "REMOTE_ENVIRONMENT_NOT_FOUND", "Remote environment not found", status_code=404
        )
    hospital, remote_status = row
    environments = visible_environments(session, hospital_id=hospital.id, user=user)
    base = _hospital_response(hospital, remote_status)
    return HospitalDetailResponse(
        **base.model_dump(),
        remote_environments=[
            remote_environment_response(environment) for environment in environments
        ],
    )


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
    return SyncTriggerResponse(run=SyncRunResponse.model_validate(run))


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


@router.get("/sync/runs/{run_id}", response_model=SyncRunResponse, summary="Get one sync run")
def get_sync_run(run_id: UUID, session: DBSession, _admin: AdminUser) -> SyncRun:
    run = session.get(SyncRun, run_id)
    if run is None:
        raise AppError("SYNC_RUN_NOT_FOUND", "Sync run not found", 404)
    return run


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
