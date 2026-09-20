"""Remote-environment read and administrator configuration APIs.

The endpoint deliberately treats VPN and bastion values as write-only fields:
they may be accepted by an administrator request, but response models expose
only whether a value is configured.  Hospital master data remains owned by
the Feishu sync module.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import String, cast, exists, func, or_, select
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
    RemoteSession,
    User,
    WorkspaceInstance,
    WorkspaceLease,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
    WorkspacePool,
)
from app.proxmox.service import invalidate_observation_binding
from app.workspaces.resource_evaluator import (
    AvailabilitySummary,
    RemoteEnvironmentEvaluation,
    ResourceComputedState,
    evaluate_remote_environment,
    evaluate_remote_environments,
)

router = APIRouter(prefix="/api/v1", tags=["remote-environments"])
DBSession = Annotated[Session, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]
AdminUser = Annotated[User, Depends(require_admin)]
AvailabilitySummaryState = Literal[
    "DISABLED",
    "CONFIGURATION_ERROR",
    "BUSY_OR_BLOCKED",
    "AVAILABLE",
    "CHECK_FAILED",
    "PENDING_UPDATE",
    "NOT_RUNNING",
]
AvailabilitySummarySort = Literal["CAPACITY"]


class ResourceCheckResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    passed: bool
    reason_code: str | None


class ResourceMemberEvaluationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instance_id: UUID
    workspace_name: str | None = None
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


class AvailabilitySummaryResponse(BaseModel):
    """Additive, observation-aware summary; legacy evaluation fields stay intact."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    state: str
    observation_state: str
    reason_codes: list[str]
    capacity_confirmed_available: int
    capacity_unknown: int
    capacity_unavailable: int
    capacity_total: int
    capacity_state: str
    last_success_at: datetime | None
    last_attempt_at: datetime | None


class WorkspaceOccupancyResponse(ApiModel):
    """Minimal, visibility-scoped occupancy facts for a remote environment."""

    model_config = ConfigDict(extra="forbid")

    state: Literal["AVAILABLE", "SELF", "OCCUPIED", "RELEASING", "CAPACITY", "UNKNOWN"]
    display_name: str | None = None
    is_self: bool = False
    phase: str | None = None
    started_at: datetime | None = None
    expected_end_at: datetime | None = None
    observed_at: datetime
    capacity_total: int | None = None
    capacity_available: int | None = None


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
    status_category: str
    requestable: bool
    availability_error_code: str | None
    availability_message: str | None
    freshness: ApiFreshness
    evaluation: RemoteEnvironmentEvaluationResponse | None = None
    occupancy: WorkspaceOccupancyResponse | None = None
    availability_summary: AvailabilitySummaryResponse | None = None


class AppliedSummaryQueryResponse(BaseModel):
    """Echo the validated server-side summary query applied to this page."""

    model_config = ConfigDict(extra="forbid")

    summary_state: AvailabilitySummaryState | None
    summary_sort: AvailabilitySummarySort | None


class RemoteEnvironmentListResponse(ApiModel):
    """Collection envelope used by refresh-aware clients.

    The legacy array response remains available when ``include_freshness`` is
    omitted so older clients do not break while new clients get a timestamp
    even for an empty collection.
    """

    items: list[RemoteEnvironmentResponse]
    freshness: ApiFreshness
    total: int
    offset: int
    limit: int
    applied_summary_query: AppliedSummaryQueryResponse | None = None


