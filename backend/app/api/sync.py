"""Read-only hospital cache and administrator-controlled Feishu sync APIs."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from pydantic import ConfigDict, Field
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.api.auth import get_current_user, require_admin
from app.api.dependencies import get_db
from app.api.errors import AppError
from app.api.private_search import SearchPage, body_only
from app.api.remote_environments import (
    EnvironmentAccessResponse,
    build_occupancy_summaries,
    remote_environment_response,
    visible_environments,
)
from app.api.schema import ApiFreshness, ApiModel, api_freshness
from app.auth.hospital_access import (
    hospital_grant_predicate,
    hospital_has_remote_environment,
    hospital_scope_filter,
    operator_hospital_visibility,
)
from app.db.models import (
    Hospital,
    RemoteEnvironmentStatus,
    SyncError,
    SyncRun,
    SyncRunStatus,
    User,
    UserRole,
)
from app.workspaces.resource_evaluator import evaluate_remote_environments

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
    source_status: str
    enabled: bool
    remote_status: DirectoryRemoteStatus = DirectoryRemoteStatus.UNCONFIGURED
    source_updated_at: datetime | None
    last_synced_at: datetime | None


class HospitalDetailResponse(HospitalResponse):
    remote_environments: list[EnvironmentAccessResponse] = Field(default_factory=list)
    freshness: ApiFreshness


class HospitalListResponse(ApiModel):
    items: list[HospitalResponse]
    offset: int
    limit: int
    total: int
    freshness: ApiFreshness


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
    freshness: ApiFreshness | None = None


class SyncRunListResponse(ApiModel):
    items: list[SyncRunResponse]
    freshness: ApiFreshness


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


def _sync_run_response(run: SyncRun, *, now: datetime | None = None) -> SyncRunResponse:
    refreshed_at = now or datetime.now(timezone.utc)
    freshness = api_freshness(run.finished_at or run.started_at, now=refreshed_at)
    return SyncRunResponse.model_validate(run).model_copy(update={"freshness": freshness})


def hospital_detail_visibility(role: UserRole) -> tuple[ColumnElement[bool], ...]:
    if role == UserRole.ADMIN:
        return (Hospital.feishu_record_id.is_not(None),)
    return operator_hospital_visibility()


def _remote_status_expression() -> ColumnElement[str]:
    enabled = hospital_has_remote_environment(RemoteEnvironmentStatus.ENABLED)
    configuring = hospital_has_remote_environment(RemoteEnvironmentStatus.CONFIGURING)
    any_environment = hospital_has_remote_environment()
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
        source_status=hospital.source_status,
        enabled=hospital.enabled,
        remote_status=DirectoryRemoteStatus(remote_status),
        source_updated_at=hospital.source_updated_at,
        last_synced_at=hospital.last_synced_at,
    )


class HospitalSearch(SearchPage):
    q: str | None = Field(None, max_length=128)
    enabled: bool | None = None
    remote_status: DirectoryRemoteStatus | None = None
    hospital_id: list[UUID] | None = Field(None, min_length=1, max_length=50)


@router.post("/hospitals/search", dependencies=[Depends(body_only)])
def search_hospitals(
    session: DBSession, user: CurrentUser, response: Response, filters: HospitalSearch
) -> HospitalListResponse:
    return list_hospitals(session, user, response, **filters.model_dump())


@router.get("/hospitals", response_model=HospitalListResponse, summary="List cached hospitals")
def list_hospitals(
    session: DBSession,
    user: CurrentUser,
    response: Response,
    q: str | None = Query(default=None, max_length=128),
    enabled: bool | None = None,
    remote_status: DirectoryRemoteStatus | None = None,
    hospital_id: Annotated[list[UUID] | None, Query(max_length=50)] = None,
    offset: int = Query(default=0, ge=0, le=100_000),
    limit: int = Query(default=50, ge=1, le=100),
) -> HospitalListResponse:
    response.headers["Cache-Control"] = "no-store"
    status_expression = _remote_status_expression()
    query = (
        select(Hospital, status_expression.label("remote_status"))
        .where(*hospital_detail_visibility(user.role), hospital_scope_filter(user.id, Hospital.id))
        .order_by(Hospital.name, Hospital.external_hospital_id)
    )
    if hospital_id is not None:
        query = query.where(Hospital.id.in_(hospital_id))
    if q:
        pattern = f"%{q.strip()}%"
        query = query.where(Hospital.name.like(pattern))
    if enabled is not None:
        query = query.where(Hospital.enabled.is_(enabled))
    if remote_status is not None:
        query = query.where(status_expression == remote_status.value)
    total = int(
        session.scalar(select(func.count()).select_from(query.order_by(None).subquery())) or 0
    )
    rows = session.execute(query.offset(offset).limit(limit)).all()
    return HospitalListResponse(
        items=[_hospital_response(hospital, status) for hospital, status in rows],
        offset=offset,
        limit=limit,
        total=total,
        freshness=api_freshness(*(hospital.updated_at for hospital, _status in rows)),
    )


@router.get(
    "/hospitals/{hospital_id}",
    response_model=HospitalDetailResponse,
    summary="Get cached hospital",
)
def get_hospital(
    hospital_id: UUID, session: DBSession, user: CurrentUser, response: Response
) -> HospitalDetailResponse:
    now = datetime.now(timezone.utc)
    query = select(Hospital, _remote_status_expression().label("remote_status")).where(
        Hospital.id == hospital_id,
        *hospital_detail_visibility(user.role),
        hospital_scope_filter(user.id, Hospital.id, at=now),
    )
    row = session.execute(query).one_or_none()
    if row is None:
        raise AppError(
            "REMOTE_ENVIRONMENT_NOT_FOUND", "Remote environment not found", status_code=404
        )
    response.headers["Cache-Control"] = "no-store"
    hospital, remote_status = row
    environments = visible_environments(session, hospital_id=hospital.id, user=user, at=now)
    evaluations = evaluate_remote_environments(
        session, [environment.id for environment in environments]
    )
    occupancies = build_occupancy_summaries(
        session,
        environments,
        evaluations,
        viewer_user_id=user.id,
        include_pool_details=user.role == UserRole.OPERATOR,
        observed_at=now,
    )
    include_access = user.role == UserRole.ADMIN or bool(
        session.scalar(select(hospital_grant_predicate(user.id, hospital.id, now)))
    )
    base = _hospital_response(hospital, remote_status)
    return HospitalDetailResponse(
        **base.model_dump(),
        remote_environments=[
            remote_environment_response(
                environment,
                session,
                include_evaluation=user.role == UserRole.ADMIN,
                include_access=include_access,
                evaluation=evaluations[environment.id],
                occupancy=occupancies.get(environment.id),
            )
            for environment in environments
        ],
        freshness=api_freshness(
            hospital.updated_at,
            *(environment.updated_at for environment in environments),
        ),
    )


@router.post("/sync/feishu", response_model=SyncTriggerResponse, summary="Trigger Feishu sync")
def trigger_feishu_sync(
    session: DBSession,
    admin: AdminUser,
) -> SyncTriggerResponse:
    del session, admin
    raise AppError(
        "SYNC_WORKER_ONLY",
        "Feishu synchronization is managed by the controlled sync-worker",
        409,
    )


@router.get(
    "/sync/runs",
    response_model=list[SyncRunResponse] | SyncRunListResponse,
    summary="List sync runs",
)
def list_sync_runs(
    session: DBSession,
    _admin: AdminUser,
    offset: int = Query(default=0, ge=0, le=100_000),
    limit: int = Query(default=20, ge=1, le=100),
    include_freshness: bool = Query(default=False, include_in_schema=False),
) -> list[SyncRunResponse] | SyncRunListResponse:
    runs = list(
        session.scalars(
            select(SyncRun).order_by(SyncRun.started_at.desc()).offset(offset).limit(limit)
        ).all()
    )
    refreshed_at = datetime.now(timezone.utc)
    items = [_sync_run_response(run, now=refreshed_at) for run in runs]
    if include_freshness:
        return SyncRunListResponse(
            items=items,
            freshness=api_freshness(
                *(run.finished_at or run.started_at for run in runs),
                now=refreshed_at,
            ),
        )
    return items


@router.get("/sync/runs/{run_id}", response_model=SyncRunResponse, summary="Get one sync run")
def get_sync_run(run_id: UUID, session: DBSession, _admin: AdminUser) -> SyncRunResponse:
    run = session.get(SyncRun, run_id)
    if run is None:
        raise AppError("SYNC_RUN_NOT_FOUND", "Sync run not found", 404)
    return _sync_run_response(run)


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
