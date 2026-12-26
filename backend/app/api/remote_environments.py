"""Remote-environment read and administrator configuration APIs.

Legacy vpn_entry and bastion_url remain write-only. Only explicitly published
addresses are returned to administrators and authorized hospital viewers.
Hospital master data remains owned by the Feishu sync module.
"""

from __future__ import annotations

import ipaddress
import re
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator
from sqlalchemy import Select, String, and_, case, cast, exists, func, or_, select
from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.api.auth import get_current_user, require_admin
from app.api.dependencies import get_db
from app.api.errors import AppError
from app.api.private_search import SearchName, SearchPage, body_only
from app.api.schema import ApiFreshness, ApiModel, api_freshness
from app.api.security_audit import source_ip as _source_ip
from app.api.text_input import FreeText, SingleLine, check_text
from app.auth.hospital_access import hospital_access_enforced, hospital_scope_filter
from app.db.models import (
    AuditLog,
    EnvironmentType,
    GuacamoleLaunchClaim,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    Hospital,
    ProxmoxStatus,
    RemoteEnvironment,
    RemoteEnvironmentAsset,
    RemoteEnvironmentStatus,
    RemoteSession,
    User,
    UserRole,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
    WorkspacePool,
)
from app.proxmox.service import invalidate_observation_binding, refresh_workspace_instance
from app.workspaces.assets import (
    WINDOWS_ASSET_INVENTORY_POOL_ID,
    assert_asset_list_idle,
    asset_list_ids,
    assign_windows_assets,
    confirm_prepared_assets,
    enable_generated_pool_if_ready,
    pending_asset_confirmations,
)
from app.workspaces.onboarding import assert_new_activity_allowed, lock_maintenance_fence
from app.workspaces.resource_evaluator import (
    CONFIGURATION_MEMBER_REASONS,
    AvailabilitySummary,
    RemoteEnvironmentEvaluation,
    ResourceComputedState,
    ResourceMemberEvaluation,
    evaluate_remote_environment,
    evaluate_remote_environments,
)

