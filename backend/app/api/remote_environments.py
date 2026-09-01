"""Remote-environment read and administrator configuration APIs.

The endpoint deliberately treats VPN and bastion values as write-only fields:
they may be accepted by an administrator request, but response models expose
only whether a value is configured.  Hospital master data remains owned by
the Feishu sync module.
"""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.auth import get_current_user, require_admin
from app.api.dependencies import get_db
from app.api.errors import AppError
from app.api.schema import ApiFreshness, ApiModel, api_freshness
from app.db.models import (
    AuditLog,
    EnvironmentType,
    Hospital,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    User,
    WorkspacePolicy,
    WorkspacePool,
)
from app.workspaces.resource_evaluator import (
    RemoteEnvironmentEvaluation,
    ResourceComputedState,
    evaluate_remote_environment,
    evaluate_remote_environments,
)

router = APIRouter(prefix="/api/v1", tags=["remote-environments"])
DBSession = Annotated[Session, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]
AdminUser = Annotated[User, Depends(require_admin)]


class ResourceCheckResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    passed: bool
    reason_code: str | None


class ResourceMemberEvaluationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instance_id: UUID
    safe: bool
    reason_codes: list[str]


class RemoteEnvironmentEvaluationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    computed_state: ResourceComputedState
    requestable: bool
    reason_codes: list[str]
    checks: list[ResourceCheckResponse]
    members: list[ResourceMemberEvaluationResponse]
    member_count: int
    safe_member_count: int


