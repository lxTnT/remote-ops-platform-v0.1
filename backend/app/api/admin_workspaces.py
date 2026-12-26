"""Administrator workspace dashboard and audit queries for P2-004.

Summary and lifecycle facts remain de-identified. C3 adds only whitelisted,
trusted binding identities to administrator lease history. Credentials, VM
addresses, request bodies and general audit JSON are never returned.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import ConfigDict, Field, field_validator
from sqlalchemy import and_, case, exists, false, func, or_, select
from sqlalchemy.orm import Session, aliased
from sqlalchemy.sql import Select
from sqlalchemy.sql.elements import ColumnElement

from app.api import lease_search
from app.api.auth import require_admin
from app.api.collaboration import Gateway
from app.api.dependencies import get_db
from app.api.errors import AppError
from app.api.private_search import SearchName, SearchPage, body_only
from app.api.schema import ApiFreshness, ApiModel, api_freshness
from app.api.security_audit import DENIAL_REASONS, source_ip
from app.api.text_input import SingleLine
from app.collaboration.service import recheck_release_closure, remove_guest_by_admin
from app.core.config import Settings, get_settings
from app.db.models import (
    AccessGroup,
    AuditLog,
    GuacamoleRevokeOutbox,
    Hospital,
    HospitalGrantRule,
    ProxmoxStatus,
    RemoteEnvironment,
    RemoteSession,
    User,
    WorkspaceCollaboration,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
    WorkspacePool,
    utcnow,
)
from app.workspaces.bindings import lease_binding_snapshots
from app.workspaces.service import (
    ACQUISITION_ERROR_MESSAGES,
    release_recovery_diagnostics,
    retry_release_revokes,
)

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])
DBSession = Annotated[Session, Depends(get_db)]
AdminUser = Annotated[User, Depends(require_admin)]
SettingsDependency = Annotated[Settings, Depends(get_settings)]
LeaseScope = Literal["current", "history"]
AuditCategory = Literal["LOGIN", "PASSWORD", "OPERATION"]
AuditAuthMethod = Literal["LOCAL", "LDAP", "FEISHU"]

ACTIVE_LEASE_STATUSES = (
    WorkspaceLeaseStatus.LEASED,
    WorkspaceLeaseStatus.IN_USE,
    WorkspaceLeaseStatus.DISCONNECTED,
    WorkspaceLeaseStatus.RELEASING,
)
BEIJING_OFFSET = timedelta(hours=8)
OCCUPIED_INSTANCE_STATUSES = {
    WorkspaceInstanceStatus.LEASED,
    WorkspaceInstanceStatus.IN_USE,
    WorkspaceInstanceStatus.DISCONNECTED,
    WorkspaceInstanceStatus.RELEASING,
}

AUDIT_CATEGORY_ACTIONS: dict[AuditCategory, tuple[str, ...]] = {
    "LOGIN": ("AUTH_LOGIN", "AUTH_LOGIN_FAILED", "AUTH_LOGIN_STARTED", "AUTH_LOGOUT"),
    "PASSWORD": ("AUTH_PASSWORD_CHANGED", "USER_PASSWORD_RESET"),
    "OPERATION": (
        "ACCESS_DENIED",
        "ACCESS_UNAVAILABLE",
        "FEISHU_SYNC_INTERVAL_UPDATED",
        "WORKSPACE_DURATION_POLICY_UPDATED",
        "FEISHU_SYNC_REQUESTED",
        "HTTPS_DRAFT",
        "HTTPS_CHECK",
        "HTTPS_DISCARD",
        "HTTPS_RESTORE",
        "HTTPS_APPLY",
        "USER_CREATED",
        "USER_UPDATED",
        "USER_UNLOCKED",
        "ACCESS_GROUP_CREATED",
        "HOSPITAL_ACCESS_BASELINE_IMPORTED",
        "ACCESS_GROUP_UPDATED",
        "ACCESS_GROUP_MEMBER_ADDED",
        "ACCESS_GROUP_MEMBER_REMOVED",
        "HOSPITAL_ACCESS_GRANT_CREATED",
        "HOSPITAL_ACCESS_GRANT_REVOKED",
        "HOSPITAL_ACCESS_GRANT_RESCHEDULED",
        "HOSPITAL_ACCESS_GRANT_TRANSFERRED",
        "HOSPITAL_GRANT_RULE_CREATED",
        "HOSPITAL_GRANT_RULE_UPDATED",
        "LDAP_USER_APPROVED",
        "AUTH_USER_SELF_ENROLLED",
        "LDAP_SESSIONS_REVOKED",
        "REMOTE_ENVIRONMENT_CREATED",
        "REMOTE_ENVIRONMENT_UPDATED",
        "WORKSPACE_POOL_CREATED",
        "WORKSPACE_POOL_UPDATED",
        "WORKSPACE_INSTANCE_CREATED",
        "WORKSPACE_INSTANCE_UPDATED",
        "WORKSPACE_INSTANCE_REBOUND",
        "VM_NETWORK_MODE_CHANGED",
        "VM_NETWORK_CHECK",
        "VM_NETWORK_ADDRESS_CHANGED",
        "VM_NETWORK_STATUS_CHANGED",
        "VM_NETWORK_PREPARATION_FAILED",
        "VM_NETWORK_ALTERNATE_SELECTED",
        "VM_NETWORK_RECOVERED",
        "WORKSPACE_REUSE_VERIFIED",
        "RESOURCE_ONBOARDING_CREDENTIALS_REGISTERED",
        "RESOURCE_ONBOARDING_UPDATE_FAILED",
        "LEASE_ACQUIRE_FAILED",
        "LEASE_FORCE_RELEASE_REQUESTED",
        "LEASE_FORCE_RELEASED",
        "LEASE_RELEASE_RETRY_REQUESTED",
        "COLLABORATION_GUEST_REMOVED",
        "FILE_TRANSFER_KILL_SWITCH_UPDATED",
        "FILE_TRANSFER_AUDIT_EXPORTED",
    ),
}

AUDIT_AUTH_METHODS: dict[str, AuditAuthMethod] = {
    "local": "LOCAL",
    "ldap": "LDAP",
    "feishu": "FEISHU",
}
AUDIT_LOGIN_REASONS = frozenset(
    {
        "ACCOUNT_DISABLED",
        "ACCOUNT_EXPIRED",
        "ACCOUNT_LOCKED",
        "AMBIGUOUS",
        "ADAPTER_ERROR",
        "AUTH_IDENTITY_INVALID",
        "AUTH_TENANT_MISMATCH",
        "DIRECTORY_CONNECT_FAILED",
        "DIRECTORY_BIND_FAILED",
        "DIRECTORY_IDENTITY_FAILED",
        "DIRECTORY_PROFILE_FAILED",
        "IDENTITY_CHANGED",
        "INVALID_AUTHORIZATION_CODE",
        "INVALID_CREDENTIALS",
        "INVALID_INPUT",
        "INVALID_PROVIDER_IDENTITY_RESPONSE",
        "INVALID_PROVIDER_RESPONSE",
        "INVALID_PROVIDER_TOKEN_RESPONSE",
        "LIMITED",
        "LOCKED",
        "MISSING_CODE",
        "MISSING_PROVIDER_USER_ID",
        "MISSING_PROVIDER_USER_NAME",
        "NOT_APPROVED",
        "NOT_FOUND",
        "PASSWORD_EXPIRED",
        "PASSWORD_MUST_CHANGE",
        "PROVIDER_DENIED",
        "PROVIDER_NOT_CONFIGURED",
        "PROVIDER_REJECTED_REQUEST",
        "PROVIDER_UNAVAILABLE",
        "SOURCE_LIMITED",
        "STATE_MISMATCH",
        "STATE_UNKNOWN_EXPIRED_OR_REPLAYED",
        "UNAVAILABLE",
        "USER_DISABLED",
        "VERIFICATION_FAILED",
    }
)
AUDIT_CHANGE_FIELDS = {
    "ACCESS_GROUP": frozenset({"name", "description", "enabled"}),
    "USER": frozenset({"name", "role", "status"}),
    "REMOTE_ENVIRONMENT": frozenset(
        {
            "name",
            "environment_type",
            "workspace_policy",
            "workspace_pool_id",
            "asset_ids",
            "status",
            "file_upload_enabled",
            "file_download_enabled",
        }
    ),
    "WORKSPACE_INSTANCE": frozenset(
        {"vm_name", "pool_id", "dedicated_environment_id", "status", "collaboration_enabled"}
    ),
    "WORKSPACE_POOL": frozenset({"name", "pool_type", "enabled"}),
}
AUDIT_FIELD_ACTIONS = {
    "ACCESS_GROUP_UPDATED": "ACCESS_GROUP",
    "USER_UPDATED": "USER",
    "REMOTE_ENVIRONMENT_CREATED": "REMOTE_ENVIRONMENT",
    "REMOTE_ENVIRONMENT_UPDATED": "REMOTE_ENVIRONMENT",
    "WORKSPACE_INSTANCE_CREATED": "WORKSPACE_INSTANCE",
    "WORKSPACE_INSTANCE_UPDATED": "WORKSPACE_INSTANCE",
    "WORKSPACE_POOL_CREATED": "WORKSPACE_POOL",
    "WORKSPACE_POOL_UPDATED": "WORKSPACE_POOL",
}


class AdminWorkspaceSummaryResponse(ApiModel):
    workspace_total: int
    available_count: int
    occupied_count: int
    maintenance_count: int
    offline_count: int
    error_count: int
    abnormal_count: int
    snapshot_stale_count: int
    active_lease_count: int
    freshness: ApiFreshness


class OccupancyTrendDay(ApiModel):
    day: date = Field(serialization_alias="date")
    peak_occupied: int


class OccupancyTrendResponse(ApiModel):
    as_of: datetime
    days: list[OccupancyTrendDay]


class AdminSnapshotResponse(ApiModel):
    model_config = ConfigDict(extra="forbid")

    state: Literal["FRESH", "STALE", "MISSING", "ERROR"]
    status: ProxmoxStatus | None
    last_synced_at: datetime | None
    last_error_at: datetime | None
    error_code: str | None


class HistoricalTargetResponse(ApiModel):
    model_config = ConfigDict(extra="forbid")

    proxmox_node: str
    proxmox_vm_id: int
    guacamole_connection_id: str | None


class AllocatedAssetResponse(ApiModel):
    model_config = ConfigDict(extra="forbid")

    proxmox_vm_id: int
    vm_name: str


class AdminCollaborationGuest(ApiModel):
    collaboration_id: UUID
    display_name: str


class AdminWorkspaceLeaseResponse(ApiModel):
    model_config = ConfigDict(extra="forbid")

    lease_id: UUID
    workspace_instance_id: UUID
    remote_environment_id: UUID
    hospital_id: UUID
    user_id: UUID
    user_name: str
    collaboration_guest: AdminCollaborationGuest | None = None
    hospital_name: str
    remote_environment_name: str
    vm_name: str | None
    current_business_name: str
    binding_history_state: Literal["RECORDED", "UNKNOWN"] = "UNKNOWN"
    historical_binding: HistoricalTargetResponse | None = None
    allocated_asset: AllocatedAssetResponse | None = None
    status: WorkspaceLeaseStatus
    started_at: datetime
    expected_end_at: datetime
    last_activity_at: datetime | None
    released_at: datetime | None
    occupied_seconds: int
    current_occupancy: bool
    release_delivery_status: str | None
    release_error_code: str | None
    consistency: Literal[
        "CONSISTENT",
        "ORPHAN_ACTIVE_LEASE",
        "INSTANCE_STATUS_MISMATCH",
        "ORPHAN_ACTIVE_SESSION",
    ]
    proxmox: AdminSnapshotResponse | None


class AdminWorkspaceLeaseListResponse(ApiModel):
    items: list[AdminWorkspaceLeaseResponse]
    offset: int
    limit: int
    total: int
    freshness: ApiFreshness


class AdminReleaseRetryRequest(ApiModel):
    model_config = ConfigDict(extra="forbid")

    idempotency_key: SingleLine = Field(min_length=1, max_length=128)

    @field_validator("idempotency_key")
    @classmethod
    def normalize_idempotency_key(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("idempotency_key must not be blank")
        return value


class AdminReleaseRecoveryResponse(ApiModel):
    model_config = ConfigDict(extra="forbid")

    lease_status: WorkspaceLeaseStatus
    release_delivery_status: (
        Literal[
            "FAILED",
            "REVOKE_PENDING",
            "WAITING_FOR_DISCONNECT",
            "READY_TO_COMPLETE",
        ]
        | None
    )
    blocker_reason: (
        Literal[
            "REVOKE_DEAD_LETTER",
            "REVOKE_PENDING",
            "REVOKE_NOT_QUEUED",
            "ACTIVE_SESSION",
            "COLLABORATION_CLOSE_PENDING",
            "COLLABORATION_FINALIZING",
            "EXTERNAL_SESSION_FACT",
        ]
        | None
    )
    required_count: int
    succeeded_count: int
    pending_count: int
    failed_count: int
    rearmed_count: int
    idempotent_replay: bool


class AccessAuditChange(ApiModel):
    user_id: UUID | None = None
    group_id: UUID | None = None
    hospital_id: UUID | None = None
    enabled_before: bool | None = None
    enabled_after: bool | None = None
    starts_at: datetime | None = None
    expires_at: datetime | None = None


class AccessAuditReschedule(AccessAuditChange):
    before_starts_at: datetime | None
    before_expires_at: datetime | None


class AccessAuditTransfer(AccessAuditChange):
    from_user_id: UUID | None
    from_group_id: UUID | None
    to_user_id: UUID | None
    to_group_id: UUID | None
    source_grant_id: UUID
    target_grant_id: UUID


class GrantRuleAuditState(ApiModel):
    name: str
    user_id: UUID | None
    group_id: UUID | None
    starts_at: datetime | None
    expires_at: datetime | None


class GrantRuleAuditChange(ApiModel):
    before: GrantRuleAuditState | None
    after: GrantRuleAuditState
    added_hospital_ids: list[UUID]
    removed_hospital_ids: list[UUID]


class AdminAuditLogResponse(ApiModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    actor_user_id: UUID | None
    actor_name: str | None
    action: str
    object_type: str
    object_id: UUID | None
    result: str
    occurred_at: datetime
    object_name: str | None = None
    auth_method: AuditAuthMethod | None = None
    login_ref: str | None = None
    reason_code: str | None = None
    detail_fields: list[str] = Field(default_factory=list)
    access_change: AccessAuditTransfer | AccessAuditReschedule | AccessAuditChange | None = None
    access_operation_id: UUID | None = None
    rule_change: GrantRuleAuditChange | None = None


class AdminAuditLogListResponse(ApiModel):
    items: list[AdminAuditLogResponse]
    offset: int
    limit: int
    total: int
    result_counts: dict[str, int]


def _snapshot_state(
    instance: WorkspaceInstance, settings: Settings
) -> Literal["FRESH", "STALE", "MISSING", "ERROR"]:
    if instance.proxmox_last_error_at is not None and (
        instance.proxmox_last_synced_at is None
        or instance.proxmox_last_error_at > instance.proxmox_last_synced_at
    ):
        return "ERROR"
    if instance.proxmox_last_synced_at is None:
        return "MISSING"
    age_seconds = (utcnow() - instance.proxmox_last_synced_at).total_seconds()
    return "STALE" if age_seconds > settings.proxmox_snapshot_max_age_seconds else "FRESH"


def _snapshot_response(instance: WorkspaceInstance, settings: Settings) -> AdminSnapshotResponse:
    return AdminSnapshotResponse(
        state=_snapshot_state(instance, settings),
        status=instance.proxmox_status,
        last_synced_at=instance.proxmox_last_synced_at,
        last_error_at=instance.proxmox_last_error_at,
        error_code=instance.proxmox_last_error_code,
    )


def _summary_counts(
    session: Session,
) -> tuple[dict[UUID, WorkspaceInstanceStatus], int, set[UUID]]:
    """Read each workspace once and overlay active occupancy evidence.

    A left join from instances to leases can duplicate an instance when bad
    data contains more than one active lease. It also cannot see an active
    remote session whose lease has already moved to a terminal state. Keep
    the evidence sets separate, then classify each instance exactly once in
    ``workspace_summary``.
    """

    instance_rows = session.execute(select(WorkspaceInstance.id, WorkspaceInstance.status)).all()
    statuses = {instance_id: status for instance_id, status in instance_rows}
    active_lease_instances = set(
        session.scalars(
            select(WorkspaceLease.workspace_instance_id).where(
                WorkspaceLease.status.in_(ACTIVE_LEASE_STATUSES)
            )
        ).all()
    )
    active_session_instances = set(
        session.scalars(
            select(WorkspaceLease.workspace_instance_id)
            .join(RemoteSession, RemoteSession.lease_id == WorkspaceLease.id)
            .where(RemoteSession.disconnected_at.is_(None))
        ).all()
    )
    active_lease_count = int(
        session.scalar(
            select(func.count(WorkspaceLease.id)).where(
                WorkspaceLease.status.in_(ACTIVE_LEASE_STATUSES)
            )
        )
        or 0
    )
    return statuses, active_lease_count, active_lease_instances | active_session_instances


@router.get("/workspaces/summary", response_model=AdminWorkspaceSummaryResponse)
def workspace_summary(
    session: DBSession,
    _admin: AdminUser,
    settings: SettingsDependency,
) -> AdminWorkspaceSummaryResponse:
    statuses, active_lease_count, occupied_instance_ids = _summary_counts(session)
    total = len(statuses)
    occupied_ids = occupied_instance_ids & statuses.keys()
    occupied = len(occupied_ids)
    available = sum(
        status == WorkspaceInstanceStatus.AVAILABLE
        for instance_id, status in statuses.items()
        if instance_id not in occupied_instance_ids
    )
    maintenance = sum(
        status == WorkspaceInstanceStatus.MAINTENANCE
        for instance_id, status in statuses.items()
        if instance_id not in occupied_instance_ids
    )
    offline = sum(
        status == WorkspaceInstanceStatus.OFFLINE
        for instance_id, status in statuses.items()
        if instance_id not in occupied_instance_ids
    )
    error = sum(
        status == WorkspaceInstanceStatus.ERROR
        for instance_id, status in statuses.items()
        if instance_id not in occupied_instance_ids
    )
    abnormal = max(0, total - available - occupied - maintenance - offline - error)

    snapshot_rows = session.scalars(select(WorkspaceInstance)).all()
    snapshot_stale_count = sum(
        _snapshot_state(instance, settings) != "FRESH" for instance in snapshot_rows
    )
    return AdminWorkspaceSummaryResponse(
        workspace_total=total,
        available_count=available,
        occupied_count=occupied,
        maintenance_count=maintenance,
        offline_count=offline,
        error_count=error,
        abnormal_count=abnormal,
        snapshot_stale_count=snapshot_stale_count,
        active_lease_count=active_lease_count,
        freshness=api_freshness(*(instance.updated_at for instance in snapshot_rows)),
    )


def _beijing_day_start(day: date) -> datetime:
    return datetime.combine(day, time.min) - BEIJING_OFFSET


def _occupancy_overlap(start: datetime, end: datetime) -> ColumnElement[bool]:
    if start >= end:
        return false()
    return and_(
        WorkspaceLease.started_at < end,
        or_(
            and_(
                WorkspaceLease.released_at > start,
                WorkspaceLease.released_at > WorkspaceLease.started_at,
            ),
            and_(
                WorkspaceLease.released_at.is_(None),
                WorkspaceLease.status.in_(ACTIVE_LEASE_STATUSES),
            ),
        ),
    )


@router.get("/workspaces/occupancy-trend", response_model=OccupancyTrendResponse)
def workspace_occupancy_trend(
    session: DBSession,
    _admin: AdminUser,
    response: Response,
    days: Literal["7", "30"] = "7",
) -> OccupancyTrendResponse:
    """Return daily peaks of simultaneously occupied workspaces in Beijing time."""
    response.headers["Cache-Control"] = "no-store"
    as_of = utcnow()
    length = int(days)
    first_day = (as_of + BEIJING_OFFSET).date() - timedelta(days=length - 1)
    window_start = _beijing_day_start(first_day)
    peaks = {first_day + timedelta(days=index): 0 for index in range(length)}
    events: defaultdict[datetime, Counter[UUID]] = defaultdict(Counter)
    # An occupied workspace crossing midnight contributes to the next day's
    # peak even if there are no lease starts or releases on that day.
    for day in peaks:
        events.setdefault(_beijing_day_start(day), Counter())
    intervals = select(
        WorkspaceLease.workspace_instance_id, WorkspaceLease.started_at, WorkspaceLease.released_at
    ).where(_occupancy_overlap(window_start, as_of))
    for instance_id, started, released in session.execute(intervals):
        events[max(started, window_start)][instance_id] += 1
        events[min(released, as_of) if released is not None else as_of][instance_id] -= 1

    occupied: Counter[UUID] = Counter()
    for timestamp, changes in sorted(events.items()):
        # Apply all ends and starts at the same instant before sampling the
        # half-open intervals. Multiple leases on one instance still count once.
        for instance_id, delta in changes.items():
            occupied[instance_id] += delta
            if occupied[instance_id] == 0:
                del occupied[instance_id]
        day = (timestamp + BEIJING_OFFSET).date()
        peaks[day] = max(peaks[day], len(occupied))
    return OccupancyTrendResponse(
        as_of=as_of,
        days=[OccupancyTrendDay(day=day, peak_occupied=peak) for day, peak in peaks.items()],
    )


def _active_session_predicate() -> ColumnElement[bool]:
    return exists(
        select(RemoteSession.id).where(
            RemoteSession.lease_id == WorkspaceLease.id,
            RemoteSession.disconnected_at.is_(None),
        )
    )


def _utc_query_time(value: datetime) -> datetime:
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def _lease_filters(
    *,
    status: WorkspaceLeaseStatus | None,
    user_id: UUID | None,
    hospital_id: UUID | None,
    remote_environment_id: UUID | None,
    workspace_instance_id: UUID | None,
    started_from: datetime | None,
    started_to: datetime | None,
    current_only: bool,
    scope: LeaseScope | None = None,
) -> list[ColumnElement[bool]]:
    conditions: list[ColumnElement[bool]] = []
    if current_only or scope is not None:
        is_current = or_(
            WorkspaceLease.status.in_(ACTIVE_LEASE_STATUSES), _active_session_predicate()
        )
        conditions.append(~is_current if scope == "history" else is_current)
    if status is not None:
        conditions.append(WorkspaceLease.status == status)
    if user_id is not None:
        conditions.append(WorkspaceLease.user_id == user_id)
    if hospital_id is not None:
        conditions.append(RemoteEnvironment.hospital_id == hospital_id)
    if remote_environment_id is not None:
        conditions.append(WorkspaceLease.remote_environment_id == remote_environment_id)
    if workspace_instance_id is not None:
        conditions.append(WorkspaceLease.workspace_instance_id == workspace_instance_id)
    if started_from is not None:
        conditions.append(WorkspaceLease.started_at >= _utc_query_time(started_from))
    if started_to is not None:
        conditions.append(WorkspaceLease.started_at < _utc_query_time(started_to))
    return conditions


def _lease_select(conditions: list[ColumnElement[bool]]) -> Select[Any]:
    active_session = _active_session_predicate().label("has_active_session")
    revoke_summary = (
        select(
            GuacamoleRevokeOutbox.lease_id.label("revoke_lease_id"),
            func.count(GuacamoleRevokeOutbox.id).label("revoke_count"),
            func.sum(case((GuacamoleRevokeOutbox.status == "SUCCEEDED", 1), else_=0)).label(
                "revoke_succeeded"
            ),
            func.sum(case((GuacamoleRevokeOutbox.status == "DEAD_LETTER", 1), else_=0)).label(
                "revoke_failed"
            ),
            func.max(
                case(
                    (
                        GuacamoleRevokeOutbox.status == "DEAD_LETTER",
                        GuacamoleRevokeOutbox.last_error_code,
                    ),
                    else_=None,
                )
            ).label("revoke_failure_code"),
            func.max(GuacamoleRevokeOutbox.last_error_code).label("revoke_error_code"),
        )
        .join(WorkspaceLease, WorkspaceLease.id == GuacamoleRevokeOutbox.lease_id)
        .where(
            or_(
                WorkspaceLease.release_generation.is_(None),
                and_(
                    GuacamoleRevokeOutbox.required_for_release.is_(True),
                    GuacamoleRevokeOutbox.release_generation == WorkspaceLease.release_generation,
                ),
            )
        )
        .group_by(GuacamoleRevokeOutbox.lease_id)
        .subquery()
    )
    statement = (
        select(
            WorkspaceLease,
            WorkspaceInstance,
            RemoteEnvironment,
            Hospital,
            User,
            WorkspaceLeaseSlot,
            active_session,
            revoke_summary.c.revoke_count,
            revoke_summary.c.revoke_succeeded,
            revoke_summary.c.revoke_failed,
            revoke_summary.c.revoke_failure_code,
            revoke_summary.c.revoke_error_code,
        )
        .join(WorkspaceInstance, WorkspaceInstance.id == WorkspaceLease.workspace_instance_id)
        .join(
            RemoteEnvironment,
            RemoteEnvironment.id == WorkspaceLease.remote_environment_id,
        )
        .join(Hospital, Hospital.id == RemoteEnvironment.hospital_id)
        .join(User, User.id == WorkspaceLease.user_id)
        .outerjoin(WorkspaceLeaseSlot, WorkspaceLeaseSlot.lease_id == WorkspaceLease.id)
        .outerjoin(
            revoke_summary,
            revoke_summary.c.revoke_lease_id == WorkspaceLease.id,
        )
    )
    if conditions:
        statement = statement.where(and_(*conditions))
    return statement


def _lease_response(
    *,
    lease: WorkspaceLease,
    instance: WorkspaceInstance,
    environment: RemoteEnvironment,
    hospital: Hospital,
    user: User,
    slot: WorkspaceLeaseSlot | None,
    has_active_session: bool,
    settings: Settings,
    release_delivery_status: str | None = None,
    release_error_code: str | None = None,
    historical_binding: dict[str, Any] | None = None,
) -> AdminWorkspaceLeaseResponse:
    is_active = lease.status in ACTIVE_LEASE_STATUSES
    current_occupancy = is_active or has_active_session
    if has_active_session and not is_active:
        consistency: Literal[
            "CONSISTENT",
            "ORPHAN_ACTIVE_LEASE",
            "INSTANCE_STATUS_MISMATCH",
            "ORPHAN_ACTIVE_SESSION",
        ] = "ORPHAN_ACTIVE_SESSION"
    elif is_active and slot is None:
        consistency = "ORPHAN_ACTIVE_LEASE"
    elif current_occupancy and instance.status not in OCCUPIED_INSTANCE_STATUSES:
        consistency = "INSTANCE_STATUS_MISMATCH"
    else:
        consistency = "CONSISTENT"
    end_at = lease.released_at or utcnow()
    occupied_seconds = max(0, int((end_at - lease.started_at).total_seconds()))
    return AdminWorkspaceLeaseResponse(
        lease_id=lease.id,
        workspace_instance_id=instance.id,
        remote_environment_id=environment.id,
        hospital_id=hospital.id,
        user_id=user.id,
        user_name=user.name,
        hospital_name=hospital.name,
        remote_environment_name=environment.name,
        vm_name=instance.vm_name
        if is_active
        else (f"VM {historical_binding['proxmox_vm_id']}" if historical_binding else None),
        current_business_name=instance.vm_name,
        binding_history_state="RECORDED" if historical_binding else "UNKNOWN",
        historical_binding=(
            HistoricalTargetResponse(
                **{
                    key: historical_binding[key]
                    for key in ("proxmox_node", "proxmox_vm_id", "guacamole_connection_id")
                }
            )
            if historical_binding
            else None
        ),
        allocated_asset=(
            AllocatedAssetResponse(
                proxmox_vm_id=lease.allocated_proxmox_vm_id,
                vm_name=lease.allocated_vm_name,
            )
            if lease.allocated_proxmox_vm_id is not None and lease.allocated_vm_name is not None
            else None
        ),
        status=lease.status,
        started_at=lease.started_at,
        expected_end_at=lease.expected_end_at,
        last_activity_at=lease.last_activity_at,
        released_at=lease.released_at,
        occupied_seconds=occupied_seconds,
        current_occupancy=current_occupancy,
        release_delivery_status=release_delivery_status,
        release_error_code=release_error_code,
        consistency=consistency,
        proxmox=_snapshot_response(instance, settings) if is_active else None,
    )


class LeaseOption(ApiModel):
    value: str
    label: str
    detail: str


class LeaseOptions(ApiModel):
    items: list[LeaseOption]
    has_more: bool


@router.get("/workspace-lease-options", response_model=LeaseOptions)
def lease_options(
    session: DBSession,
    _admin: AdminUser,
    kind: lease_search.FieldName,
    scope: LeaseScope,
    q: Annotated[str, Query(max_length=320)] = "",
    hospital_id: UUID | None = None,
    hospital_name: Annotated[str | None, Query(max_length=255)] = None,
    remote_environment_id: UUID | None = None,
    environment_name: Annotated[str | None, Query(max_length=255)] = None,
    user_id: UUID | None = None,
    offset: int = Query(0, ge=0, le=100_000),
    limit: int = Query(20, ge=1, le=50),
):
    conditions = _lease_filters(
        scope=scope,
        status=None,
        user_id=user_id,
        hospital_id=hospital_id,
        remote_environment_id=remote_environment_id,
        workspace_instance_id=None,
        started_from=None,
        started_to=None,
        current_only=False,
    )
    lease_search.add_search(
        session,
        conditions,
        ACTIVE_LEASE_STATUSES,
        hospital_name=hospital_name,
        environment_name=environment_name,
        user_name=None,
        asset=None,
    )
    return lease_search.options(
        session, conditions, ACTIVE_LEASE_STATUSES, kind, q.strip(), offset, limit
    )


def _current_guests(session: Session, lease_ids: list[UUID]) -> dict[UUID, AdminCollaborationGuest]:
    if not lease_ids:
        return {}
    collab = WorkspaceCollaboration
    rows = session.execute(
        select(collab.lease_id, collab.id, User.name)
        .join(User, User.id == collab.guest_user_id)
        .join(WorkspaceLease, WorkspaceLease.id == collab.lease_id)
        .join(RemoteSession, RemoteSession.id == collab.remote_session_id)
        .where(
            collab.lease_id.in_(lease_ids),
            collab.instance_id == WorkspaceLease.workspace_instance_id,
            collab.owner_user_id == WorkspaceLease.user_id,
            collab.active_parent_id == RemoteSession.id,
            RemoteSession.lease_id == collab.lease_id,
            RemoteSession.launch_reference == collab.launch_reference,
            RemoteSession.guacamole_session_id == collab.original_tunnel_id,
            RemoteSession.disconnected_at.is_(None),
            collab.guest_auth_session_id.is_not(None),
            collab.guest_left_at.is_(None),
            collab.state.in_(("preparing", "active", "switching", "unknown")),
        )
    )
    return {
        lease_id: AdminCollaborationGuest(collaboration_id=collaboration_id, display_name=name)
        for lease_id, collaboration_id, name in rows
    }


@router.get("/workspace-leases", response_model=AdminWorkspaceLeaseListResponse)
def list_workspace_leases(
    session: DBSession,
    _admin: AdminUser,
    settings: SettingsDependency,
    lease_id: UUID | None = None,
    status: WorkspaceLeaseStatus | None = None,
    user_id: UUID | None = None,
    hospital_id: UUID | None = None,
    hospital_name: Annotated[str | None, Query(max_length=255)] = None,
    environment_name: Annotated[str | None, Query(max_length=255)] = None,
    user_name: Annotated[str | None, Query(max_length=320)] = None,
    asset: Annotated[str | None, Query(max_length=255)] = None,
    remote_environment_id: UUID | None = None,
    workspace_instance_id: UUID | None = None,
    started_from: datetime | None = None,
    started_to: datetime | None = None,
    current_only: bool = False,
    offset: int = Query(default=0, ge=0, le=100_000),
    limit: int = Query(default=50, ge=1, le=100),
    scope: LeaseScope | None = None,
    occupied_on: date | None = None,
    sort: Literal["due_asc", "due_desc"] | None = None,
) -> AdminWorkspaceLeaseListResponse:
    conditions = _lease_filters(
        status=status,
        user_id=user_id,
        hospital_id=hospital_id,
        remote_environment_id=remote_environment_id,
        workspace_instance_id=workspace_instance_id,
        started_from=started_from,
        started_to=started_to,
        current_only=current_only,
        scope=scope,
    )
    lease_search.add_search(
        session,
        conditions,
        ACTIVE_LEASE_STATUSES,
        hospital_name=hospital_name,
        environment_name=environment_name,
        user_name=user_name,
        asset=asset,
    )
    if lease_id is not None:
        conditions.append(WorkspaceLease.id == lease_id)
    if occupied_on is not None:
        try:
            start = _beijing_day_start(occupied_on)
            end = start + timedelta(days=1)
        except OverflowError:
            raise AppError(
                "OCCUPANCY_DATE_INVALID", "The occupancy date is out of range", status_code=422
            ) from None
        conditions.append(_occupancy_overlap(start, min(end, utcnow())))
    total_subquery = _lease_select(conditions).subquery()
    total = int(session.scalar(select(func.count()).select_from(total_subquery)) or 0)
    order_by: tuple[ColumnElement[Any], ...] = (
        WorkspaceLease.started_at.desc(),
        WorkspaceLease.id.desc(),
    )
    if sort is not None:
        due_time = WorkspaceLease.expected_end_at
        order_by = (
            case((due_time.is_(None), 1), else_=0).asc(),
            due_time.asc() if sort == "due_asc" else due_time.desc(),
            WorkspaceLease.id.desc(),
        )
    rows = session.execute(
        _lease_select(conditions).order_by(*order_by).offset(offset).limit(limit)
    ).all()
    historical_bindings = lease_binding_snapshots(session, [row[0] for row in rows])
    items = [
        _lease_response(
            lease=lease,
            instance=instance,
            environment=environment,
            hospital=hospital,
            user=user,
            slot=slot,
            has_active_session=bool(has_active_session),
            settings=settings,
            historical_binding=historical_bindings.get(lease.id),
            **_release_delivery(
                lease,
                settings,
                revoke_count=int(revoke_count or 0),
                revoke_succeeded=int(revoke_succeeded or 0),
                revoke_failed=int(revoke_failed or 0),
                revoke_failure_code=revoke_failure_code,
                revoke_error_code=revoke_error_code,
            ),
        )
        for (
            lease,
            instance,
            environment,
            hospital,
            user,
            slot,
            has_active_session,
            revoke_count,
            revoke_succeeded,
            revoke_failed,
            revoke_failure_code,
            revoke_error_code,
        ) in rows
    ]
    guests = _current_guests(
        session, [item.lease_id for item in items if item.status == WorkspaceLeaseStatus.IN_USE]
    )
    for item in items:
        item.collaboration_guest = guests.get(item.lease_id)
    return AdminWorkspaceLeaseListResponse(
        items=items,
        offset=offset,
        limit=limit,
        total=total,
        freshness=api_freshness(
            *(timestamp for row in rows for timestamp in (row[0].updated_at, row[1].updated_at))
        ),
    )


@router.post("/workspace-leases/{lease_id}/collaborations/{collaboration_id}/remove-guest")
def remove_collaboration_guest(
    lease_id: UUID,
    collaboration_id: UUID,
    session: DBSession,
    admin: AdminUser,
    gateway: Gateway,
    response: Response,
) -> dict[str, bool]:
    response.headers["Cache-Control"] = "no-store"
    remove_guest_by_admin(session, lease_id, collaboration_id, admin.id, gateway)
    return {"removed": True}


@router.get(
    "/workspace-leases/{lease_id}/release-recovery",
    response_model=AdminReleaseRecoveryResponse,
)
def get_release_recovery(
    lease_id: UUID,
    session: DBSession,
    _admin: AdminUser,
) -> AdminReleaseRecoveryResponse:
    """Return fixed release-fence counters without internal identifiers."""

    return AdminReleaseRecoveryResponse(**release_recovery_diagnostics(session, lease_id))


@router.post(
    "/workspace-leases/{lease_id}/release-recovery/recheck",
    response_model=AdminReleaseRecoveryResponse,
)
def recheck_release_recovery(
    lease_id: UUID, session: DBSession, admin: AdminUser, gateway: Gateway
) -> AdminReleaseRecoveryResponse:
    recheck_release_closure(session, lease_id, admin.id, gateway)
    return AdminReleaseRecoveryResponse(**release_recovery_diagnostics(session, lease_id))


@router.post(
    "/workspace-leases/{lease_id}/release-recovery/retry",
    response_model=AdminReleaseRecoveryResponse,
)
def retry_release_recovery(
    lease_id: UUID,
    payload: AdminReleaseRetryRequest,
    request: Request,
    session: DBSession,
    admin: AdminUser,
) -> AdminReleaseRecoveryResponse:
    """Re-arm eligible current-fence rows for the revoke worker."""

    return AdminReleaseRecoveryResponse(
        **retry_release_revokes(
            session,
            lease_id=lease_id,
            admin_user_id=admin.id,
            idempotency_key=payload.idempotency_key,
            source_ip=source_ip(request),
        )
    )


def _release_delivery(
    lease: WorkspaceLease,
    settings: Settings,
    *,
    revoke_count: int,
    revoke_succeeded: int,
    revoke_failed: int,
    revoke_failure_code: str | None,
    revoke_error_code: str | None,
) -> dict[str, str | None]:
    if lease.status != WorkspaceLeaseStatus.RELEASING:
        return {"release_delivery_status": None, "release_error_code": None}
    if revoke_failed:
        return {
            "release_delivery_status": "FAILED",
            "release_error_code": revoke_failure_code,
        }
    if revoke_count and revoke_succeeded == revoke_count:
        elapsed = (utcnow() - (lease.last_activity_at or lease.started_at)).total_seconds()
        return {
            "release_delivery_status": "WAITING_FOR_DISCONNECT",
            "release_error_code": (
                "GUACAMOLE_DISCONNECT_TIMEOUT"
                if elapsed >= settings.guacamole_disconnect_alert_seconds
                else "GUACAMOLE_DISCONNECT_PENDING"
            ),
        }
    return {
        "release_delivery_status": "REVOKE_PENDING",
        "release_error_code": revoke_error_code,
    }


def _audit_log_details(audit: AuditLog) -> tuple[AuditAuthMethod | None, str | None, list[str]]:
    summary = audit.change_summary
    if not isinstance(summary, dict):
        return None, None, []

    auth_method = None
    reason_code = None
    detail_fields: list[str] = []
    if audit.action in (*AUDIT_CATEGORY_ACTIONS["LOGIN"], *AUDIT_CATEGORY_ACTIONS["PASSWORD"]):
        provider = summary.get("provider")
        # Historical logout was written with a default provider unrelated to the session.
        if audit.action != "AUTH_LOGOUT" and isinstance(provider, str):
            auth_method = AUDIT_AUTH_METHODS.get(provider)
        reason = summary.get("reason")
        if audit.result == "FAILURE" and isinstance(reason, str):
            code = reason.upper()
            if code in AUDIT_LOGIN_REASONS:
                reason_code = code
    elif audit.action in {"ACCESS_DENIED", "ACCESS_UNAVAILABLE"}:
        reason = summary.get("reason")
        if isinstance(reason, str) and reason in DENIAL_REASONS:
            reason_code = reason
    elif audit.action == "LEASE_ACQUIRE_FAILED" and audit.object_type == "REMOTE_ENVIRONMENT":
        acquisition_code = summary.get("error_code")
        if isinstance(acquisition_code, str) and acquisition_code in ACQUISITION_ERROR_MESSAGES:
            reason_code = acquisition_code
    elif (
        audit.action == "FILE_TRANSFER_AUDIT_EXPORTED"
        and audit.object_type == "FILE_TRANSFER_AUDIT"
        and audit.result == "FAILURE"
    ):
        export_code = summary.get("reason_code")
        if isinstance(export_code, str) and export_code in (
            "AUDIT_EXPORT_TIME_RANGE",
            "AUDIT_EXPORT_TOO_MANY_ROWS",
        ):
            reason_code = export_code
    elif AUDIT_FIELD_ACTIONS.get(audit.action) == audit.object_type:
        fields = summary.get("fields")
        if audit.action == "USER_UPDATED" and audit.object_type == "USER":
            reason = summary.get("reason")
            fields = reason.split(",") if isinstance(reason, str) else None
        if isinstance(fields, list):
            allowed_fields = AUDIT_CHANGE_FIELDS[audit.object_type]
            detail_fields = sorted(
                {field for field in fields if isinstance(field, str) and field in allowed_fields}
            )
    return auth_method, reason_code, detail_fields


def _audit_uuid(value: object) -> UUID | None:
    if not isinstance(value, str) or len(value) != 36:
        return None
    try:
        parsed = UUID(value)
    except ValueError:
        return None
    return parsed if str(parsed) == value else None


def _audit_utc(value: object) -> datetime | None:
    if not isinstance(value, str) or len(value) not in (20, 27) or not value.endswith("Z"):
        return None
    try:
        parsed = datetime.fromisoformat(value[:-1])
    except ValueError:
        return None
    if parsed.tzinfo is not None or parsed.year < 1000 or parsed.isoformat() + "Z" != value:
        return None
    return parsed


def _rule_audit_change(audit: AuditLog) -> GrantRuleAuditChange | None:
    if audit.object_type != "HOSPITAL_GRANT_RULE" or audit.action not in {
        "HOSPITAL_GRANT_RULE_CREATED",
        "HOSPITAL_GRANT_RULE_UPDATED",
    }:
        return None
    summary = audit.change_summary
    if (
        not isinstance(summary, dict)
        or not audit.object_id
        or _audit_uuid(summary.get("rule_id")) != audit.object_id
    ):
        return None
    try:
        change = GrantRuleAuditChange.model_validate(summary)
    except ValueError:
        return None
    return change


def _access_audit_change(audit: AuditLog) -> AccessAuditChange | None:
    summary = audit.change_summary
    if not isinstance(summary, dict) or audit.object_id is None:
        return None
    if (
        audit.object_type == "HOSPITAL_ACCESS_GRANT"
        and audit.action == "HOSPITAL_ACCESS_GRANT_TRANSFERRED"
    ):
        hospital = _audit_uuid(summary.get("hospital_id"))
        source = _audit_uuid(summary.get("source_grant_id"))
        target = _audit_uuid(summary.get("target_grant_id"))
        if hospital is None or source != audit.object_id or target is None:
            return None
        from_user, from_group = (
            _audit_uuid(summary.get("from_user_id")),
            _audit_uuid(summary.get("from_group_id")),
        )
        to_user, to_group = (
            _audit_uuid(summary.get("to_user_id")),
            _audit_uuid(summary.get("to_group_id")),
        )
        if (from_user is None) == (from_group is None) or (to_user is None) == (to_group is None):
            return None
        return AccessAuditTransfer(
            hospital_id=hospital,
            source_grant_id=source,
            target_grant_id=target,
            from_user_id=from_user,
            from_group_id=from_group,
            to_user_id=to_user,
            to_group_id=to_group,
        )
    if audit.object_type == "ACCESS_GROUP":
        if audit.action == "ACCESS_GROUP_CREATED":
            enabled = summary.get("enabled_after")
            return AccessAuditChange(
                group_id=audit.object_id,
                enabled_after=enabled if isinstance(enabled, bool) else None,
            )
        if audit.action == "ACCESS_GROUP_UPDATED":
            before, after = summary.get("enabled_before"), summary.get("enabled_after")
            if isinstance(before, bool) and isinstance(after, bool) and before != after:
                return AccessAuditChange(
                    group_id=audit.object_id, enabled_before=before, enabled_after=after
                )
            return AccessAuditChange(group_id=audit.object_id)
        if audit.action in ("ACCESS_GROUP_MEMBER_ADDED", "ACCESS_GROUP_MEMBER_REMOVED"):
            return AccessAuditChange(
                group_id=audit.object_id, user_id=_audit_uuid(summary.get("user_id"))
            )
    if audit.object_type == "HOSPITAL_ACCESS_GRANT" and audit.action in (
        "HOSPITAL_ACCESS_GRANT_CREATED",
        "HOSPITAL_ACCESS_GRANT_REVOKED",
        "HOSPITAL_ACCESS_GRANT_RESCHEDULED",
    ):
        user = _audit_uuid(summary.get("user_id"))
        group = _audit_uuid(summary.get("group_id"))
        hospital = _audit_uuid(summary.get("hospital_id"))
        if hospital is None or (user is None) == (group is None):
            return None
        start, end = _audit_utc(summary.get("starts_at")), _audit_utc(summary.get("expires_at"))
        if audit.action == "HOSPITAL_ACCESS_GRANT_RESCHEDULED":
            before_start = _audit_utc(summary.get("before_starts_at"))
            before_end = _audit_utc(summary.get("before_expires_at"))
            fields = {
                "starts_at": start,
                "expires_at": end,
                "before_starts_at": before_start,
                "before_expires_at": before_end,
            }
            if any(
                key not in summary or (summary[key] is not None and value is None)
                for key, value in fields.items()
            ):
                return None
            if (start is not None and end is not None and end <= start) or (
                before_start is not None and before_end is not None and before_end <= before_start
            ):
                return None
            return AccessAuditReschedule(
                user_id=user,
                group_id=group,
                hospital_id=hospital,
                starts_at=start,
                expires_at=end,
                before_starts_at=before_start,
                before_expires_at=before_end,
            )
        if start is not None and end is not None and end <= start:
            start, end = None, None
        return AccessAuditChange(
            user_id=user, group_id=group, hospital_id=hospital, starts_at=start, expires_at=end
        )
    return None


class AuditSearch(SearchPage):
    category: AuditCategory | None = None
    actor_user_id: UUID | None = None
    action: str | None = Field(None, max_length=128)
    result: str | None = Field(None, max_length=32)
    object_type: str | None = Field(None, max_length=128)
    object_id: UUID | None = None
    occurred_from: datetime | None = None
    occurred_to: datetime | None = None
    keyword: str | None = Field(None, max_length=320)
    sort: Literal["newest", "oldest"] = "newest"


@router.post("/audit-logs/search", dependencies=[Depends(body_only)])
def search_audit_logs(
    session: DBSession, _admin: AdminUser, response: Response, filters: AuditSearch
) -> AdminAuditLogListResponse:
    return _query_audit_logs(session, response, **filters.model_dump())


@router.get("/audit-logs", response_model=AdminAuditLogListResponse)
def list_audit_logs(
    session: DBSession,
    _admin: AdminUser,
    response: Response,
    actor_user_id: UUID | None = None,
    action: Annotated[str | None, Query(max_length=128)] = None,
    result: Annotated[str | None, Query(max_length=32)] = None,
    object_type: Annotated[str | None, Query(max_length=128)] = None,
    object_id: UUID | None = None,
    occurred_from: datetime | None = None,
    occurred_to: datetime | None = None,
    offset: int = Query(default=0, ge=0, le=100_000),
    limit: int = Query(default=50, ge=1, le=100),
    category: AuditCategory | None = None,
) -> AdminAuditLogListResponse:
    return _query_audit_logs(
        session, response, actor_user_id=actor_user_id, action=action, result=result,
        object_type=object_type, object_id=object_id, occurred_from=occurred_from,
        occurred_to=occurred_to, offset=offset, limit=limit, category=category,
    )


def _query_audit_logs(
    session: Session, response: Response, *, actor_user_id: UUID | None, action: str | None,
    result: str | None, object_type: str | None, object_id: UUID | None,
    occurred_from: datetime | None, occurred_to: datetime | None,
    offset: int, limit: int, category: AuditCategory | None,
    keyword: str | None = None, sort: str = "newest",
) -> AdminAuditLogListResponse:
    response.headers["Cache-Control"] = "no-store"
    conditions: list[ColumnElement[bool]] = []
    if category is not None:
        conditions.append(AuditLog.action.in_(AUDIT_CATEGORY_ACTIONS[category]))
    if actor_user_id is not None:
        conditions.append(AuditLog.actor_user_id == actor_user_id)
    if action is not None:
        conditions.append(AuditLog.action == action)
    if result is not None:
        conditions.append(AuditLog.result == result)
    if object_type is not None:
        conditions.append(AuditLog.object_type == object_type)
    if object_id is not None:
        conditions.append(AuditLog.object_id == object_id)
    if occurred_from is not None:
        conditions.append(AuditLog.occurred_at >= _utc_query_time(occurred_from))
    if occurred_to is not None:
        conditions.append(AuditLog.occurred_at < _utc_query_time(occurred_to))
    target_user = aliased(User)
    target_name = func.coalesce(
        target_user.name, RemoteEnvironment.name, WorkspaceInstance.vm_name,
        WorkspacePool.name, Hospital.name, AccessGroup.name, HospitalGrantRule.name,
    )
    statement = (
        select(AuditLog, User.name, target_name)
        .select_from(AuditLog)
        .outerjoin(User, User.id == AuditLog.actor_user_id)
        .outerjoin(
            target_user, and_(AuditLog.object_type == "USER", AuditLog.object_id == target_user.id)
        )
        .outerjoin(
            RemoteEnvironment,
            and_(
                AuditLog.object_type == "REMOTE_ENVIRONMENT",
                AuditLog.object_id == RemoteEnvironment.id,
            ),
        )
        .outerjoin(
            WorkspaceInstance,
            and_(
                AuditLog.object_type == "WORKSPACE_INSTANCE",
                AuditLog.object_id == WorkspaceInstance.id,
            ),
        )
        .outerjoin(
            WorkspacePool,
            and_(AuditLog.object_type == "WORKSPACE_POOL", AuditLog.object_id == WorkspacePool.id),
        )
        .outerjoin(
            Hospital, and_(AuditLog.object_type == "HOSPITAL", AuditLog.object_id == Hospital.id)
        )
        .outerjoin(
            AccessGroup,
            and_(AuditLog.object_type == "ACCESS_GROUP", AuditLog.object_id == AccessGroup.id),
        )
        .outerjoin(
            HospitalGrantRule,
            and_(AuditLog.object_type == "HOSPITAL_GRANT_RULE",
                 AuditLog.object_id == HospitalGrantRule.id),
        )
    )
    if text := (keyword or "").strip():
        # Search only approved display fields and account names. Never search raw audit JSON.
        conditions.append(or_(
            lease_search.user_match(text),
            target_name.icontains(text, autoescape=True),
            AuditLog.action.icontains(text, autoescape=True),
            AuditLog.object_type.icontains(text, autoescape=True),
        ))
    if conditions:
        statement = statement.where(and_(*conditions))
    # All joins are to primary keys. Aggregate the same filtered statement before
    # pagination, including when a stale page is empty.
    result_counts = {
        result_code: count for result_code, count in session.execute(
            statement.with_only_columns(AuditLog.result, func.count()).group_by(AuditLog.result)
        )
    }
    order = (
        (AuditLog.occurred_at.asc(), AuditLog.id.asc())
        if sort == "oldest" else (AuditLog.occurred_at.desc(), AuditLog.id.desc())
    )
    rows = session.execute(
        statement.order_by(*order)
        .offset(offset)
        .limit(limit)
    ).all()
    items = []
    for audit, actor_name, object_name in rows:
        auth_method, reason_code, detail_fields = _audit_log_details(audit)
        reference = (
            audit.change_summary.get("login_ref")
            if audit.action == "AUTH_LOGIN" and audit.result == "FAILURE"
            and isinstance(audit.change_summary, dict) else None
        )
        items.append(
            AdminAuditLogResponse(
                id=audit.id,
                actor_user_id=audit.actor_user_id,
                actor_name=actor_name,
                action=audit.action,
                object_type=audit.object_type,
                object_id=audit.object_id,
                result=audit.result,
                occurred_at=audit.occurred_at,
                object_name=object_name,
                auth_method=auth_method,
                login_ref=(
                    reference if isinstance(reference, str)
                    and re.fullmatch(r"[a-f0-9]{24}", reference) else None
                ),
                reason_code=reason_code,
                detail_fields=detail_fields,
                access_change=_access_audit_change(audit),
                rule_change=_rule_audit_change(audit),
                access_operation_id=(
                    _audit_uuid(audit.change_summary.get("operation_id"))
                    if audit.object_type in {"HOSPITAL_ACCESS_GRANT", "HOSPITAL_GRANT_RULE"}
                    and isinstance(audit.change_summary, dict)
                    else None
                ),
            )
        )
    return AdminAuditLogListResponse(
        items=items, offset=offset, limit=limit,
        total=sum(result_counts.values()), result_counts=result_counts,
    )


class LeaseSearchBase(SearchPage):
    hospital_id: UUID | None = None
    hospital_name: SearchName | None = None
    remote_environment_id: UUID | None = None
    environment_name: SearchName | None = None
    user_id: UUID | None = None


class LeaseOptionsSearch(LeaseSearchBase):
    kind: lease_search.FieldName
    scope: LeaseScope
    q: str = Field("", max_length=320)
    limit: int = Field(20, ge=1, le=50)


class LeaseSearch(LeaseSearchBase):
    scope: LeaseScope | None = None
    lease_id: UUID | None = None
    status: WorkspaceLeaseStatus | None = None
    user_name: str | None = Field(None, max_length=320)
    asset: SearchName | None = None
    workspace_instance_id: UUID | None = None
    started_from: datetime | None = None
    started_to: datetime | None = None
    current_only: bool = False
    occupied_on: date | None = None
    sort: Literal["due_asc", "due_desc"] | None = None


@router.post("/workspace-lease-options/search", dependencies=[Depends(body_only)])
def search_lease_options(
    session: DBSession, admin: AdminUser, filters: LeaseOptionsSearch
) -> LeaseOptions:
    return lease_options(session, admin, **filters.model_dump())


@router.post("/workspace-leases/search", dependencies=[Depends(body_only)])
def search_workspace_leases(
    session: DBSession, admin: AdminUser, settings: SettingsDependency, filters: LeaseSearch
) -> AdminWorkspaceLeaseListResponse:
    return list_workspace_leases(session, admin, settings, **filters.model_dump())


__all__ = ["router"]