router = APIRouter(prefix="/api/v1", tags=["remote-environments"])
DBSession = Annotated[Session, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]
AdminUser = Annotated[User, Depends(require_admin)]
AvailabilitySummaryState = Literal[
    "WAKEABLE",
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
    capacity_wakeable: int = 0
    capacity_unknown: int
    capacity_unavailable: int
    capacity_total: int
    capacity_state: str
    last_success_at: datetime | None
    last_attempt_at: datetime | None


PoolOccupantStatus = Literal["LEASED", "IN_USE", "DISCONNECTED", "RELEASING"]
PoolUnavailableReason = Literal[
    "OFFLINE", "MAINTENANCE", "REUSE_PENDING", "OCCUPIED", "UNKNOWN", "UNAVAILABLE"
]


class PoolOccupantResponse(ApiModel):
    display_name: str | None
    is_self: bool
    status: PoolOccupantStatus
    expected_end_at: datetime | None = None


class PoolUnavailableResponse(ApiModel):
    reason: PoolUnavailableReason
    count: int


class PoolDetailsResponse(ApiModel):
    occupants: list[PoolOccupantResponse]
    unavailable: list[PoolUnavailableResponse]

    def all_occupied(self, total: int | None) -> bool:
        hidden = sum(item.count for item in self.unavailable if item.reason == "OCCUPIED")
        return bool(total) and total == len(self.occupants) + hidden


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
    pool_details: PoolDetailsResponse | None = None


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
    asset_list_enabled: bool = False
    asset_ids: list[UUID] | None = None
    activation_error_code: str | None = None


class EnvironmentAccessResponse(RemoteEnvironmentResponse):
    access_vpn_entry: str | None = None
    bastion_name: str | None = None
    access_bastion_url: str | None = None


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
    hospital_name: str
    status: RemoteEnvironmentStatus
    workspace_policy: WorkspacePolicy


class RemoteEnvironmentOptionListResponse(ApiModel):
    model_config = ConfigDict(extra="forbid")

    items: list[RemoteEnvironmentOptionResponse]
    total: int
    offset: int
    limit: int


def _validate_address(value: str, *, vpn: bool) -> str:
    # Copy-only metadata. No requests, redirects, URL credentials or signed links.
    if re.search(r"[\s\\?#@%\x00-\x1f\x7f]", value):
        raise ValueError("Invalid access address")
    bare = "://" not in value
    parts = urlsplit("//" + value if bare else value)
    if (bare and (not vpn or parts.path)) or (not bare and parts.scheme not in {"https", "http"}):
        raise ValueError("Invalid access protocol")
    if not parts.hostname or parts.netloc.endswith(":") or parts.port == 0:
        raise ValueError("Invalid access host")
    host = parts.hostname
    if "[" in parts.netloc and not re.fullmatch(r"\[[0-9A-Fa-f:.]+\](?::[0-9]+)?", parts.netloc):
        raise ValueError("Invalid access host")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if (
            len(host) > 253
            or re.fullmatch(r"[0-9.]+", host)
            or not all(
                re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", part)
                for part in host.split(".")
            )
        ):
            raise ValueError("Invalid access host") from None
    return value


class AccessFields(BaseModel):
    access_vpn_entry: str | None = Field(default=None, max_length=512)
    bastion_name: str | None = Field(default=None, max_length=128)
    access_bastion_url: str | None = Field(default=None, max_length=2048)

    @field_validator("access_vpn_entry", "access_bastion_url", "bastion_name", mode="before")
    @classmethod
    def trim_access(cls, value: object) -> object:
        return (check_text(value).strip() or None) if isinstance(value, str) else value

    @field_validator("access_vpn_entry", "access_bastion_url")
    @classmethod
    def validate_access(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is None:
            return None
        try:
            return _validate_address(value, vpn=info.field_name == "access_vpn_entry")
        except ValueError:
            code = (
                "INVALID_VPN_ENTRY"
                if info.field_name == "access_vpn_entry"
                else "INVALID_BASTION_URL"
            )
            raise AppError(code, "Invalid access address", 422) from None


class RemoteEnvironmentCreate(AccessFields):
    model_config = ConfigDict(extra="forbid")

    hospital_id: UUID
    name: SingleLine = Field(min_length=1, max_length=255)
    environment_type: EnvironmentType
    vpn_vendor: SingleLine | None = Field(default=None, max_length=128)
    vpn_auth_type: SingleLine | None = Field(default=None, max_length=128)
    vpn_entry: SingleLine | None = Field(default=None, max_length=512)
    bastion_url: SingleLine | None = Field(default=None, max_length=2048)
    workspace_policy: WorkspacePolicy
    workspace_pool_id: UUID | None = None
    asset_ids: list[UUID] | None = Field(default=None, max_length=100)
    confirm_asset_cleanup: bool = False
    status: RemoteEnvironmentStatus
    instructions: FreeText | None = Field(default=None, max_length=2000)
    file_upload_enabled: bool = True
    file_download_enabled: bool = False

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("name must not be blank")
        return value


class RemoteEnvironmentPatch(AccessFields):
    model_config = ConfigDict(extra="forbid")

    name: SingleLine | None = Field(default=None, min_length=1, max_length=255)
    environment_type: EnvironmentType | None = None
    vpn_vendor: SingleLine | None = Field(default=None, max_length=128)
    vpn_auth_type: SingleLine | None = Field(default=None, max_length=128)
    vpn_entry: SingleLine | None = Field(default=None, max_length=512)
    bastion_url: SingleLine | None = Field(default=None, max_length=2048)
    workspace_policy: WorkspacePolicy | None = None
    workspace_pool_id: UUID | None = None
    asset_ids: list[UUID] | None = Field(default=None, max_length=100)
    confirm_asset_cleanup: bool = False
    status: RemoteEnvironmentStatus | None = None
    instructions: FreeText | None = Field(default=None, max_length=2000)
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
        capacity_wakeable=summary.capacity_wakeable,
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


def _operator_environment_visibility() -> tuple[ColumnElement[bool], ...]:
    return (
        Hospital.enabled.is_(True),
        RemoteEnvironment.status == RemoteEnvironmentStatus.ENABLED,
    )


def _pool_member_occupant(
    rows: Sequence[RowMapping],
    pool_id: UUID | None,
    viewer_user_id: UUID,
    *,
    observed_at: datetime,
) -> PoolOccupantResponse | None:
    if len(rows) != 1:
        return None
    row = rows[0]
    if (
        row["lease_status"] not in CURRENT_OCCUPANCY_STATUS_VALUES
        or row["slot_lease_id"] != row["lease_id"]
        or row["member_status"] != row["lease_status"]
        or row["lease_user_id"] is None
    ):
        return None
    if pool_id is None:
        if not row["lease_had_asset_membership"]:
            return None
    elif (
        row["member_pool_id"] != pool_id
        or row["member_dedicated_id"] is not None
        or row["lease_pool_id"] != pool_id
        or row["lease_policy"] != WorkspacePolicy.POOL.value
    ):
        return None
    is_self = row["lease_user_id"] == viewer_user_id
    display_name = "你" if is_self else row["visible_name"]
    expected_end_at = row["lease_expected_end_at"]
    # Lease DATETIME values in storage use naive UTC.
    show_expected_end = (
        display_name is not None
        and row["lease_status"] != WorkspaceLeaseStatus.RELEASING.value
        and expected_end_at is not None
        and expected_end_at > observed_at
    )
    return PoolOccupantResponse(
        display_name=display_name,
        is_self=is_self,
        status=row["lease_status"],
        expected_end_at=expected_end_at if show_expected_end else None,
    )


def _pool_unavailable_reason(
    member: ResourceMemberEvaluation, rows: Sequence[RowMapping], pool_id: UUID | None
) -> PoolUnavailableReason:
    if not rows or (
        pool_id is not None
        and (rows[0]["member_pool_id"] != pool_id or rows[0]["member_dedicated_id"] is not None)
    ):
        return "UNKNOWN"
    if any(row["lease_id"] is not None or row["slot_lease_id"] is not None for row in rows):
        return "UNKNOWN"
    reasons = member.reason_codes
    member_state = rows[0]["member_status"]
    proxmox_state = rows[0]["member_proxmox_status"]
    if "INSTANCE_ACTIVE_FACTS" in reasons or member_state in CURRENT_OCCUPANCY_STATUS_VALUES:
        return "UNKNOWN"
    if "INSTANCE_REUSE_NOT_READY" in reasons:
        return "REUSE_PENDING"
    if member_state == WorkspaceInstanceStatus.MAINTENANCE.value:
        return "MAINTENANCE"
    if member_state == WorkspaceInstanceStatus.OFFLINE.value:
        return "OFFLINE"
    if member.observation_state in {"PENDING_UPDATE", "CHECK_FAILED"} or proxmox_state not in {
        ProxmoxStatus.RUNNING.value,
        ProxmoxStatus.STOPPED.value,
        ProxmoxStatus.PAUSED.value,
    }:
        return "UNKNOWN"
    if proxmox_state in {ProxmoxStatus.STOPPED.value, ProxmoxStatus.PAUSED.value}:
        return "OFFLINE"
    return "UNAVAILABLE"


def _blocked_pool_details(
    session: Session,
    environments: Sequence[RemoteEnvironment],
    evaluations: dict[UUID, RemoteEnvironmentEvaluation],
    *,
    viewer_user_id: UUID,
    observed_at: datetime,
) -> dict[UUID, PoolDetailsResponse]:
    memberships: dict[UUID, tuple[RemoteEnvironment, tuple[ResourceMemberEvaluation, ...]]] = {}
    for environment in environments:
        evaluation = evaluations.get(environment.id)
        if (
            (
                environment.asset_list_enabled
                or (
                    environment.workspace_policy == WorkspacePolicy.POOL
                    and environment.workspace_pool_id is not None
                )
            )
            and environment.status == RemoteEnvironmentStatus.ENABLED
            and evaluation is not None
            and evaluation.members
            and not evaluation.safe_instance_ids
            and not evaluation.wakeable_instance_ids
            and evaluation.hard_error_code is None
        ):
            memberships[environment.id] = environment, evaluation.members

    member_ids = {member.instance_id for _, members in memberships.values() for member in members}
    if not member_ids:
        return {}

    # Load the bounded member set once. Include conflicting leases and orphan
    # blocking facts so a plausible looking slot cannot hide another owner.
    lease_status = cast(WorkspaceLease.status, String)
    open_session = exists(
        select(RemoteSession.id).where(
            RemoteSession.lease_id == WorkspaceLease.id, RemoteSession.disconnected_at.is_(None)
        )
    )
    open_intent = exists(
        select(GuacamoleLaunchIntent.id).where(
            GuacamoleLaunchIntent.lease_id == WorkspaceLease.id,
            GuacamoleLaunchIntent.status.in_(
                (GuacamoleLaunchIntentStatus.PENDING, GuacamoleLaunchIntentStatus.CONNECTED)
            ),
        )
    )
    open_claim = exists(
        select(GuacamoleLaunchClaim.id).where(
            GuacamoleLaunchClaim.lease_id == WorkspaceLease.id,
            GuacamoleLaunchClaim.state.in_(("COMMITTED", "CONSUMED")),
        )
    )
    scope_enforced = hospital_access_enforced()
    source_enabled = and_(
        Hospital.feishu_record_id.is_not(None),
        *_operator_environment_visibility(),
    )
    visible_name = case((source_enabled, User.name), else_=None)
    lease_had_asset_membership = case(
        (
            RemoteEnvironment.asset_list_enabled.is_(True),
            exists(
                select(RemoteEnvironmentAsset.workspace_instance_id).where(
                    RemoteEnvironmentAsset.remote_environment_id
                    == WorkspaceLease.remote_environment_id,
                    RemoteEnvironmentAsset.workspace_instance_id == WorkspaceInstance.id,
                )
            ),
        ),
        else_=or_(
            and_(
                RemoteEnvironment.workspace_policy == WorkspacePolicy.DEDICATED,
                WorkspaceInstance.dedicated_environment_id == RemoteEnvironment.id,
            ),
            and_(
                RemoteEnvironment.workspace_policy == WorkspacePolicy.POOL,
                WorkspaceInstance.pool_id == RemoteEnvironment.workspace_pool_id,
            ),
        ),
    )
    rows = session.execute(
        select(
            WorkspaceInstance.id.label("member_id"),
            WorkspaceInstance.pool_id.label("member_pool_id"),
            WorkspaceInstance.dedicated_environment_id.label("member_dedicated_id"),
            cast(WorkspaceInstance.status, String).label("member_status"),
            cast(WorkspaceInstance.proxmox_status, String).label("member_proxmox_status"),
            WorkspaceLeaseSlot.lease_id.label("slot_lease_id"),
            WorkspaceLease.id.label("lease_id"),
            WorkspaceLease.user_id.label("lease_user_id"),
            lease_status.label("lease_status"),
            WorkspaceLease.expected_end_at.label("lease_expected_end_at"),
            RemoteEnvironment.workspace_pool_id.label("lease_pool_id"),
            RemoteEnvironment.hospital_id.label("lease_hospital_id"),
            source_enabled.label("source_enabled"),
            cast(RemoteEnvironment.workspace_policy, String).label("lease_policy"),
            lease_had_asset_membership.label("lease_had_asset_membership"),
            visible_name.label("visible_name"),
        )
        .select_from(WorkspaceInstance)
        .outerjoin(
            WorkspaceLeaseSlot, WorkspaceLeaseSlot.workspace_instance_id == WorkspaceInstance.id
        )
        .outerjoin(
            WorkspaceLease,
            and_(
                WorkspaceLease.workspace_instance_id == WorkspaceInstance.id,
                or_(
                    lease_status.in_(CURRENT_OCCUPANCY_STATUS_VALUES),
                    lease_status.is_(None),
                    ~lease_status.in_(KNOWN_LEASE_STATUS_VALUES),
                    WorkspaceLease.id == WorkspaceLeaseSlot.lease_id,
                    open_session,
                    open_intent,
                    open_claim,
                ),
            ),
        )
        .outerjoin(RemoteEnvironment, RemoteEnvironment.id == WorkspaceLease.remote_environment_id)
        .outerjoin(Hospital, Hospital.id == RemoteEnvironment.hospital_id)
        .outerjoin(User, User.id == WorkspaceLease.user_id)
        .where(WorkspaceInstance.id.in_(member_ids))
    ).mappings()
    by_member: dict[UUID, list[RowMapping]] = defaultdict(list)
    for row in rows:
        by_member[row["member_id"]].append(row)

    result: dict[UUID, PoolDetailsResponse] = {}
    for environment_id, (environment, members) in memberships.items():
        pool_id = None if environment.asset_list_enabled else environment.workspace_pool_id
        occupants: list[PoolOccupantResponse] = []
        unavailable: Counter[PoolUnavailableReason] = Counter()
        for member in members:
            member_rows = by_member[member.instance_id]
            if set(member.reason_codes).intersection(
                CONFIGURATION_MEMBER_REASONS - {"INSTANCE_REUSE_NOT_READY"}
            ):
                unavailable["UNAVAILABLE"] += 1
                continue
            occupant = _pool_member_occupant(
                member_rows,
                pool_id,
                viewer_user_id,
                observed_at=observed_at,
            )
            if occupant is not None:
                if (
                    scope_enforced
                    and member_rows[0]["lease_hospital_id"] != environment.hospital_id
                    and not member_rows[0]["source_enabled"]
                ):
                    unavailable["OCCUPIED"] += 1
                else:
                    occupants.append(occupant)
            else:
                unavailable[_pool_unavailable_reason(member, member_rows, pool_id)] += 1
        result[environment_id] = PoolDetailsResponse(
            occupants=occupants,
            unavailable=[
                PoolUnavailableResponse(reason=reason, count=count)
                for reason, count in sorted(unavailable.items())
            ],
        )
    return result


def build_occupancy_summaries(
    session: Session,
    environments: Sequence[RemoteEnvironment],
    evaluations: dict[UUID, RemoteEnvironmentEvaluation],
    *,
    viewer_user_id: UUID,
    observed_at: datetime | None = None,
    include_pool_details: bool = False,
) -> dict[UUID, WorkspaceOccupancyResponse]:
    """Build one bounded occupancy read for all visible environments.

    Dedicated environments expose at most one redacted owner summary. A blocked
    shared pool may include a bounded member summary in operator hospital detail.
    Lease/slot/active-session facts are queried as a set; a conflicting dedicated
    result fails closed to ``UNKNOWN``.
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
    observed_utc_naive = (
        observed.astimezone(timezone.utc).replace(tzinfo=None) if observed.tzinfo else observed
    )
    pool_details = (
        _blocked_pool_details(
            session,
            environments,
            evaluations,
            viewer_user_id=viewer_user_id,
            observed_at=observed_utc_naive,
        )
        if include_pool_details
        else {}
    )
    result: dict[UUID, WorkspaceOccupancyResponse] = {}
    for environment in environments:
        evaluation = evaluations.get(environment.id)
        environment_rows = by_environment.get(environment.id, [])
        non_current_rows = [
            row for row in environment_rows if row["status"] not in CURRENT_OCCUPANCY_STATUS_VALUES
        ]
        if non_current_rows and not environment.asset_list_enabled:
            result[environment.id] = WorkspaceOccupancyResponse(
                state="UNKNOWN", observed_at=observed
            )
            continue
        if environment.asset_list_enabled or environment.workspace_policy == WorkspacePolicy.POOL:
            if evaluation is None:
                result[environment.id] = WorkspaceOccupancyResponse(
                    state="UNKNOWN", observed_at=observed
                )
            else:
                result[environment.id] = WorkspaceOccupancyResponse(
                    state="CAPACITY",
                    phase="资产容量摘要" if environment.asset_list_enabled else "共享池容量摘要",
                    observed_at=observed,
                    capacity_total=len(evaluation.members),
                    capacity_available=(
                        len(evaluation.safe_instance_ids) + len(evaluation.wakeable_instance_ids)
                        if not environment.asset_list_enabled or evaluation.requestable
                        else 0
                    ),
                    pool_details=pool_details.get(environment.id),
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
    include_access: bool = False,
    evaluation: RemoteEnvironmentEvaluation | None = None,
    occupancy: WorkspaceOccupancyResponse | None = None,
    workspace_names: dict[UUID, str | None] | None = None,
    activation_error_code: str | None = None,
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
    availability_message = _availability_message(availability_error_code)
    if (
        availability_error_code == "VM_EXTERNAL_STATUS_UNSAFE"
        and occupancy is not None
        and occupancy.pool_details is not None
        and occupancy.pool_details.all_occupied(occupancy.capacity_total)
    ):
        availability_message = "当前资产均已占用，请在释放后重试。"
    return EnvironmentAccessResponse(
        access_vpn_entry=environment.access_vpn_entry if include_access else None,
        bastion_name=environment.bastion_name if include_access else None,
        access_bastion_url=environment.access_bastion_url if include_access else None,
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
        availability_message=availability_message,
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
        asset_list_enabled=bool(environment.asset_list_enabled),
        asset_ids=(
            [member.instance_id for member in evaluation.members]
            if environment.asset_list_enabled and include_evaluation and evaluation is not None
            else None
        ),
        activation_error_code=activation_error_code,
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
    allow_existing_disabled_pool: bool = False,
) -> WorkspacePool | None:
    if policy == WorkspacePolicy.DEDICATED:
        if pool_id is not None:
            raise AppError(
                "WORKSPACE_POOL_INVALID",
                "Dedicated environments cannot reference a workspace pool",
                status_code=422,
            )
        return None

    if pool_id is None or pool_id == WINDOWS_ASSET_INVENTORY_POOL_ID:
        raise AppError(
            "WORKSPACE_POOL_INVALID",
            "Pool environments must reference a workspace pool",
            status_code=422,
        )
    pool = session.scalar(
        select(WorkspacePool)
        .where(WorkspacePool.id == pool_id)
        .with_for_update(read=True)
        .execution_options(populate_existing=True)
    )
    if pool is None or (not pool.enabled and not allow_existing_disabled_pool):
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
    at: datetime | None = None,
) -> list[RemoteEnvironment]:
    """Return environments under the same visibility rule as INT-002."""

    query = _visible_environment_query(user, at=at).where(
        RemoteEnvironment.hospital_id == hospital_id
    )
    if status is not None:
        query = query.where(RemoteEnvironment.status == status)
    return list(session.scalars(query.order_by(RemoteEnvironment.name, RemoteEnvironment.id)).all())


def _visible_environment_query(
    user: User, *, at: datetime | None = None
) -> Select[tuple[RemoteEnvironment]]:
    query = (
        select(RemoteEnvironment)
        .join(Hospital, Hospital.id == RemoteEnvironment.hospital_id)
        .where(Hospital.feishu_record_id.is_not(None))
    )
    if user.role != UserRole.ADMIN:
        query = query.where(*_operator_environment_visibility())
    return query.where(hospital_scope_filter(user.id, RemoteEnvironment.hospital_id, at=at))


class EnvironmentSearch(SearchPage):
    hospital_id: UUID | None = None
    status: RemoteEnvironmentStatus | None = None
    name: SearchName | None = None
    summary_state: AvailabilitySummaryState | None = None
    summary_sort: AvailabilitySummarySort | None = None
    include_freshness: bool = False


@router.post("/remote-environments/search", dependencies=[Depends(body_only)])
def search_environments(
    session: DBSession, user: CurrentUser, response: Response, filters: EnvironmentSearch
) -> list[RemoteEnvironmentResponse] | RemoteEnvironmentListResponse:
    return list_remote_environments(session, user, response, **filters.model_dump())


@router.get(
    "/remote-environments",
    response_model=list[RemoteEnvironmentResponse] | RemoteEnvironmentListResponse,
    summary="List remote environments",
)
def list_remote_environments(
    session: DBSession,
    user: CurrentUser,
    response: Response,
    hospital_id: UUID | None = None,
    status: RemoteEnvironmentStatus | None = None,
    name: str | None = Query(default=None, max_length=255),
    summary_state: AvailabilitySummaryState | None = None,
    summary_sort: AvailabilitySummarySort | None = None,
    offset: int = Query(default=0, ge=0, le=100_000),
    limit: int = Query(default=50, ge=1, le=100),
    include_freshness: bool = Query(default=False, include_in_schema=False),
) -> list[RemoteEnvironmentResponse] | RemoteEnvironmentListResponse:
    response.headers["Cache-Control"] = "no-store"
    now = datetime.now(timezone.utc)
    query = _visible_environment_query(user, at=now)
    if hospital_id is not None:
        if user.role == UserRole.ADMIN:
            visible = session.scalar(
                select(Hospital.id).where(
                    Hospital.id == hospital_id,
                    Hospital.feishu_record_id.is_not(None),
                    hospital_scope_filter(user.id, Hospital.id, at=now),
                )
            )
        else:
            visible = session.scalar(
                query.with_only_columns(RemoteEnvironment.id)
                .where(RemoteEnvironment.hospital_id == hospital_id)
                .limit(1)
            )
        if visible is None:
            raise AppError(
                "REMOTE_ENVIRONMENT_NOT_FOUND",
                "Remote environment not found",
                status_code=404,
            )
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
        observed_at=now,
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


class OptionSearch(SearchPage):
    name: SearchName | None = None
    ids: list[UUID] | None = Field(None, min_length=1, max_length=50)
    limit: int = Field(20, ge=1, le=50)


@router.post("/admin/remote-environment-options/search", dependencies=[Depends(body_only)])
def search_options(
    session: DBSession, admin: AdminUser, response: Response, filters: OptionSearch
) -> RemoteEnvironmentOptionListResponse:
    return list_admin_remote_environment_options(response, session, admin, **filters.model_dump())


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
        select(
            RemoteEnvironment.id,
            RemoteEnvironment.name,
            RemoteEnvironment.hospital_id,
            Hospital.name.label("hospital_name"),
            RemoteEnvironment.status,
            RemoteEnvironment.workspace_policy,
        )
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
    environments = session.execute(
        query.order_by(RemoteEnvironment.name, RemoteEnvironment.id)
        .offset(offset)
        .limit(effective_limit)
    ).mappings()
    response.headers["Cache-Control"] = "no-store"
    return RemoteEnvironmentOptionListResponse(
        items=[RemoteEnvironmentOptionResponse.model_validate(row) for row in environments],
        total=total,
        offset=offset,
        limit=effective_limit,
    )


_MAX_ACTIVATION_REFRESHES = 3
_ACTIVATION_REFRESH_TIMEOUT_SECONDS = 2.0


@dataclass(frozen=True)
class _AssetActivationPlan:
    updated_at: datetime
    asset_ids: list[UUID]
    confirmations: dict[UUID, tuple[str, int]]
    status: RemoteEnvironmentStatus


def _asset_activation_provider():
    # The workspace API already owns construction of the read-only provider.
    from app.api.workspaces import get_proxmox_provider

    return get_proxmox_provider()


def _activate_saved_assets(
    session: Session,
    environment_id: UUID,
    *,
    plan: _AssetActivationPlan,
    admin_id: UUID,
    request: Request,
) -> str | None:
    if not plan.asset_ids:
        return "WINDOWS_ASSET_NONE_SELECTED"

    evaluation = evaluate_remote_environment(session, environment_id)
    candidates = []
    if not evaluation.safe_instance_ids or plan.confirmations:
        candidates = sorted(
            (
                item
                for item in evaluation.members
                if "INSTANCE_ACTIVE_FACTS" not in item.reason_codes
                and {
                    "INSTANCE_PROXMOX_STALE",
                    "INSTANCE_PROXMOX_ERROR",
                    "INSTANCE_PROXMOX_NOT_RUNNING",
                }.intersection(item.reason_codes)
            ),
            # Give members not examined by a previous bounded save their
            # turn before refreshing an already observed unavailable VM.
            key=lambda item: (item.last_attempt_at or datetime.min, item.instance_id),
        )[:_MAX_ACTIVATION_REFRESHES]
    refresh_error: str | None = None
    if candidates:
        provider = _asset_activation_provider()
        for member in candidates:
            try:
                refresh_workspace_instance(
                    session,
                    instance_id=member.instance_id,
                    actor_user_id=admin_id,
                    provider=provider,
                    timeout_seconds=_ACTIVATION_REFRESH_TIMEOUT_SECONDS,
                    source_ip=_source_ip(request),
                )
            except AppError as exc:
                session.rollback()
                refresh_error = exc.code

    session.rollback()
    try:
        assert_new_activity_allowed(session)
    except AppError as exc:
        session.rollback()
        return exc.code
    environment = session.scalar(
        select(RemoteEnvironment)
        .where(RemoteEnvironment.id == environment_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        environment is None
        or not environment.asset_list_enabled
        or environment.status != plan.status
        or environment.updated_at != plan.updated_at
        or asset_list_ids(session, environment_id, for_update=True) != plan.asset_ids
    ):
        session.rollback()
        return "WINDOWS_ASSET_CONFIGURATION_CHANGED"

    try:
        confirm_prepared_assets(
            session,
            environment,
            plan.confirmations,
            admin_id=admin_id,
            source_ip=_source_ip(request),
        )
    except AppError as exc:
        session.rollback()
        return exc.code
    if plan.status == RemoteEnvironmentStatus.ENABLED:
        # Retrying pending members in an enabled configuration leaves current
        # leases and the environment's admission state alone.
        session.commit()
        return refresh_error
    environment.status = RemoteEnvironmentStatus.ENABLED
    session.flush()
    evaluation = evaluate_remote_environment(session, environment_id, for_update=True)
    if not evaluation.requestable:
        environment.status = RemoteEnvironmentStatus.CONFIGURING
        session.commit()
        if any("INSTANCE_REUSE_NOT_READY" in member.reason_codes for member in evaluation.members):
            return "WINDOWS_ASSET_CLEANUP_REQUIRED"
        return refresh_error or evaluation.acquisition_error_code or "REMOTE_ENVIRONMENT_NOT_READY"
    _audit(
        session,
        request,
        actor_user_id=admin_id,
        action="REMOTE_ENVIRONMENT_UPDATED",
        object_id=environment_id,
        fields=["status"],
    )
    session.commit()
    return None


def _prepared_activation(
    session: Session,
    environment: RemoteEnvironment,
    confirm_cleanup: bool,
    *,
    keep_enabled: bool = False,
) -> _AssetActivationPlan:
    if not keep_enabled:
        environment.status = RemoteEnvironmentStatus.CONFIGURING
    environment.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    session.flush()
    ids = asset_list_ids(session, environment.id, for_update=True)
    return _AssetActivationPlan(
        environment.updated_at,
        ids,
        pending_asset_confirmations(session, ids) if confirm_cleanup else {},
        environment.status,
    )


@router.post(
    "/remote-environments",
    response_model=EnvironmentAccessResponse,
    status_code=201,
    summary="Create a remote environment",
)
def create_remote_environment(
    payload: RemoteEnvironmentCreate,
    request: Request,
    response: Response,
    session: DBSession,
    admin: AdminUser,
) -> RemoteEnvironmentResponse:
    response.headers["Cache-Control"] = "no-store"
    if payload.asset_ids is not None:
        assert_new_activity_allowed(session)
        if payload.workspace_pool_id is not None:
            raise AppError("WINDOWS_ASSET_SELECTION_INVALID", "Select assets directly", 422)
    elif payload.confirm_asset_cleanup:
        raise AppError("WINDOWS_ASSET_SELECTION_INVALID", "Select assets directly", 422)
    elif payload.workspace_policy == WorkspacePolicy.POOL:
        lock_maintenance_fence(session)
    hospital = session.get(Hospital, payload.hospital_id)
    if hospital is None or hospital.feishu_record_id is None:
        raise AppError("REMOTE_ENVIRONMENT_NOT_FOUND", "Remote environment not found", 404)
    values = payload.model_dump(exclude={"asset_ids", "confirm_asset_cleanup"})
    if payload.asset_ids is None:
        _validate_workspace_assignment(
            session, policy=payload.workspace_policy, pool_id=payload.workspace_pool_id
        )
    else:
        values["workspace_policy"] = WorkspacePolicy.DEDICATED
        values["workspace_pool_id"] = None
    _check_name_conflict(session, hospital_id=payload.hospital_id, name=payload.name)
    environment = RemoteEnvironment(**values)
    session.add(environment)
    activation = None
    admin_id = admin.id
    try:
        session.flush()
        if payload.asset_ids is not None:
            assign_windows_assets(session, environment, payload.asset_ids)
            if environment.status == RemoteEnvironmentStatus.ENABLED:
                activation = _prepared_activation(
                    session, environment, payload.confirm_asset_cleanup
                )
            session.flush()
        if environment.status == RemoteEnvironmentStatus.ENABLED:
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
        environment_id = environment.id
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise AppError(
            "REMOTE_ENVIRONMENT_CONFLICT",
            "Remote environment could not be created",
            status_code=409,
        ) from exc
    activation_error = None
    if activation is not None:
        activation_error = _activate_saved_assets(
            session,
            environment_id,
            plan=activation,
            admin_id=admin_id,
            request=request,
        )
    return remote_environment_response(
        environment,
        session,
        include_evaluation=True,
        include_access=True,
        activation_error_code=activation_error,
    )


@router.patch(
    "/remote-environments/{environment_id}",
    response_model=EnvironmentAccessResponse,
    summary="Update a remote environment",
)
def update_remote_environment(
    payload: RemoteEnvironmentPatch,
    request: Request,
    response: Response,
    environment_id: Annotated[UUID, Path()],
    session: DBSession,
    admin: AdminUser,
) -> RemoteEnvironmentResponse:
    response.headers["Cache-Control"] = "no-store"
    if payload.asset_ids is not None or payload.confirm_asset_cleanup:
        assert_new_activity_allowed(session)
    elif payload.model_fields_set & {
        "workspace_policy",
        "workspace_pool_id",
        "environment_type",
    } or payload.status not in {None, RemoteEnvironmentStatus.ENABLED}:
        lock_maintenance_fence(session)
    environment = session.scalar(
        select(RemoteEnvironment)
        .where(RemoteEnvironment.id == environment_id)
        .with_for_update()
        .execution_options(populate_existing=True)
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
    previous_type = environment.environment_type
    modern = environment.asset_list_enabled or payload.asset_ids is not None
    if not modern and payload.confirm_asset_cleanup:
        raise AppError("WINDOWS_ASSET_SELECTION_INVALID", "Select assets directly", 422)
    if payload.asset_ids is not None and payload.workspace_pool_id is not None:
        raise AppError("WINDOWS_ASSET_SELECTION_INVALID", "Select assets directly", 422)
    updates: dict[str, Any] = payload.model_dump(
        exclude_unset=True, exclude={"asset_ids", "confirm_asset_cleanup"}
    )
    policy = updates.get("workspace_policy", environment.workspace_policy)
    pool_id = updates.get("workspace_pool_id", environment.workspace_pool_id)
    assignment_changed = (
        policy != environment.workspace_policy or pool_id != environment.workspace_pool_id
    )
    assignment_instances: list[WorkspaceInstance] = []
    if not modern:
        _validate_workspace_assignment(
            session,
            policy=policy,
            pool_id=pool_id,
            allow_existing_disabled_pool=not assignment_changed,
        )
    if not modern and assignment_changed:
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
    if modern:
        if payload.asset_ids is None and assignment_changed:
            raise AppError("WINDOWS_ASSET_SELECTION_INVALID", "Select assets directly", 422)
        # Explicit asset selection defines the final assignment rather than
        # temporarily writing these fields before the membership transaction.
        updates.pop("workspace_policy", None)
        updates.pop("workspace_pool_id", None)
        assignment_changed = False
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
    activation = None
    admin_id = admin.id
    try:
        type_changed = previous_type != environment.environment_type
        if modern and (payload.asset_ids is not None or type_changed):
            selected = payload.asset_ids
            if selected is None:
                selected = asset_list_ids(session, environment.id, for_update=True)
            assignment_changed = assign_windows_assets(
                session,
                environment,
                selected,
                retire_legacy_gate=(
                    environment.workspace_pool_id is not None
                    and payload.asset_ids is not None
                    and previous_status != RemoteEnvironmentStatus.ENABLED
                    and environment.status == RemoteEnvironmentStatus.ENABLED
                ),
                revalidate=type_changed,
            )
            if payload.asset_ids is not None:
                fields.append("asset_ids")
            if assignment_changed:
                # Links are stored separately and can change even when every
                # scalar field remains the same.
                environment.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
        if (
            modern
            and not assignment_changed
            and previous_status == RemoteEnvironmentStatus.ENABLED
            and environment.status != RemoteEnvironmentStatus.ENABLED
        ):
            assert_asset_list_idle(session, environment.id)
        session.flush()
        requires_enable_gate = (
            previous_status != RemoteEnvironmentStatus.ENABLED
            or assignment_changed
            or any(field in updates for field in ("workspace_policy", "workspace_pool_id"))
            or (modern and type_changed)
        )
        if environment.status == RemoteEnvironmentStatus.ENABLED and requires_enable_gate:
            if modern:
                activation = _prepared_activation(
                    session, environment, payload.confirm_asset_cleanup
                )
            else:
                if not assignment_changed:
                    enable_generated_pool_if_ready(session, environment)
                    session.flush()
                evaluation = evaluate_remote_environment(session, environment.id, for_update=True)
                if not evaluation.requestable:
                    session.rollback()
                    raise AppError(
                        "REMOTE_ENVIRONMENT_NOT_READY",
                        "Remote environment configuration is not ready to enable",
                        status_code=409,
                    )
        elif (
            modern
            and environment.status == RemoteEnvironmentStatus.ENABLED
            and payload.confirm_asset_cleanup
        ):
            activation = _prepared_activation(session, environment, True, keep_enabled=True)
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
    activation_error = None
    if activation is not None:
        activation_error = _activate_saved_assets(
            session,
            environment_id,
            plan=activation,
            admin_id=admin_id,
            request=request,
        )
    return remote_environment_response(
        environment,
        session,
        include_evaluation=True,
        include_access=True,
        activation_error_code=activation_error,
    )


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