class RemoteEnvironmentResponse(BaseModel):
    """Safe response shape with no VPN, bastion, or credential value."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    hospital_id: UUID
    name: str
    environment_type: EnvironmentType
    vpn_vendor: str | None
    vpn_auth_type: str | None
    workspace_policy: WorkspacePolicy
    workspace_pool_id: UUID | None
    status: RemoteEnvironmentStatus
    instructions: str | None
    file_upload_enabled: bool
    file_download_enabled: bool
    vpn_entry_configured: bool
    bastion_configured: bool
    computed_state: str
    requestable: bool
    availability_error_code: str | None
    availability_message: str | None
    freshness: ApiFreshness
    evaluation: RemoteEnvironmentEvaluationResponse | None = None


class RemoteEnvironmentListResponse(ApiModel):
    """Collection envelope used by refresh-aware clients.

    The legacy array response remains available when ``include_freshness`` is
    omitted so older clients do not break while new clients get a timestamp
    even for an empty collection.
    """

    items: list[RemoteEnvironmentResponse]
    freshness: ApiFreshness


class RemoteEnvironmentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hospital_id: UUID
    name: str = Field(min_length=1, max_length=255)
    environment_type: EnvironmentType
    vpn_vendor: str | None = Field(default=None, max_length=128)
    vpn_auth_type: str | None = Field(default=None, max_length=128)
    vpn_entry: str | None = Field(default=None, max_length=512)
    bastion_url: str | None = Field(default=None, max_length=2048)
    workspace_policy: WorkspacePolicy
    workspace_pool_id: UUID | None = None
    status: RemoteEnvironmentStatus
    instructions: str | None = Field(default=None, max_length=2000)
    file_upload_enabled: bool = True
    file_download_enabled: bool = False

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("name must not be blank")
        return value


class RemoteEnvironmentPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=255)
    environment_type: EnvironmentType | None = None
    vpn_vendor: str | None = Field(default=None, max_length=128)
    vpn_auth_type: str | None = Field(default=None, max_length=128)
    vpn_entry: str | None = Field(default=None, max_length=512)
    bastion_url: str | None = Field(default=None, max_length=2048)
    workspace_policy: WorkspacePolicy | None = None
    workspace_pool_id: UUID | None = None
    status: RemoteEnvironmentStatus | None = None
    instructions: str | None = Field(default=None, max_length=2000)
    file_upload_enabled: bool | None = None
    file_download_enabled: bool | None = None

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("name must not be blank")
        return value

    @model_validator(mode="after")
    def reject_null_for_non_nullable_fields(self) -> RemoteEnvironmentPatch:
        for field_name in (
            "name",
            "environment_type",
            "workspace_policy",
            "status",
            "file_upload_enabled",
            "file_download_enabled",
        ):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"{field_name} cannot be null")
        return self


def _source_ip(request: Request) -> str | None:
    return request.client.host if request.client is not None else None


def _evaluation_response(
    evaluation: RemoteEnvironmentEvaluation,
) -> RemoteEnvironmentEvaluationResponse:
    return RemoteEnvironmentEvaluationResponse(
        computed_state=evaluation.computed_state,
        requestable=evaluation.requestable,
        reason_codes=list(evaluation.reason_codes),
        checks=[
            ResourceCheckResponse(
                key=check.key,
                passed=check.passed,
                reason_code=check.reason_code,
            )
            for check in evaluation.checks
        ],
        members=[
            ResourceMemberEvaluationResponse(
                instance_id=member.instance_id,
                safe=member.safe,
                reason_codes=list(member.reason_codes),
            )
            for member in evaluation.members
        ],
        member_count=len(evaluation.members),
        safe_member_count=len(evaluation.safe_instance_ids),
    )


RESOURCE_AVAILABILITY_MESSAGES: dict[str, str] = {
    "REMOTE_ENVIRONMENT_NOT_FOUND": "当前远程环境暂不可用，请稍后重试。",
    "WORKSPACE_POOL_INVALID": "当前共享池配置暂不可用，请联系管理员。",
    "WORKSPACE_POOL_COMPATIBILITY_UNAVAILABLE": "当前共享池配置暂不可用，请联系管理员。",
    "VM_EXTERNAL_STATUS_UNSAFE": "工作空间状态待确认，请稍后重试。",
    "WORKSPACE_INCOMPATIBLE": "当前工作空间配置暂不可用，请联系管理员。",
    "VM_OFFLINE": "当前工作空间暂不可用，请稍后重试。",
    "WORKSPACE_BUSY": "当前没有可用工作空间，请稍后重试。",
    "RESOURCE_STATUS_UNAVAILABLE": "当前远程环境暂不可用，请稍后重试。",
}


def _availability_message(error_code: str | None) -> str | None:
    if error_code is None:
        return None
    return RESOURCE_AVAILABILITY_MESSAGES.get(
        error_code,
        RESOURCE_AVAILABILITY_MESSAGES["RESOURCE_STATUS_UNAVAILABLE"],
    )


def remote_environment_response(
    environment: RemoteEnvironment,
    session: Session | None = None,
    *,
    include_evaluation: bool = False,
    evaluation: RemoteEnvironmentEvaluation | None = None,
) -> RemoteEnvironmentResponse:
    if evaluation is None and session is not None:
        evaluation = evaluate_remote_environment(session, environment.id)
    requestable = evaluation.requestable if evaluation is not None else False
    computed_state = (
        evaluation.computed_state.value
        if include_evaluation and evaluation is not None
        else ("AVAILABLE" if requestable else "UNAVAILABLE")
    )
    availability_error_code = (
        None
        if requestable
        else (
            evaluation.acquisition_error_code
            if evaluation is not None
            else "RESOURCE_STATUS_UNAVAILABLE"
        )
    )
    return RemoteEnvironmentResponse(
        id=environment.id,
        hospital_id=environment.hospital_id,
        name=environment.name,
        environment_type=environment.environment_type,
        vpn_vendor=environment.vpn_vendor,
        vpn_auth_type=environment.vpn_auth_type,
        workspace_policy=environment.workspace_policy,
        workspace_pool_id=environment.workspace_pool_id,
        status=environment.status,
        instructions=environment.instructions,
        file_upload_enabled=bool(environment.file_upload_enabled),
        file_download_enabled=bool(environment.file_download_enabled),
        vpn_entry_configured=bool(environment.vpn_entry),
        bastion_configured=bool(environment.bastion_url),
        computed_state=computed_state,
        requestable=requestable,
        availability_error_code=availability_error_code,
        availability_message=_availability_message(availability_error_code),
        freshness=api_freshness(environment.updated_at),
        evaluation=_evaluation_response(evaluation) if include_evaluation and evaluation else None,
    )


def _audit(
    session: Session,
    request: Request,
    *,
    actor_user_id: UUID,
    action: str,
    object_id: UUID,
    fields: list[str],
) -> None:
    # Keep the summary field-name-only.  Never record write-only values.
    session.add(
        AuditLog(
            actor_user_id=actor_user_id,
            action=action,
            object_type="REMOTE_ENVIRONMENT",
            object_id=object_id,
            result="SUCCESS",
            source_ip=_source_ip(request),
            change_summary={"fields": sorted(fields)},
        )
    )


def _validate_workspace_assignment(
    session: Session,
    *,
    policy: WorkspacePolicy,
    pool_id: UUID | None,
) -> WorkspacePool | None:
    if policy == WorkspacePolicy.DEDICATED:
        if pool_id is not None:
            raise AppError(
                "WORKSPACE_POOL_INVALID",
                "Dedicated environments cannot reference a workspace pool",
                status_code=422,
            )
        return None

    if pool_id is None:
        raise AppError(
            "WORKSPACE_POOL_INVALID",
            "Pool environments must reference a workspace pool",
            status_code=422,
        )
    pool = session.get(WorkspacePool, pool_id)
    if pool is None or not pool.enabled:
        raise AppError("WORKSPACE_POOL_INVALID", "Workspace pool is unavailable", status_code=422)
    return pool


def _check_name_conflict(
    session: Session, *, hospital_id: UUID, name: str, exclude_id: UUID | None = None
) -> None:
    query = select(RemoteEnvironment.id).where(
        RemoteEnvironment.hospital_id == hospital_id,
        RemoteEnvironment.name == name,
    )
    if exclude_id is not None:
        query = query.where(RemoteEnvironment.id != exclude_id)
    if session.scalar(query) is not None:
        raise AppError(
            "REMOTE_ENVIRONMENT_CONFLICT",
            "Remote environment name already exists for this hospital",
            status_code=409,
        )


def visible_environments(
    session: Session,
    *,
    hospital_id: UUID,
    user: User,
    status: RemoteEnvironmentStatus | None = None,
) -> list[RemoteEnvironment]:
    """Return environments under the same visibility rule as INT-002."""

    query = (
        select(RemoteEnvironment)
        .join(Hospital, Hospital.id == RemoteEnvironment.hospital_id)
        .where(
            Hospital.feishu_record_id.is_not(None),
            RemoteEnvironment.hospital_id == hospital_id,
        )
    )
    if user.role.value != "ADMIN":
        query = query.where(
            Hospital.enabled.is_(True), RemoteEnvironment.status == RemoteEnvironmentStatus.ENABLED
        )
    if status is not None:
        query = query.where(RemoteEnvironment.status == status)
    return list(session.scalars(query.order_by(RemoteEnvironment.name, RemoteEnvironment.id)).all())


@router.get(
    "/remote-environments",
    response_model=list[RemoteEnvironmentResponse] | RemoteEnvironmentListResponse,
    summary="List remote environments",
)
def list_remote_environments(
    session: DBSession,
    user: CurrentUser,
    hospital_id: UUID | None = None,
    status: RemoteEnvironmentStatus | None = None,
    offset: int = Query(default=0, ge=0, le=100_000),
    limit: int = Query(default=50, ge=1, le=100),
    include_freshness: bool = Query(default=False, include_in_schema=False),
) -> list[RemoteEnvironmentResponse] | RemoteEnvironmentListResponse:
    query = (
        select(RemoteEnvironment)
        .join(Hospital, Hospital.id == RemoteEnvironment.hospital_id)
        .where(Hospital.feishu_record_id.is_not(None))
    )
    if hospital_id is not None:
        hospital = session.get(Hospital, hospital_id)
        if hospital is None or hospital.feishu_record_id is None:
            raise AppError(
                "REMOTE_ENVIRONMENT_NOT_FOUND",
                "Remote environment not found",
                status_code=404,
            )
        if user.role.value != "ADMIN":
            visible = session.scalar(
                select(RemoteEnvironment.id).where(
                    RemoteEnvironment.hospital_id == hospital_id,
                    RemoteEnvironment.status == RemoteEnvironmentStatus.ENABLED,
                )
            )
            if not hospital.enabled or visible is None:
                raise AppError(
                    "REMOTE_ENVIRONMENT_NOT_FOUND",
                    "Remote environment not found",
                    status_code=404,
                )
    if user.role.value != "ADMIN":
        query = query.where(
            Hospital.enabled.is_(True), RemoteEnvironment.status == RemoteEnvironmentStatus.ENABLED
        )
    if hospital_id is not None:
        query = query.where(RemoteEnvironment.hospital_id == hospital_id)
    if status is not None:
        query = query.where(RemoteEnvironment.status == status)
    environments = session.scalars(
        query.order_by(RemoteEnvironment.name, RemoteEnvironment.id).offset(offset).limit(limit)
    ).all()
    evaluations = evaluate_remote_environments(
        session, [environment.id for environment in environments]
    )
    items = [
        remote_environment_response(
            environment,
            session,
            include_evaluation=user.role.value == "ADMIN",
            evaluation=evaluations[environment.id],
        )
        for environment in environments
    ]
    if include_freshness:
        return RemoteEnvironmentListResponse(
            items=items,
            freshness=api_freshness(*(environment.updated_at for environment in environments)),
        )
    return items


@router.post(
    "/remote-environments",
    response_model=RemoteEnvironmentResponse,
    status_code=201,
    summary="Create a remote environment",
)
def create_remote_environment(
    payload: RemoteEnvironmentCreate,
    request: Request,
    session: DBSession,
    admin: AdminUser,
) -> RemoteEnvironmentResponse:
    hospital = session.get(Hospital, payload.hospital_id)
    if hospital is None or hospital.feishu_record_id is None:
        raise AppError("REMOTE_ENVIRONMENT_NOT_FOUND", "Remote environment not found", 404)
    _validate_workspace_assignment(
        session, policy=payload.workspace_policy, pool_id=payload.workspace_pool_id
    )
    _check_name_conflict(session, hospital_id=payload.hospital_id, name=payload.name)
    environment = RemoteEnvironment(**payload.model_dump())
    session.add(environment)
    try:
        session.flush()
        if payload.status == RemoteEnvironmentStatus.ENABLED:
            evaluation = evaluate_remote_environment(session, environment.id, for_update=True)
            if not evaluation.requestable:
                session.rollback()
                raise AppError(
                    "REMOTE_ENVIRONMENT_NOT_READY",
                    "Remote environment configuration is not ready to enable",
                    status_code=409,
                )
        _audit(
            session,
            request,
            actor_user_id=admin.id,
            action="REMOTE_ENVIRONMENT_CREATED",
            object_id=environment.id,
            fields=list(payload.model_fields_set),
        )
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise AppError(
            "REMOTE_ENVIRONMENT_CONFLICT",
            "Remote environment could not be created",
            status_code=409,
        ) from exc
    return remote_environment_response(environment, session, include_evaluation=True)


@router.patch(
    "/remote-environments/{environment_id}",
    response_model=RemoteEnvironmentResponse,
    summary="Update a remote environment",
)
def update_remote_environment(
    payload: RemoteEnvironmentPatch,
    request: Request,
    environment_id: Annotated[UUID, Path()],
    session: DBSession,
    admin: AdminUser,
) -> RemoteEnvironmentResponse:
    environment = session.get(RemoteEnvironment, environment_id)
    if environment is None:
        raise AppError(
            "REMOTE_ENVIRONMENT_NOT_FOUND", "Remote environment not found", status_code=404
        )
    if environment.hospital is None or environment.hospital.feishu_record_id is None:
        raise AppError(
            "REMOTE_ENVIRONMENT_NOT_FOUND", "Remote environment not found", status_code=404
        )

    previous_status = environment.status
    updates: dict[str, Any] = payload.model_dump(exclude_unset=True)
    if {"workspace_policy", "workspace_pool_id"}.intersection(updates):
        old_evaluation = evaluate_remote_environment(session, environment.id, for_update=True)
        if any("INSTANCE_ACTIVE_FACTS" in member.reason_codes for member in old_evaluation.members):
            raise AppError(
                "WORKSPACE_IN_USE",
                "Remote environment has active workspace facts and cannot change assignment",
                status_code=409,
            )
    policy = updates.get("workspace_policy", environment.workspace_policy)
    pool_id = updates.get("workspace_pool_id", environment.workspace_pool_id)
    _validate_workspace_assignment(session, policy=policy, pool_id=pool_id)
    if "name" in updates:
        _check_name_conflict(
            session,
            hospital_id=environment.hospital_id,
            name=updates["name"],
            exclude_id=environment.id,
        )
    fields = sorted(updates)
    for key, value in updates.items():
        setattr(environment, key, value)
    try:
        session.flush()
        requires_enable_gate = previous_status != RemoteEnvironmentStatus.ENABLED or any(
            field in updates for field in ("workspace_policy", "workspace_pool_id")
        )
        if environment.status == RemoteEnvironmentStatus.ENABLED and requires_enable_gate:
            evaluation = evaluate_remote_environment(session, environment.id, for_update=True)
            if not evaluation.requestable:
                session.rollback()
                raise AppError(
                    "REMOTE_ENVIRONMENT_NOT_READY",
                    "Remote environment configuration is not ready to enable",
                    status_code=409,
                )
        _audit(
            session,
            request,
            actor_user_id=admin.id,
            action="REMOTE_ENVIRONMENT_UPDATED",
            object_id=environment.id,
            fields=fields,
        )
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise AppError(
            "REMOTE_ENVIRONMENT_CONFLICT",
            "Remote environment could not be updated",
            status_code=409,
        ) from exc
    return remote_environment_response(environment, session, include_evaluation=True)


__all__ = [
    "RemoteEnvironmentEvaluationResponse",
    "RemoteEnvironmentCreate",
    "RemoteEnvironmentPatch",
    "RemoteEnvironmentResponse",
    "ResourceCheckResponse",
    "ResourceMemberEvaluationResponse",
    "remote_environment_response",
    "router",
    "visible_environments",
]