class RemoteEnvironmentOptionResponse(ApiModel):
    """Bounded environment identity used by administrator selectors."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    name: str
    hospital_id: UUID
    status: RemoteEnvironmentStatus
    workspace_policy: WorkspacePolicy


class RemoteEnvironmentOptionListResponse(ApiModel):
    model_config = ConfigDict(extra="forbid")

    items: list[RemoteEnvironmentOptionResponse]
    total: int
    offset: int
    limit: int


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
    *,
    workspace_names: dict[UUID, str | None] | None = None,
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
                workspace_name=(
                    workspace_names.get(member.instance_id) if workspace_names is not None else None
                ),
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


def _availability_summary_response(
    summary: AvailabilitySummary | None,
) -> AvailabilitySummaryResponse:
    if summary is None:
        return AvailabilitySummaryResponse(
            state="PENDING_UPDATE",
            observation_state="PENDING_UPDATE",
            reason_codes=[],
            capacity_confirmed_available=0,
            capacity_unknown=0,
            capacity_unavailable=0,
            capacity_total=0,
            capacity_state="UNKNOWN",
            last_success_at=None,
            last_attempt_at=None,
        )
    return AvailabilitySummaryResponse(
        schema_version=summary.schema_version,
        state=summary.state,
        observation_state=summary.observation_state,
        reason_codes=list(summary.reason_codes),
        capacity_confirmed_available=summary.capacity_confirmed_available,
        capacity_unknown=summary.capacity_unknown,
        capacity_unavailable=summary.capacity_unavailable,
        capacity_total=summary.capacity_total,
        capacity_state=summary.capacity_state,
        last_success_at=summary.last_success_at,
        last_attempt_at=summary.last_attempt_at,
    )


CURRENT_OCCUPANCY_STATUSES = (
    WorkspaceLeaseStatus.LEASED,
    WorkspaceLeaseStatus.IN_USE,
    WorkspaceLeaseStatus.DISCONNECTED,
    WorkspaceLeaseStatus.RELEASING,
)
KNOWN_LEASE_STATUS_VALUES = frozenset(status.value for status in WorkspaceLeaseStatus)
CURRENT_OCCUPANCY_STATUS_VALUES = frozenset(status.value for status in CURRENT_OCCUPANCY_STATUSES)
OCCUPANCY_PHASES = {
    WorkspaceLeaseStatus.LEASED: "已分配",
    WorkspaceLeaseStatus.IN_USE: "连接中",
    WorkspaceLeaseStatus.DISCONNECTED: "已断开",
    WorkspaceLeaseStatus.RELEASING: "释放处理中",
}


def build_occupancy_summaries(
    session: Session,
    environments: Sequence[RemoteEnvironment],
    evaluations: dict[UUID, RemoteEnvironmentEvaluation],
    *,
    viewer_user_id: UUID,
    observed_at: datetime | None = None,
) -> dict[UUID, WorkspaceOccupancyResponse]:
    """Build one bounded occupancy read for all visible environments.

    Dedicated environments expose at most one redacted owner summary. Shared
    pools expose capacity only. Lease/slot/active-session facts are queried as
    a set; a conflicting dedicated result fails closed to ``UNKNOWN``.
    """

    if not environments:
        return {}
    environment_ids = tuple(environment.id for environment in environments)
    active_session = exists(
        select(RemoteSession.id).where(
            RemoteSession.lease_id == WorkspaceLease.id,
            RemoteSession.disconnected_at.is_(None),
        )
    )
    active_slot = exists(
        select(WorkspaceLeaseSlot.lease_id).where(
            WorkspaceLeaseSlot.lease_id == WorkspaceLease.id,
        )
    )
    raw_status = cast(WorkspaceLease.status, String).label("raw_status")
    rows = session.execute(
        select(
            WorkspaceLease.id,
            WorkspaceLease.remote_environment_id,
            WorkspaceLease.user_id,
            raw_status,
            WorkspaceLease.started_at,
            WorkspaceLease.expected_end_at,
            User.name,
        )
        .outerjoin(User, User.id == WorkspaceLease.user_id)
        .where(
            WorkspaceLease.remote_environment_id.in_(environment_ids),
            or_(
                raw_status.in_(CURRENT_OCCUPANCY_STATUS_VALUES),
                active_session,
                active_slot,
                raw_status.is_(None),
                ~raw_status.in_(KNOWN_LEASE_STATUS_VALUES),
            ),
        )
        .order_by(
            WorkspaceLease.remote_environment_id,
            WorkspaceLease.started_at.desc(),
            WorkspaceLease.id.desc(),
        )
    ).all()
    by_environment: dict[UUID, list[dict[str, Any]]] = {}
    for lease_id, environment_id, user_id, status, started_at, expected_end_at, user_name in rows:
        by_environment.setdefault(environment_id, []).append(
            {
                "id": lease_id,
                "remote_environment_id": environment_id,
                "user_id": user_id,
                "status": status,
                "started_at": started_at,
                "expected_end_at": expected_end_at,
                "user_name": user_name,
            }
        )

    observed = observed_at or datetime.now(timezone.utc)
    result: dict[UUID, WorkspaceOccupancyResponse] = {}
    for environment in environments:
        evaluation = evaluations.get(environment.id)
        environment_rows = by_environment.get(environment.id, [])
        non_current_rows = [
            row for row in environment_rows if row["status"] not in CURRENT_OCCUPANCY_STATUS_VALUES
        ]
        if non_current_rows:
            result[environment.id] = WorkspaceOccupancyResponse(
                state="UNKNOWN", observed_at=observed
            )
            continue
        if environment.workspace_policy == WorkspacePolicy.POOL:
            if evaluation is None:
                result[environment.id] = WorkspaceOccupancyResponse(
                    state="UNKNOWN", observed_at=observed
                )
            else:
                result[environment.id] = WorkspaceOccupancyResponse(
                    state="CAPACITY",
                    phase="共享池容量摘要",
                    observed_at=observed,
                    capacity_total=len(evaluation.members),
                    capacity_available=len(evaluation.safe_instance_ids),
                )
            continue

        if len(environment_rows) != 1:
            if not environment_rows and evaluation is not None and evaluation.requestable:
                result[environment.id] = WorkspaceOccupancyResponse(
                    state="AVAILABLE",
                    phase="当前无人占用",
                    observed_at=observed,
                )
            else:
                result[environment.id] = WorkspaceOccupancyResponse(
                    state="UNKNOWN", observed_at=observed
                )
            continue

        lease = environment_rows[0]
        if lease["status"] not in CURRENT_OCCUPANCY_STATUS_VALUES:
            result[environment.id] = WorkspaceOccupancyResponse(
                state="UNKNOWN", observed_at=observed
            )
            continue
        is_self = lease["user_id"] == viewer_user_id
        status = WorkspaceLeaseStatus(lease["status"])
        result[environment.id] = WorkspaceOccupancyResponse(
            state=(
                "RELEASING"
                if status == WorkspaceLeaseStatus.RELEASING
                else ("SELF" if is_self else "OCCUPIED")
            ),
            display_name="你" if is_self else lease["user_name"],
            is_self=is_self,
            phase=OCCUPANCY_PHASES.get(status, "状态待确认"),
            started_at=lease["started_at"],
            expected_end_at=lease["expected_end_at"],
            observed_at=observed,
        )
    return result


def _workspace_names_for_evaluations(
    session: Session,
    evaluations: dict[UUID, RemoteEnvironmentEvaluation],
) -> dict[UUID, str | None]:
    instance_ids = {
        member.instance_id for evaluation in evaluations.values() for member in evaluation.members
    }
    if not instance_ids:
        return {}
    rows = session.execute(
        select(WorkspaceInstance.id, WorkspaceInstance.vm_name).where(
            WorkspaceInstance.id.in_(instance_ids)
        )
    ).all()
    return {
        instance_id: (name.strip() if name and name.strip() else None) for instance_id, name in rows
    }


def remote_environment_response(
    environment: RemoteEnvironment,
    session: Session | None = None,
    *,
    include_evaluation: bool = False,
    evaluation: RemoteEnvironmentEvaluation | None = None,
    occupancy: WorkspaceOccupancyResponse | None = None,
    workspace_names: dict[UUID, str | None] | None = None,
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
    reason_codes = list(evaluation.reason_codes) if evaluation is not None else []
    member_reason_codes = (
        [reason for member in evaluation.members for reason in member.reason_codes]
        if evaluation is not None
        else []
    )
    all_reason_codes = [*reason_codes, *member_reason_codes]
    if environment.status == RemoteEnvironmentStatus.DISABLED:
        status_category = "DISABLED"
    elif environment.status == RemoteEnvironmentStatus.MAINTENANCE:
        status_category = "MAINTENANCE"
    elif any(
        reason
        in {
            "HOSPITAL_NOT_AVAILABLE",
            "ENVIRONMENT_NOT_ENABLED",
            "WORKSPACE_ASSIGNMENT_INVALID",
            "WORKSPACE_POOL_INVALID",
            "WORKSPACE_POOL_DISABLED",
            "WORKSPACE_POOL_COMPATIBILITY_UNAVAILABLE",
            "WORKSPACE_INCOMPATIBLE",
            "INSTANCE_ASSIGNMENT_INVALID",
            "INSTANCE_PROXMOX_CONFIGURATION_INCOMPLETE",
            "INSTANCE_GUACAMOLE_MAPPING_INCOMPLETE",
            "INSTANCE_COMPATIBILITY_MISMATCH",
        }
        for reason in all_reason_codes
    ):
        status_category = "CONFIGURATION_ERROR"
    elif "INSTANCE_REUSE_NOT_READY" in all_reason_codes:
        # Reuse review is a separate operational state. The evaluator still
        # owns readiness/computed_state and remains fail-closed, but the
        # resource list distinguishes cleanup/reuse work from bad config.
        status_category = "REUSE_PENDING"
    elif any(
        reason
        in {
            "INSTANCE_PROXMOX_STALE",
            "INSTANCE_PROXMOX_ERROR",
            "INSTANCE_PROXMOX_NOT_RUNNING",
        }
        for reason in all_reason_codes
    ):
        status_category = "STALE_STATUS"
    elif occupancy is not None and occupancy.state == "UNKNOWN":
        status_category = "UNKNOWN"
    elif occupancy is not None and (
        occupancy.state in {"OCCUPIED", "RELEASING"}
        or (occupancy.state == "CAPACITY" and occupancy.capacity_available == 0)
    ):
        status_category = "OCCUPIED"
    elif requestable:
        status_category = "AVAILABLE"
    else:
        status_category = "UNKNOWN"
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
        status_category=status_category,
        requestable=requestable,
        availability_error_code=availability_error_code,
        availability_message=_availability_message(availability_error_code),
        freshness=api_freshness(environment.updated_at),
        evaluation=(
            _evaluation_response(evaluation, workspace_names=workspace_names)
            if include_evaluation and evaluation
            else None
        ),
        occupancy=occupancy,
        availability_summary=_availability_summary_response(
            evaluation.availability_summary if evaluation is not None else None
        ),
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


def _lock_assignment_instances(
    session: Session,
    *,
    environment_id: UUID,
    old_policy: WorkspacePolicy,
    old_pool_id: UUID | None,
    new_policy: WorkspacePolicy,
    new_pool_id: UUID | None,
) -> list[WorkspaceInstance]:
    """Lock old/new assignment rows in the environment→pool→instance order."""

    pool_ids = tuple(
        sorted(
            {pool_id for pool_id in (old_pool_id, new_pool_id) if pool_id is not None},
            key=str,
        )
    )
    if pool_ids:
        session.scalars(
            select(WorkspacePool)
            .where(WorkspacePool.id.in_(pool_ids))
            .order_by(WorkspacePool.id)
            .with_for_update()
        ).all()

    member_filters = []
    if old_policy == WorkspacePolicy.DEDICATED:
        member_filters.append(WorkspaceInstance.dedicated_environment_id == environment_id)
    elif old_pool_id is not None:
        member_filters.append(WorkspaceInstance.pool_id == old_pool_id)
    if new_policy == WorkspacePolicy.DEDICATED:
        member_filters.append(WorkspaceInstance.dedicated_environment_id == environment_id)
    elif new_pool_id is not None:
        member_filters.append(WorkspaceInstance.pool_id == new_pool_id)
    if not member_filters:
        return []
    return list(
        session.scalars(
            select(WorkspaceInstance)
            .where(or_(*member_filters))
            .order_by(WorkspaceInstance.id)
            .with_for_update()
        ).all()
    )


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
    name: str | None = Query(default=None, max_length=255),
    summary_state: AvailabilitySummaryState | None = None,
    summary_sort: AvailabilitySummarySort | None = None,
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
    normalized_name = name.strip() if name else ""
    if normalized_name:
        query = query.where(RemoteEnvironment.name.ilike(f"%{normalized_name}%"))
    summary_query = summary_state is not None or summary_sort is not None
    total = (
        int(session.scalar(select(func.count()).select_from(query.subquery())) or 0)
        if include_freshness and not summary_query
        else None
    )
    query = query.order_by(RemoteEnvironment.name, RemoteEnvironment.id)
    if not summary_query:
        query = query.offset(offset).limit(limit)
    environments = list(session.scalars(query).all())
    evaluations = evaluate_remote_environments(
        session, [environment.id for environment in environments]
    )
    if summary_query:
        # Evaluate the complete visible candidate set in batched DB reads.
        # Filtering, ordering, total and pagination must share this same set;
        # neither this path nor the legacy page-only path invokes a provider.
        summaries = {
            environment_id: _availability_summary_response(evaluation.availability_summary)
            for environment_id, evaluation in evaluations.items()
        }
        if summary_state is not None:
            environments = [
                environment
                for environment in environments
                if summaries[environment.id].state == summary_state
            ]
        if summary_sort == "CAPACITY":
            environments.sort(
                key=lambda environment: (
                    -summaries[environment.id].capacity_confirmed_available,
                    summaries[environment.id].capacity_unknown,
                    environment.id.int,
                )
            )
        total = len(environments)
        environments = environments[offset : offset + limit]
        # Occupancy and member-name response work stays bounded to the page.
        evaluations = {environment.id: evaluations[environment.id] for environment in environments}
    occupancies = build_occupancy_summaries(
        session,
        environments,
        evaluations,
        viewer_user_id=user.id,
    )
    workspace_names = _workspace_names_for_evaluations(session, evaluations)
    items = [
        remote_environment_response(
            environment,
            session,
            include_evaluation=user.role.value == "ADMIN",
            evaluation=evaluations[environment.id],
            occupancy=occupancies.get(environment.id),
            workspace_names=workspace_names,
        )
        for environment in environments
    ]
    if include_freshness:
        return RemoteEnvironmentListResponse(
            items=items,
            freshness=api_freshness(*(environment.updated_at for environment in environments)),
            total=total if total is not None else len(environments),
            offset=offset,
            limit=limit,
            applied_summary_query=(
                AppliedSummaryQueryResponse(
                    summary_state=summary_state,
                    summary_sort=summary_sort,
                )
                if summary_query
                else None
            ),
        )
    return items


def _escape_like_contains(value: str) -> str:
    """Escape SQL LIKE metacharacters while retaining literal contains search."""

    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@router.get(
    "/admin/remote-environment-options",
    response_model=RemoteEnvironmentOptionListResponse,
    summary="List bounded administrator remote-environment options",
)
def list_admin_remote_environment_options(
    response: Response,
    session: DBSession,
    _admin: AdminUser,
    name: str | None = Query(default=None, max_length=255),
    ids: Annotated[list[UUID] | None, Query()] = None,
    offset: int = Query(default=0, ge=0, le=100_000),
    limit: int = Query(default=20, ge=1, le=50),
) -> RemoteEnvironmentOptionListResponse:
    """Return only the identity fields needed by admin environment selectors."""

    if ids is not None:
        if len(ids) > 50 or not ids:
            raise AppError(
                "REMOTE_ENVIRONMENT_OPTIONS_INVALID",
                "ids must contain between 1 and 50 values",
                status_code=422,
            )
        if name is not None or offset != 0:
            raise AppError(
                "REMOTE_ENVIRONMENT_OPTIONS_INVALID",
                "ids cannot be combined with name or offset",
                status_code=422,
            )

    query = (
        select(RemoteEnvironment)
        .join(Hospital, Hospital.id == RemoteEnvironment.hospital_id)
        .where(Hospital.feishu_record_id.is_not(None))
    )
    if ids is not None:
        unique_ids = list(dict.fromkeys(ids))
        query = query.where(RemoteEnvironment.id.in_(unique_ids))
    elif name is not None and name.strip():
        escaped_name = _escape_like_contains(name.strip())
        query = query.where(RemoteEnvironment.name.ilike(f"%{escaped_name}%", escape="\\"))

    total = int(session.scalar(select(func.count()).select_from(query.subquery())) or 0)
    effective_limit = 50 if ids is not None else limit
    environments = list(
        session.scalars(
            query.order_by(RemoteEnvironment.name, RemoteEnvironment.id)
            .offset(offset)
            .limit(effective_limit)
        ).all()
    )
    response.headers["Cache-Control"] = "no-store"
    return RemoteEnvironmentOptionListResponse(
        items=[
            RemoteEnvironmentOptionResponse(
                id=environment.id,
                name=environment.name,
                hospital_id=environment.hospital_id,
                status=environment.status,
                workspace_policy=environment.workspace_policy,
            )
            for environment in environments
        ],
        total=total,
        offset=offset,
        limit=effective_limit,
    )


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
    environment = session.scalar(
        select(RemoteEnvironment).where(RemoteEnvironment.id == environment_id).with_for_update()
    )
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
    policy = updates.get("workspace_policy", environment.workspace_policy)
    pool_id = updates.get("workspace_pool_id", environment.workspace_pool_id)
    _validate_workspace_assignment(session, policy=policy, pool_id=pool_id)
    assignment_changed = (
        policy != environment.workspace_policy or pool_id != environment.workspace_pool_id
    )
    assignment_instances: list[WorkspaceInstance] = []
    if assignment_changed:
        assignment_instances = _lock_assignment_instances(
            session,
            environment_id=environment.id,
            old_policy=environment.workspace_policy,
            old_pool_id=environment.workspace_pool_id,
            new_policy=policy,
            new_pool_id=pool_id,
        )
        old_evaluation = evaluate_remote_environment(session, environment.id)
        if any("INSTANCE_ACTIVE_FACTS" in member.reason_codes for member in old_evaluation.members):
            raise AppError(
                "WORKSPACE_IN_USE",
                "Remote environment has active workspace facts and cannot change assignment",
                status_code=409,
            )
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
        for instance in assignment_instances:
            invalidate_observation_binding(instance)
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
    "RemoteEnvironmentOptionResponse",
    "RemoteEnvironmentOptionListResponse",
    "ResourceCheckResponse",
    "ResourceMemberEvaluationResponse",
    "AvailabilitySummaryResponse",
    "AppliedSummaryQueryResponse",
    "remote_environment_response",
    "router",
    "visible_environments",
]
