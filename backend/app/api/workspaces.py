"""Safe workspace-instance and lease APIs for P2-001."""

from __future__ import annotations

import secrets
from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from pydantic import AwareDatetime, ConfigDict, Field, TypeAdapter, field_validator, model_validator
from sqlalchemy import String, and_, cast, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.api.asset_network import NetworkView
from app.api.asset_network import view as network_view
from app.api.asset_operations import router as asset_operations_router
from app.api.auth import get_current_user, get_invitation_auth, require_admin
from app.api.dependencies import get_db
from app.api.errors import AppError
from app.api.private_search import PrivateFilters, body_only
from app.api.schema import ApiFreshness, ApiModel, api_freshness
from app.api.security_audit import source_ip as _source_ip
from app.api.sync import hospital_detail_visibility
from app.api.text_input import FreeText, SingleLine, check_text
from app.auth.hospital_access import (
    hospital_access_enforced,
    hospital_scope_filter,
    require_lease_hospital_access,
)
from app.collaboration.service import open_collaboration
from app.db.models import (
    AuditLog,
    AuthSession,
    FileTransferSetting,
    GuacamoleLaunchIntentStatus,
    Hospital,
    ProxmoxStatus,
    RemoteEnvironment,
    RemoteEnvironmentAsset,
    RemoteSession,
    User,
    UserRole,
    WorkspaceCollaboration,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
    WorkspacePool,
    WorkspaceReuseStatus,
    utcnow,
)
from app.guacamole import (
    GuacamoleProvider,
    HttpGuacamoleGatewayProvider,
    UnavailableGuacamoleProvider,
)
from app.guacamole.service import (
    GuacamoleAuthorizationResult,
    GuacamoleDisconnectResult,
    GuacamoleLaunchResult,
    authorize_launch_claim,
    commit_launch_claim,
    launch_lease,
    record_connect_event,
    record_disconnect_event,
    resolve_transfer_launch_context,
)
from app.proxmox.provider import ProxmoxProvider
from app.proxmox.service import invalidate_observation_binding, refresh_workspace_instance
from app.workspaces import bindings
from app.workspaces.asset_overview import AssetActivity, asset_activity
from app.workspaces.asset_overview import linked_environments as _linked_environments
from app.workspaces.assets import (
    GENERATED_ASSET_GROUP_SUFFIX,
    WINDOWS_ASSET_INVENTORY_KEY,
    WINDOWS_ASSET_INVENTORY_NAME,
    WINDOWS_ASSET_INVENTORY_POOL_ID,
    ensure_windows_asset_inventory,
)
from app.workspaces.file_transfer import (
    DRIVE_NAME,
    GLOBAL_SETTING_ID,
    MAX_TRANSFER_STATE_VERSION,
    derive_policy_label,
    policy_path_for_lease,
)
from app.workspaces.network import AssetNetwork
from app.workspaces.network_wait import progress as network_progress
from app.workspaces.onboarding import assert_new_activity_allowed
from app.workspaces.resource_evaluator import instance_has_active_facts
from app.workspaces.service import (
    acquire_lease_with_on_demand_refresh,
    disconnect_lease,
    release_lease,
    renew_lease,
    verify_workspace_reuse,
)

router = APIRouter(prefix="/api/v1", tags=["workspaces"])
router.include_router(asset_operations_router)
DBSession = Annotated[Session, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]
DesktopAuth = Annotated[tuple[AuthSession, User], Depends(get_invitation_auth)]
AdminUser = Annotated[User, Depends(require_admin)]


def get_proxmox_provider() -> ProxmoxProvider:
    """Build the configured read-only provider for an administrator refresh."""

    from app.core.config import get_settings
    from app.proxmox.provider import HttpProxmoxProvider

    return HttpProxmoxProvider(get_settings())


ProxmoxProviderDependency = Annotated[ProxmoxProvider, Depends(get_proxmox_provider)]


def get_guacamole_provider() -> GuacamoleProvider:
    """Build the controlled gateway provider, or remain fail-closed."""

    from app.core.config import get_settings

    settings = get_settings()
    if (
        settings.guacamole_gateway_url is not None
        and settings.guacamole_gateway_key is not None
        and settings.guacamole_control_key is not None
        and settings.guacamole_event_key is not None
    ):
        return HttpGuacamoleGatewayProvider(settings)
    return UnavailableGuacamoleProvider()


GuacamoleProviderDependency = Annotated[GuacamoleProvider, Depends(get_guacamole_provider)]
ADMIN_MANAGEABLE_INSTANCE_STATUSES = {
    WorkspaceInstanceStatus.PROVISIONING,
    WorkspaceInstanceStatus.AVAILABLE,
    WorkspaceInstanceStatus.MAINTENANCE,
    WorkspaceInstanceStatus.OFFLINE,
    WorkspaceInstanceStatus.ERROR,
}

# These are the lifecycle states that still represent a user-visible current
# session.  Keep the filter in the API layer so totals and pages are computed
# from the same predicate instead of filtering a fetched page in the browser.
CURRENT_LEASE_STATUSES = (
    WorkspaceLeaseStatus.LEASED,
    WorkspaceLeaseStatus.IN_USE,
    WorkspaceLeaseStatus.DISCONNECTED,
    WorkspaceLeaseStatus.RELEASING,
)
HISTORY_LEASE_STATUSES = tuple(
    status for status in WorkspaceLeaseStatus if status not in CURRENT_LEASE_STATUSES
)
KNOWN_LEASE_STATUSES = tuple(WorkspaceLeaseStatus)
KNOWN_LEASE_STATUS_VALUES = frozenset(status.value for status in WorkspaceLeaseStatus)
MYSQL_DATETIME_MIN_DATE = date(1000, 1, 1)

DesktopExitState = Literal[
    "active",
    "ending",
    "expired",
    "released",
    "force_released",
    "collaboration_ended",
    "collaboration_ended_reconnectable",
    "reconnectable",
]
DESKTOP_TERMINAL_LEASE_STATES: dict[WorkspaceLeaseStatus, DesktopExitState] = {
    WorkspaceLeaseStatus.EXPIRED: "expired",
    WorkspaceLeaseStatus.RELEASED: "released",
    WorkspaceLeaseStatus.FORCE_RELEASED: "force_released",
}


class DesktopLeaseExpiry(ApiModel):
    server_time: datetime
    expected_end_at: datetime
    can_renew: bool


class DesktopExitResponse(ApiModel):
    state: DesktopExitState
    lease_expiry: DesktopLeaseExpiry | None = None


def _utc_day_start(day: date) -> datetime:
    """Return a naive UTC boundary for the MySQL DATETIME lease columns."""

    return datetime.combine(day, time.min)


def _utc_day_end(day: date) -> datetime:
    """Return the inclusive naive UTC end for a date filter."""

    return datetime.combine(day, time.max)


def _normalize_optional_config(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    normalized = check_text(value).strip()
    return normalized or None


class WorkspaceInstanceResponse(ApiModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    pool_id: UUID | None
    dedicated_environment_id: UUID | None
    assignment_type: Literal["POOL", "DEDICATED"]
    vm_name: str
    status: WorkspaceInstanceStatus
    reuse_status: WorkspaceReuseStatus
    reuse_verified_at: datetime | None
    last_heartbeat_at: datetime | None
    compatibility_configured: bool
    proxmox_configured: bool
    vm_ip_configured: bool
    guacamole_configured: bool
    proxmox_status: ProxmoxStatus | None
    proxmox_status_reason: str | None
    proxmox_last_synced_at: datetime | None
    proxmox_last_error_at: datetime | None
    proxmox_last_error_code: str | None
    freshness: ApiFreshness


class WorkspaceInstanceAdminResponse(WorkspaceInstanceResponse):
    """Administrator-only instance details with the existing stored values."""

    model_config = ConfigDict(extra="forbid")

    workspace_instance_id: UUID
    network: NetworkView | None = None
    collaboration_enabled: bool = Field(json_schema_extra={"deprecated": True})
    vm_power_enabled: bool
    vm_power_revision: int
    proxmox_node: str
    proxmox_vm_id: int
    vm_ip: str | None
    guacamole_connection_id: str | None
    compatibility_key: str | None
    compatibility_marker: Literal["MATCHED", "MISMATCHED", "UNCONFIGURED"]
    asset_is_unassigned: bool = False
    linked_environment_ids: list[UUID] = Field(default_factory=list)


class WorkspacePoolResponse(ApiModel):
    id: UUID
    name: str
    pool_type: Literal["SHARED"]
    enabled: bool
    compatibility_configured: bool
    pool_config_version: str
    member_count: int
    ready_member_count: int


class WorkspacePoolListResponse(ApiModel):
    items: list[WorkspacePoolResponse]
    freshness: ApiFreshness


class WorkspaceInstanceListResponse(ApiModel):
    items: list[WorkspaceInstanceResponse]
    freshness: ApiFreshness


class WindowsAssetResponse(WorkspaceInstanceAdminResponse):
    activity: AssetActivity


class WindowsAssetInventoryResponse(ApiModel):
    items: list[WindowsAssetResponse]
    inventory_pool_id: UUID


class WorkspaceInstanceAdminListResponse(ApiModel):
    items: list[WorkspaceInstanceAdminResponse]
    freshness: ApiFreshness


class WorkspacePoolCreate(ApiModel):
    model_config = ConfigDict(extra="forbid")

    name: SingleLine = Field(min_length=1, max_length=255)
    pool_type: Literal["SHARED"] = "SHARED"
    compatibility_key: SingleLine | None = Field(default=None, min_length=1, max_length=255)
    enabled: bool = False

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("name must not be blank")
        return value

    @field_validator("compatibility_key")
    @classmethod
    def normalize_compatibility_key(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("compatibility_key must not be blank")
        return value


class WorkspacePoolPatch(ApiModel):
    model_config = ConfigDict(extra="forbid")

    name: SingleLine | None = Field(default=None, min_length=1, max_length=255)
    compatibility_key: SingleLine | None = Field(default=None, max_length=255)
    enabled: bool | None = None
    fill_missing_compatibility: bool = False

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("name must not be blank")
        return value

    @field_validator("compatibility_key", mode="before")
    @classmethod
    def preserve_blank_compatibility_key(cls, value: Any) -> Any:
        return _normalize_optional_config(value)

    @model_validator(mode="after")
    def validate_fill_missing_compatibility(self) -> WorkspacePoolPatch:
        if self.fill_missing_compatibility:
            if self.compatibility_key is None:
                raise ValueError(
                    "compatibility_key is required when fill_missing_compatibility is true"
                )
            if self.model_fields_set - {"compatibility_key", "fill_missing_compatibility"}:
                raise ValueError("fill_missing_compatibility only accepts compatibility_key")
        return self


class WorkspaceReuseVerificationRequest(ApiModel):
    model_config = ConfigDict(extra="forbid")

    idempotency_key: SingleLine = Field(min_length=1, max_length=128)
    confirmed: bool = False

    @field_validator("idempotency_key")
    @classmethod
    def normalize_idempotency_key(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("idempotency_key must not be blank")
        return value

    @model_validator(mode="after")
    def require_confirmation(self) -> WorkspaceReuseVerificationRequest:
        if not self.confirmed:
            raise ValueError("confirmed must be true for reuse verification")
        return self


class WorkspaceInstanceCreate(ApiModel):
    model_config = ConfigDict(extra="forbid")

    vm_power_enabled: bool = Field(default=True, strict=True)
    pool_id: UUID | None = None
    dedicated_environment_id: UUID | None = None
    proxmox_node: SingleLine = Field(min_length=1, max_length=128)
    proxmox_vm_id: int = Field(ge=0)
    vm_name: SingleLine | None = Field(default=None, min_length=1, max_length=255)
    compatibility_key: SingleLine | None = Field(default=None, max_length=255)
    pool_config_version: str | None = Field(default=None, min_length=64, max_length=64)
    vm_ip: SingleLine | None = Field(default=None, max_length=45)
    guacamole_connection_id: SingleLine = Field(min_length=1, max_length=255)
    pve_selection_marker: str = Field(pattern=r"^[0-9a-f]{64}$")
    rdp_source_version_marker: UUID
    status: WorkspaceInstanceStatus = WorkspaceInstanceStatus.MAINTENANCE

    @model_validator(mode="after")
    def validate_assignment(self) -> WorkspaceInstanceCreate:
        if (self.pool_id is None) == (self.dedicated_environment_id is None):
            raise ValueError("exactly one of pool_id or dedicated_environment_id is required")
        if self.status not in ADMIN_MANAGEABLE_INSTANCE_STATUSES:
            raise ValueError("runtime lease states are not administrator-maintainable")
        if self.status != WorkspaceInstanceStatus.MAINTENANCE:
            raise ValueError("new registrations must remain in maintenance")
        return self


class RegistrationVmResponse(ApiModel):
    node: str
    vm_id: int
    name: str
    status: str
    selection_marker: str


class RegistrationVmListResponse(ApiModel):
    availability: str
    reason: str | None
    snapshot_at: datetime
    total: int
    offset: int
    limit: int
    items: list[RegistrationVmResponse]


class RegistrationRdpOptionResponse(ApiModel):
    connection_id: str
    display_label: str
    protocol: Literal["rdp"]
    compatibility_marker: str
    source_version_marker: str


class RegistrationRdpOptionsResponse(ApiModel):
    availability: str
    reason: str | None
    source_version_marker: str | None
    items: list[RegistrationRdpOptionResponse]
    asset_resolution: Literal["REGISTERED", "USE_APPROVED", "NEW_CONNECTION", "BLOCKED"]
    asset_resolution_reason: str | None
    registered_instance_id: UUID | None


class WorkspaceInstancePatch(ApiModel):
    model_config = ConfigDict(extra="forbid")

    vm_power_enabled: bool | None = Field(default=None, strict=True)
    vm_power_revision: int | None = Field(default=None, ge=0, strict=True)
    pool_id: UUID | None = None
    dedicated_environment_id: UUID | None = None
    proxmox_node: SingleLine | None = Field(default=None, min_length=1, max_length=128)
    proxmox_vm_id: int | None = Field(default=None, ge=0)
    vm_name: SingleLine | None = Field(default=None, min_length=1, max_length=255)
    compatibility_key: SingleLine | None = Field(default=None, max_length=255)
    vm_ip: SingleLine | None = Field(default=None, max_length=45)
    guacamole_connection_id: SingleLine | None = Field(default=None, max_length=255)
    status: WorkspaceInstanceStatus | None = None
    # Old clients can still send the former flag. It has no effect.
    collaboration_enabled: bool | None = Field(default=None, json_schema_extra={"deprecated": True})

    @field_validator("compatibility_key", "vm_ip", "guacamole_connection_id", mode="before")
    @classmethod
    def preserve_blank_protected_config(cls, value: Any) -> Any:
        return _normalize_optional_config(value)

    @model_validator(mode="after")
    def validate_status(self) -> WorkspaceInstancePatch:
        if "vm_power_revision" in self.model_fields_set and self.vm_power_enabled is None:
            raise ValueError("vm_power_revision requires vm_power_enabled")
        if "status" in self.model_fields_set and self.status is None:
            raise ValueError("status cannot be null")
        required_fields = {
            "proxmox_node", "proxmox_vm_id", "vm_name", "collaboration_enabled",
            "vm_power_enabled", "vm_power_revision",
        }
        null_required_fields = {
            field
            for field in required_fields & self.model_fields_set
            if getattr(self, field) is None
        }
        if null_required_fields:
            raise ValueError(
                "required workspace instance fields cannot be null: "
                + ", ".join(sorted(null_required_fields))
            )
        return self


class WorkspaceRebindRequest(ApiModel):
    model_config = ConfigDict(extra="forbid")

    idempotency_key: SingleLine = Field(min_length=1, max_length=128)
    expected_binding_marker: str = Field(pattern=r"^[0-9a-f]{64}$")
    rdp_source_version_marker: UUID
    pve_selection_marker: str = Field(pattern=r"^[0-9a-f]{64}$")
    proxmox_node: SingleLine = Field(min_length=1, max_length=128)
    proxmox_vm_id: int = Field(ge=0)
    guacamole_connection_id: SingleLine = Field(min_length=1, max_length=255)

    @field_validator("idempotency_key")
    @classmethod
    def normalize_key(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("idempotency_key must not be blank")
        return value.strip()


class WorkspaceBindingResponse(ApiModel):
    model_config = ConfigDict(extra="forbid")

    proxmox_node: str
    proxmox_vm_id: int
    guacamole_connection_id: str | None
    pool_id: UUID | None
    dedicated_environment_id: UUID | None
    compatibility_key: str | None
    vm_name: str
    registration_source_marker: str | None
    observation_binding_revision: int


class WorkspaceBindingRecordResponse(ApiModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    actor_user_id: UUID | None
    actor_name: str | None
    occurred_at: datetime
    reason: Literal["RESOURCE_REPLACEMENT"]
    before: WorkspaceBindingResponse
    after: WorkspaceBindingResponse


class WorkspaceRebindResponse(ApiModel):
    current: WorkspaceInstanceAdminResponse
    record: WorkspaceBindingRecordResponse
    idempotent_replay: bool


class WorkspaceRebindOptionResponse(ApiModel):
    model_config = ConfigDict(extra="forbid")

    proxmox_node: str
    proxmox_vm_id: int
    vm_name: str
    guacamole_connection_id: str
    pve_selection_marker: str


class WorkspaceRebindOptionsResponse(ApiModel):
    current: WorkspaceInstanceAdminResponse
    expected_binding_marker: str | None
    source_version_marker: str | None
    availability: Literal["AVAILABLE", "UNAVAILABLE"]
    reason: str | None
    items: list[WorkspaceRebindOptionResponse]
    offset: int
    limit: int
    total: int


class WorkspaceBindingHistoryResponse(ApiModel):
    items: list[WorkspaceBindingRecordResponse]
    offset: int
    limit: int
    total: int


class _LeaseDurationRequest(ApiModel):
    model_config = ConfigDict(extra="forbid")

    duration_minutes: int | None = Field(default=None, ge=1, le=2880)

    @field_validator("duration_minutes")
    @classmethod
    def validate_duration_when_supplied(cls, value: int | None) -> int:
        if value is None:
            raise ValueError("duration_minutes must be a number when supplied")
        return value


class LeaseAcquireRequest(_LeaseDurationRequest):
    idempotency_key: SingleLine = Field(min_length=1, max_length=128)
    reason: FreeText = Field(min_length=1, max_length=500)
    ticket_no: SingleLine | None = Field(default=None, max_length=128)

    @field_validator("idempotency_key")
    @classmethod
    def normalize_idempotency_key(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("idempotency_key must not be blank")
        return value

    @field_validator("reason")
    @classmethod
    def normalize_reason(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("reason must not be blank")
        return value


class LeaseRenewRequest(_LeaseDurationRequest):
    idempotency_key: SingleLine = Field(min_length=1, max_length=128)
    expected_end_at: datetime | None = None

    @field_validator("idempotency_key")
    @classmethod
    def normalize_idempotency_key(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("idempotency_key must not be blank")
        return value


class LeaseDisconnectRequest(ApiModel):
    model_config = ConfigDict(extra="forbid")

    idempotency_key: SingleLine = Field(min_length=1, max_length=128)

    @field_validator("idempotency_key")
    @classmethod
    def normalize_idempotency_key(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("idempotency_key must not be blank")
        return value


class ForceReleaseRequest(ApiModel):
    model_config = ConfigDict(extra="forbid")

    reason: FreeText = Field(min_length=1, max_length=500)
    confirmed: bool = False

    @field_validator("reason")
    @classmethod
    def normalize_reason(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("reason must not be blank")
        return value

    @model_validator(mode="after")
    def require_confirmation(self) -> ForceReleaseRequest:
        if not self.confirmed:
            raise ValueError("confirmed must be true for force release")
        return self


class WorkspaceLeaseResponse(ApiModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    workspace_instance_id: UUID | None
    remote_environment_id: UUID | None
    user_id: UUID
    hospital_access_revoked: bool = False
    collaboration_available: bool = False
    # Read-only status projection. Persistence remains constrained to the
    # WorkspaceLeaseStatus enum, but a legacy/imported value must still be
    # visible as a diagnostic instead of taking down the whole list endpoint.
    status: str
    reason: str | None
    ticket_no: str | None
    started_at: datetime
    expected_end_at: datetime
    workspace_policy: WorkspacePolicy | None = None
    last_activity_at: datetime | None
    released_at: datetime | None
    release_reason: str | None
    disconnect_requested_at: datetime | None
    version: int
    # Display-only labels avoid a frontend N+1 lookup while keeping all
    # connection and credential details out of the response.
    hospital_name: str | None = None
    # Navigation identity accompanies only currently visible hospitals in leases/mine.
    hospital_id: UUID | None = None
    environment_name: str | None = None
    workspace_name: str | None = None
    workspace_name_scope: Literal["CURRENT_BUSINESS_NAME"] = "CURRENT_BUSINESS_NAME"
    binding_history_state: Literal["RECORDED", "UNKNOWN"] = "UNKNOWN"
    file_upload_enabled: bool = False
    file_download_enabled: bool = False
    file_transfer_label: str = "NO_FILE"
    file_transfer_available: bool = False
    file_transfer_reason_code: str | None = None
    # This is an opaque Guacamole declaration, never a host path.
    file_transfer_drive_path: str | None = None


class WorkspaceWakeResponse(ApiModel):
    request_id: UUID
    remote_environment_id: UUID
    state: Literal["STARTING", "CHECK_REQUIRED", "FAILED"]
    environment_name: str | None = None
    stage: Literal[
        "QUEUED", "RECLAIMING", "STARTING", "WAIT_RDP", "WAIT_AGENT", "WAIT_DHCP", "SWITCHING"
    ] | None = None
    network_reason: str | None = None
    switched: bool = False
    ahead: int = 0
    deadline_at: datetime | None = None
    reason: str | None = None
    cancellable: bool = False


class WorkspaceLeaseListResponse(ApiModel):
    items: list[WorkspaceLeaseResponse]
    offset: int
    limit: int
    total: int
    freshness: ApiFreshness
    wake_requests: list[WorkspaceWakeResponse] = Field(default_factory=list)


class GuacamoleLaunchResponse(ApiModel):
    lease_id: UUID
    workspace_instance_id: UUID
    launch_reference: str
    status: GuacamoleLaunchIntentStatus
    expires_at: datetime


class GuacamoleEventResponse(ApiModel):
    """Internal event acknowledgement; never returned by the user launch API."""

    lease_id: UUID
    workspace_instance_id: UUID
    remote_session_id: UUID
    launch_reference: str
    status: WorkspaceLeaseStatus
    expires_at: datetime
    replayed: bool = False
    accepted_release_generation: int | None = None
    current_release_generation: int | None = None


class GuacamoleDisconnectResponse(ApiModel):
    lease_id: UUID
    workspace_instance_id: UUID
    remote_session_id: UUID
    status: WorkspaceLeaseStatus
    disconnect_requested_at: datetime | None
    expires_at: datetime
    replayed: bool = False
    accepted_release_generation: int | None = None
    current_release_generation: int | None = None


class GuacamoleLaunchRequest(ApiModel):
    model_config = ConfigDict(extra="forbid")

    idempotency_key: SingleLine = Field(min_length=1, max_length=128)

    @field_validator("idempotency_key")
    @classmethod
    def normalize_idempotency_key(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("idempotency_key must not be blank")
        return value


class GuacamoleConnectEvent(ApiModel):
    model_config = ConfigDict(extra="forbid")

    lease_id: UUID
    connection_id: str = Field(min_length=1, max_length=255)
    launch_reference: str = Field(min_length=1, max_length=255)
    guacamole_session_id: str = Field(min_length=1, max_length=255)
    event_id: UUID | None = None
    event_type: Literal["CONNECT"] | None = None
    ticket_digest: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    browser_session_digest: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    canonicalization_version: str | None = None
    payload_sha256: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")

    @field_validator("lease_id", "event_id", mode="before")
    @classmethod
    def require_lower_uuid(cls, value: object) -> object:
        if value is None or isinstance(value, UUID):
            return value
        if not isinstance(value, str) or value != value.strip() or value != value.lower():
            raise ValueError("UUID must use canonical lowercase text")
        parsed = UUID(value)
        if str(parsed) != value:
            raise ValueError("UUID must use canonical lowercase text")
        return parsed

    @field_validator("connection_id", "launch_reference", "guacamole_session_id")
    @classmethod
    def require_identity_text(cls, value: str) -> str:
        if not value or any(ord(character) < 0x20 for character in value):
            raise ValueError("identity must be a non-empty printable string")
        if value[0] in " \t" or value[-1] in " \t":
            raise ValueError("identity must not have surrounding whitespace")
        return value


class GuacamoleDisconnectEvent(ApiModel):
    model_config = ConfigDict(extra="forbid")

    lease_id: UUID
    guacamole_session_id: str = Field(min_length=1, max_length=255)
    disconnect_reason: str | None = Field(default=None, max_length=64)
    event_id: UUID | None = None
    event_type: Literal["DISCONNECT"] | None = None
    connection_id: str | None = Field(default=None, min_length=1, max_length=255)
    launch_reference: str | None = Field(default=None, min_length=1, max_length=255)
    ticket_digest: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    browser_session_digest: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    canonicalization_version: str | None = None
    payload_sha256: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")

    @field_validator("lease_id", "event_id", mode="before")
    @classmethod
    def require_lower_uuid(cls, value: object) -> object:
        if value is None or isinstance(value, UUID):
            return value
        if not isinstance(value, str) or value != value.strip() or value != value.lower():
            raise ValueError("UUID must use canonical lowercase text")
        parsed = UUID(value)
        if str(parsed) != value:
            raise ValueError("UUID must use canonical lowercase text")
        return parsed

    @field_validator("connection_id", "launch_reference", "guacamole_session_id")
    @classmethod
    def require_identity_text(cls, value: str | None) -> str | None:
        if value is None:
            return value
        if not value or any(ord(character) < 0x20 for character in value):
            raise ValueError("identity must be a non-empty printable string")
        if value[0] in " \t" or value[-1] in " \t":
            raise ValueError("identity must not have surrounding whitespace")
        return value

    @field_validator("disconnect_reason")
    @classmethod
    def validate_disconnect_reason(cls, value: str | None) -> str | None:
        if value is not None:
            if not value or any(ord(character) < 0x20 for character in value):
                raise ValueError("disconnect_reason must be null or a printable string")
            if value[0] in " \t" or value[-1] in " \t":
                raise ValueError("disconnect_reason must not have surrounding whitespace")
        return value

    @model_validator(mode="before")
    @classmethod
    def require_explicit_reason_for_v1(cls, value: object) -> object:
        if (
            isinstance(value, dict)
            and value.get("event_id") is not None
            and "disconnect_reason" not in value
        ):
            raise ValueError("disconnect_reason must be explicitly null or a string")
        return value


class GuacamoleAuthorizeRequest(ApiModel):
    model_config = ConfigDict(extra="forbid")

    endpoint_contract: Literal["live-v1"] | None = None
    lease_id: UUID
    launch_reference: str = Field(min_length=1, max_length=255)
    redeem_attempt_id: UUID
    operation: str = Field(pattern="^(INITIAL_REDEEM|RECONNECT)$")


class GuacamoleAuthorizeResponse(ApiModel):
    authorization_id: UUID
    lease_id: UUID
    launch_reference: str
    operation: str
    lease_status: WorkspaceLeaseStatus
    expires_at: datetime
    # The launch expiry only bounds the one-time handoff.  Once CONNECTED,
    # Gateway must use the lease's independent lifecycle boundary.
    connected_expires_at: datetime
    claim_expires_at: datetime
    file_upload_enabled: bool
    file_download_enabled: bool
    file_transfer_label: str
    file_transfer_drive_name: str
    file_transfer_drive_path: str | None
    file_transfer_create_drive_path: bool
    file_transfer_kill_switch_enabled: bool

    @field_validator("file_transfer_drive_name")
    @classmethod
    def require_approved_drive_name(cls, value: str) -> str:
        if value != DRIVE_NAME:
            raise ValueError("file_transfer_drive_name is invalid")
        return value


class GuacamoleTransferPolicyRequest(ApiModel):
    model_config = ConfigDict(extra="forbid")

    lease_id: UUID
    launch_reference: str = Field(min_length=1, max_length=255)


class GuacamoleTransferPolicyResponse(ApiModel):
    model_config = ConfigDict(extra="forbid")

    file_upload_enabled: bool
    file_download_enabled: bool
    file_transfer_label: str
    file_transfer_drive_name: str
    file_transfer_drive_path: str | None
    file_transfer_create_drive_path: bool
    file_transfer_kill_switch_enabled: bool

    @field_validator("file_transfer_drive_name")
    @classmethod
    def require_approved_drive_name(cls, value: str) -> str:
        if value != DRIVE_NAME:
            raise ValueError("file_transfer_drive_name is invalid")
        return value


class GuacamoleTransferStatusResponse(ApiModel):
    """Versioned server-to-server transfer admission status."""

    model_config = ConfigDict(extra="forbid")

    contract_version: Literal["v1"] = "v1"
    scope: Literal["LEASE", "GLOBAL"]
    kill_switch_enabled: bool
    state_version: int = Field(ge=0, le=MAX_TRANSFER_STATE_VERSION)
    lease_transfer_allowed: bool
    lease_status: WorkspaceLeaseStatus
    reason_code: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[A-Z0-9][A-Z0-9_]{0,63}$",
    )
    observed_at: datetime


class GuacamoleCommitRequest(ApiModel):
    model_config = ConfigDict(extra="forbid")

    endpoint_contract: Literal["live-v1"] | None = None
    lease_id: UUID
    launch_reference: str = Field(min_length=1, max_length=255)
    browser_session_digest: str = Field(pattern="^[0-9a-f]{64}$")


class GuacamoleCommitResponse(ApiModel):
    authorization_id: UUID
    lease_id: UUID
    launch_reference: str
    status: str
    expires_at: datetime


def _instance_response(instance: WorkspaceInstance) -> WorkspaceInstanceResponse:
    return WorkspaceInstanceResponse(
        id=instance.id,
        pool_id=instance.pool_id,
        dedicated_environment_id=instance.dedicated_environment_id,
        assignment_type="POOL" if instance.pool_id is not None else "DEDICATED",
        vm_name=instance.vm_name,
        status=instance.status,
        reuse_status=instance.reuse_status,
        reuse_verified_at=instance.reuse_verified_at,
        last_heartbeat_at=instance.last_heartbeat_at,
        compatibility_configured=bool(instance.compatibility_key),
        proxmox_configured=bool(instance.proxmox_node and instance.proxmox_vm_id is not None),
        vm_ip_configured=bool(instance.vm_ip),
        guacamole_configured=bool(instance.guacamole_connection_id),
        proxmox_status=instance.proxmox_status,
        proxmox_status_reason=instance.proxmox_status_reason,
        proxmox_last_synced_at=instance.proxmox_last_synced_at,
        proxmox_last_error_at=instance.proxmox_last_error_at,
        proxmox_last_error_code=instance.proxmox_last_error_code,
        freshness=api_freshness(instance.updated_at),
    )


def _compatibility_marker(
    session: Session, instance: WorkspaceInstance
) -> Literal["MATCHED", "MISMATCHED", "UNCONFIGURED"]:
    if (
        instance.pool_id is None
        or not instance.compatibility_key
        or not instance.compatibility_key.strip()
    ):
        return "UNCONFIGURED"
    pool = session.get(WorkspacePool, instance.pool_id)
    if pool is None or not pool.compatibility_key or not pool.compatibility_key.strip():
        return "UNCONFIGURED"
    return "MATCHED" if instance.compatibility_key == pool.compatibility_key else "MISMATCHED"


def _modern_environment_ids(session: Session, asset_id: UUID) -> list[UUID]:
    # Assignment updates take the global fence before changing the relation.
    return list(
        session.scalars(
            select(RemoteEnvironmentAsset.remote_environment_id)
            .where(RemoteEnvironmentAsset.workspace_instance_id == asset_id)
            .order_by(RemoteEnvironmentAsset.remote_environment_id)
            .with_for_update(read=True)
        )
    )


def serialize_workspace_instance_admin(
    session: Session,
    instance: WorkspaceInstance,
    *,
    linked_environment_ids: list[UUID] | None = None,
    networks: dict[UUID, AssetNetwork] | None = None,
) -> WorkspaceInstanceAdminResponse:
    linked_ids = linked_environment_ids
    if linked_ids is None:
        linked_ids = _linked_environments(session, [instance.id]).get(instance.id, [])
    return WorkspaceInstanceAdminResponse(
        **_instance_response(instance).model_dump(),
        workspace_instance_id=instance.id,
        network=network_view(instance, networks.get(instance.id) if networks is not None
                             else session.get(AssetNetwork, instance.id)),
        collaboration_enabled=instance.collaboration_enabled,
        vm_power_enabled=instance.vm_power_enabled,
        vm_power_revision=instance.vm_power_revision,
        proxmox_node=instance.proxmox_node,
        proxmox_vm_id=instance.proxmox_vm_id,
        vm_ip=instance.vm_ip,
        guacamole_connection_id=instance.guacamole_connection_id,
        compatibility_key=instance.compatibility_key,
        compatibility_marker=_compatibility_marker(session, instance),
        asset_is_unassigned=not linked_ids,
        linked_environment_ids=linked_ids,
    )


def _pool_response(session: Session, pool: WorkspacePool) -> WorkspacePoolResponse:
    from app.workspaces.registration import pool_configuration_version

    member_count = session.scalar(
        select(func.count(WorkspaceInstance.id)).where(WorkspaceInstance.pool_id == pool.id)
    )
    ready_count = session.scalar(
        select(func.count(WorkspaceInstance.id)).where(
            WorkspaceInstance.pool_id == pool.id,
            WorkspaceInstance.reuse_status == WorkspaceReuseStatus.READY,
            WorkspaceInstance.status == WorkspaceInstanceStatus.AVAILABLE,
        )
    )
    return WorkspacePoolResponse(
        id=pool.id,
        name=pool.name,
        pool_type="SHARED",
        enabled=pool.enabled,
        compatibility_configured=bool(pool.compatibility_key and pool.compatibility_key.strip()),
        pool_config_version=pool_configuration_version(pool),
        member_count=int(member_count or 0),
        ready_member_count=int(ready_count or 0),
    )


def _safe_lease_status(value: object) -> str:
    normalized = value.value if isinstance(value, WorkspaceLeaseStatus) else value
    if isinstance(normalized, str) and normalized in KNOWN_LEASE_STATUS_VALUES:
        return normalized
    return "UNKNOWN"


def _lease_response(
    lease: WorkspaceLease,
    *,
    can_collaborate: bool = False,
    historical_binding: dict[str, Any] | None = None,
    navigation_hospital_ids: set[UUID] | None = None,
    hospital_access_revoked: bool = False,
) -> WorkspaceLeaseResponse:
    if hospital_access_revoked:
        # Retain the caller's lifecycle receipt and identifiers needed for
        # cleanup without disclosing the former hospital or workspace.
        return WorkspaceLeaseResponse(
            id=lease.id,
            user_id=lease.user_id,
            hospital_access_revoked=True,
            workspace_instance_id=None,
            remote_environment_id=None,
            status=_safe_lease_status(lease.status),
            reason=None,
            ticket_no=None,
            started_at=lease.started_at,
            expected_end_at=lease.expected_end_at,
            last_activity_at=lease.last_activity_at,
            released_at=lease.released_at,
            release_reason=None,
            disconnect_requested_at=lease.disconnect_requested_at,
            version=lease.version,
        )
    upload = bool(lease.file_upload_enabled)
    download = bool(lease.file_download_enabled)
    label = derive_policy_label(upload, download)
    values = WorkspaceLeaseResponse.model_validate(lease).model_dump(
        exclude={
            "hospital_id",
            "hospital_name",
            "environment_name",
            "workspace_name",
            "workspace_policy",
            "binding_history_state",
            "file_upload_enabled",
            "file_download_enabled",
            "file_transfer_label",
            "file_transfer_available",
            "file_transfer_reason_code",
            "file_transfer_drive_path",
            "collaboration_available",
        }
    )
    values["status"] = _safe_lease_status(getattr(lease, "status", None))
    hospital = lease.remote_environment.hospital if lease.remote_environment is not None else None
    return WorkspaceLeaseResponse(
        **values,
        collaboration_available=can_collaborate,
        binding_history_state="RECORDED" if historical_binding else "UNKNOWN",
        hospital_name=hospital.name if hospital is not None else None,
        hospital_id=(
            hospital.id
            if hospital is not None
            and navigation_hospital_ids is not None
            and hospital.id in navigation_hospital_ids
            else None
        ),
        environment_name=(
            lease.remote_environment.name if lease.remote_environment is not None else None
        ),
        workspace_name=(
            lease.workspace_instance.vm_name if lease.workspace_instance is not None else None
        ),
        workspace_policy=(
            lease.remote_environment.workspace_policy
            if lease.remote_environment is not None
            else None
        ),
        file_upload_enabled=upload,
        file_download_enabled=download,
        file_transfer_label=label,
        file_transfer_available=label != "NO_FILE",
        file_transfer_reason_code=None if label != "NO_FILE" else "FILE_TRANSFER_NOT_ENABLED",
        file_transfer_drive_path=(
            str(policy_path_for_lease(lease)) if label != "NO_FILE" else None
        ),
    )


def _lease_hospital_access_allowed(
    session: Session, lease: WorkspaceLease, user_id: UUID | None = None
) -> bool:
    if not hospital_access_enforced():
        return True
    return session.scalar(
        select(RemoteEnvironment.id).where(
            RemoteEnvironment.id == lease.remote_environment_id,
            hospital_scope_filter(
                lease.user_id if user_id is None else user_id, RemoteEnvironment.hospital_id
            ),
        )
    ) is not None


def _owner_lease_response(
    session: Session, lease: WorkspaceLease, user_id: UUID
) -> WorkspaceLeaseResponse:
    return _lease_response(
        lease,
        hospital_access_revoked=not _lease_hospital_access_allowed(session, lease, user_id),
    )


def _lease_read_projections(
    session: Session,
    *,
    filters: list[Any],
    order_by: tuple[Any, ...],
    offset: int,
    limit: int,
) -> list[SimpleNamespace]:
    """Read leases without invoking SQLAlchemy's strict enum result parser.

    This is a read-only compatibility path for legacy/imported rows whose
    status is outside the current state-machine enum. It keeps the normal
    predicates and pagination, and maps the status to ``UNKNOWN`` later. It
    does not make unknown values writable or alter the lease state machine.
    """

    table = WorkspaceLease.__table__
    rows = (
        session.execute(
            select(
                table.c.id,
                table.c.workspace_instance_id,
                table.c.remote_environment_id,
                table.c.user_id,
                cast(table.c.status, String).label("status"),
                table.c.reason,
                table.c.ticket_no,
                table.c.started_at,
                table.c.expected_end_at,
                table.c.last_activity_at,
                table.c.released_at,
                table.c.release_reason,
                table.c.disconnect_requested_at,
                table.c.version,
                table.c.release_binding_fingerprint,
                table.c.file_upload_enabled,
                table.c.file_download_enabled,
                table.c.transfer_directory_name,
                table.c.updated_at,
            )
            .where(*filters)
            .order_by(*order_by)
            .offset(offset)
            .limit(limit)
        )
        .mappings()
        .all()
    )
    if not rows:
        return []

    environment_ids = {row["remote_environment_id"] for row in rows}
    instance_ids = {row["workspace_instance_id"] for row in rows}
    environments = {
        environment.id: environment
        for environment in session.scalars(
            select(RemoteEnvironment)
            .options(selectinload(RemoteEnvironment.hospital))
            .where(RemoteEnvironment.id.in_(environment_ids))
        ).all()
    }
    instances = {
        instance.id: instance
        for instance in session.scalars(
            select(WorkspaceInstance).where(WorkspaceInstance.id.in_(instance_ids))
        ).all()
    }
    return [
        SimpleNamespace(
            id=row["id"],
            workspace_instance_id=row["workspace_instance_id"],
            remote_environment_id=row["remote_environment_id"],
            user_id=row["user_id"],
            status=row["status"],
            reason=row["reason"],
            ticket_no=row["ticket_no"],
            started_at=row["started_at"],
            expected_end_at=row["expected_end_at"],
            last_activity_at=row["last_activity_at"],
            released_at=row["released_at"],
            release_reason=row["release_reason"],
            disconnect_requested_at=row["disconnect_requested_at"],
            version=row["version"],
            release_binding_fingerprint=row["release_binding_fingerprint"],
            file_upload_enabled=bool(row["file_upload_enabled"]),
            file_download_enabled=bool(row["file_download_enabled"]),
            transfer_directory_name=row["transfer_directory_name"],
            updated_at=row["updated_at"],
            remote_environment=environments.get(row["remote_environment_id"]),
            workspace_instance=instances.get(row["workspace_instance_id"]),
        )
        for row in rows
    ]


def _launch_response(result: GuacamoleLaunchResult) -> GuacamoleLaunchResponse:
    return GuacamoleLaunchResponse(
        lease_id=result.lease.id,
        workspace_instance_id=result.lease.workspace_instance_id,
        launch_reference=result.intent.launch_reference,
        status=result.intent.status,
        expires_at=result.intent.expires_at,
    )


def _event_response(result: Any) -> GuacamoleEventResponse:
    return GuacamoleEventResponse(
        lease_id=result.lease.id,
        workspace_instance_id=result.lease.workspace_instance_id,
        remote_session_id=result.remote_session.id,
        launch_reference=result.intent.launch_reference,
        status=result.lease.status,
        expires_at=result.intent.expires_at,
        replayed=result.replayed,
        accepted_release_generation=result.accepted_release_generation,
        current_release_generation=result.current_release_generation,
    )


def _no_store(response: Response) -> None:
    """Prevent credentials, launch claims, and lifecycle data from caching."""

    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"


def require_guacamole_event(request: Request, session: DBSession) -> None:
    """Require the controlled internal event key; reject anonymous webhooks."""

    from app.core.config import get_settings

    configured = get_settings().guacamole_event_key
    supplied = request.headers.get("X-Guacamole-Event-Key")
    if configured is None or supplied is None:
        session.add(
            AuditLog(
                actor_user_id=None,
                action="GUACAMOLE_EVENT_AUTH_REJECTED",
                object_type="GUACAMOLE_EVENT",
                object_id=None,
                result="FAILURE",
                source_ip=_source_ip(request),
                change_summary={"error_code": "REMOTE_EVENT_UNAUTHORIZED"},
            )
        )
        session.commit()
        raise AppError("REMOTE_EVENT_UNAUTHORIZED", "Remote event is not authorized", 401)
    if not secrets.compare_digest(supplied, configured.get_secret_value()):
        session.add(
            AuditLog(
                actor_user_id=None,
                action="GUACAMOLE_EVENT_AUTH_REJECTED",
                object_type="GUACAMOLE_EVENT",
                object_id=None,
                result="FAILURE",
                source_ip=_source_ip(request),
                change_summary={"error_code": "REMOTE_EVENT_UNAUTHORIZED"},
            )
        )
        session.commit()
        raise AppError("REMOTE_EVENT_UNAUTHORIZED", "Remote event is not authorized", 401)


def require_guacamole_control(request: Request, session: DBSession) -> None:
    """Require the separate Gateway authorize/commit control secret."""

    from app.core.config import get_settings

    configured = get_settings().guacamole_control_key
    supplied = request.headers.get("X-Guacamole-Control-Key")
    if (
        configured is None
        or supplied is None
        or not secrets.compare_digest(supplied, configured.get_secret_value())
    ):
        session.add(
            AuditLog(
                actor_user_id=None,
                action="GUACAMOLE_CONTROL_AUTH_REJECTED",
                object_type="GUACAMOLE_CONTROL",
                object_id=None,
                result="FAILURE",
                source_ip=_source_ip(request),
                change_summary={"error_code": "GUACAMOLE_CONTROL_UNAUTHORIZED"},
            )
        )
        session.commit()
        raise AppError("GUACAMOLE_CONTROL_UNAUTHORIZED", "Gateway control is unauthorized", 401)


def _audit_instance(
    session: Session,
    *,
    actor: User,
    action: str,
    instance_id: UUID,
    fields: list[str],
    source_ip: str | None = None,
    registration_markers: dict[str, str] | None = None,
) -> None:
    session.add(
        AuditLog(
            actor_user_id=actor.id,
            action=action,
            object_type="WORKSPACE_INSTANCE",
            object_id=instance_id,
            result="SUCCESS",
            source_ip=source_ip,
            change_summary={
                "fields": sorted(fields),
                **({"registration_sources": registration_markers} if registration_markers else {}),
            },
        )
    )


def _audit_pool(
    session: Session,
    *,
    actor: User,
    action: str,
    pool_id: UUID,
    fields: list[str],
    source_ip: str | None = None,
) -> None:
    session.add(
        AuditLog(
            actor_user_id=actor.id,
            action=action,
            object_type="WORKSPACE_POOL",
            object_id=pool_id,
            result="SUCCESS",
            source_ip=source_ip,
            change_summary={"fields": sorted(fields)},
        )
    )


def _validate_assignment(
    session: Session,
    *,
    pool_id: UUID | None,
    environment_id: UUID | None,
    compatibility_key: str | None,
    pool_config_version: str | None = None,
    allow_disabled_pool: bool = False,
) -> str | None:
    if (pool_id is None) == (environment_id is None):
        raise AppError(
            "WORKSPACE_ASSIGNMENT_INVALID", "Exactly one workspace assignment is required", 422
        )
    if pool_id is not None:
        pool = session.get(WorkspacePool, pool_id)
        if pool is None or (not pool.enabled and not allow_disabled_pool):
            raise AppError("WORKSPACE_POOL_INVALID", "Workspace pool is unavailable", 422)
        if not pool.compatibility_key or not pool.compatibility_key.strip():
            raise AppError(
                "WORKSPACE_COMPATIBILITY_UNAVAILABLE",
                "Workspace pool compatibility is not configured",
                422,
            )
        if pool_config_version is not None:
            from app.workspaces.registration import pool_configuration_version

            if pool_config_version != pool_configuration_version(pool):
                raise AppError(
                    "WORKSPACE_POOL_CONFIGURATION_CHANGED",
                    "Workspace pool configuration changed; reload and retry",
                    409,
                )
            if compatibility_key is not None and compatibility_key != pool.compatibility_key:
                raise AppError(
                    "WORKSPACE_COMPATIBILITY_INVALID",
                    "Workspace instance compatibility does not match its pool",
                    422,
                )
            return pool.compatibility_key
        if compatibility_key != pool.compatibility_key:
            raise AppError(
                "WORKSPACE_COMPATIBILITY_INVALID",
                "Workspace instance compatibility does not match its pool",
                422,
            )
        return compatibility_key
    else:
        if pool_config_version is not None:
            raise AppError(
                "WORKSPACE_ASSIGNMENT_INVALID",
                "Pool configuration version requires a shared pool assignment",
                422,
            )
        environment = session.get(RemoteEnvironment, environment_id)
        if environment is None:
            raise AppError("REMOTE_ENVIRONMENT_NOT_FOUND", "Remote environment not found", 404)
        if environment.workspace_policy != WorkspacePolicy.DEDICATED:
            raise AppError(
                "WORKSPACE_ASSIGNMENT_INVALID",
                "A dedicated instance must reference a dedicated environment",
                status_code=422,
            )
        return compatibility_key


@router.get(
    "/workspace-pools",
    response_model=list[WorkspacePoolResponse] | WorkspacePoolListResponse,
)
def list_workspace_pools(
    session: DBSession,
    _admin: AdminUser,
    enabled: bool | None = None,
    offset: int = Query(default=0, ge=0, le=100_000),
    limit: int = Query(default=50, ge=1, le=100),
    include_freshness: bool = Query(default=False, include_in_schema=False),
) -> list[WorkspacePoolResponse] | WorkspacePoolListResponse:
    query = (
        select(WorkspacePool)
        .where(WorkspacePool.id != WINDOWS_ASSET_INVENTORY_POOL_ID)
        .order_by(WorkspacePool.name, WorkspacePool.id)
    )
    if enabled is not None:
        query = query.where(WorkspacePool.enabled == enabled)
    pools = session.scalars(query.offset(offset).limit(limit)).all()
    items = [_pool_response(session, pool) for pool in pools]
    if include_freshness:
        return WorkspacePoolListResponse(
            items=items,
            freshness=api_freshness(*(pool.updated_at for pool in pools)),
        )
    return items


@router.get("/workspace-pools/{pool_id}", response_model=WorkspacePoolResponse)
def get_workspace_pool(
    pool_id: Annotated[UUID, Path()], session: DBSession, _admin: AdminUser
) -> WorkspacePoolResponse:
    pool = session.get(WorkspacePool, pool_id)
    if pool is None or pool.id == WINDOWS_ASSET_INVENTORY_POOL_ID:
        raise AppError("WORKSPACE_POOL_NOT_FOUND", "Workspace pool not found", status_code=404)
    return _pool_response(session, pool)


@router.post("/workspace-pools", response_model=WorkspacePoolResponse, status_code=201)
def create_workspace_pool(
    payload: WorkspacePoolCreate, request: Request, session: DBSession, admin: AdminUser
) -> WorkspacePoolResponse:
    if (
        payload.name == WINDOWS_ASSET_INVENTORY_NAME
        or GENERATED_ASSET_GROUP_SUFFIX in payload.name
        or payload.compatibility_key == WINDOWS_ASSET_INVENTORY_KEY
    ):
        raise AppError("WORKSPACE_POOL_CONFLICT", "Pool configuration is reserved", 409)
    if payload.enabled:
        raise AppError(
            "WORKSPACE_POOL_NOT_READY",
            "A pool must have a verified ready member before it can be enabled",
            status_code=409,
        )
    pool = WorkspacePool(
        name=payload.name,
        pool_type="SHARED",
        compatibility_key=payload.compatibility_key,
        enabled=False,
    )
    session.add(pool)
    try:
        session.flush()
        _audit_pool(
            session,
            actor=admin,
            action="WORKSPACE_POOL_CREATED",
            pool_id=pool.id,
            fields=sorted(payload.model_fields_set - {"compatibility_key"}),
            source_ip=_source_ip(request),
        )
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise AppError(
            "WORKSPACE_POOL_CONFLICT", "Workspace pool name already exists", 409
        ) from exc
    return _pool_response(session, pool)


@router.patch("/workspace-pools/{pool_id}", response_model=WorkspacePoolResponse)
def update_workspace_pool(
    payload: WorkspacePoolPatch,
    pool_id: Annotated[UUID, Path()],
    request: Request,
    session: DBSession,
    admin: AdminUser,
) -> WorkspacePoolResponse:
    if pool_id == WINDOWS_ASSET_INVENTORY_POOL_ID:
        raise AppError("WORKSPACE_POOL_NOT_FOUND", "Workspace pool not found", status_code=404)
    if (
        payload.name == WINDOWS_ASSET_INVENTORY_NAME
        or (payload.name is not None and GENERATED_ASSET_GROUP_SUFFIX in payload.name)
        or payload.compatibility_key == WINDOWS_ASSET_INVENTORY_KEY
    ):
        raise AppError("WORKSPACE_POOL_CONFLICT", "Pool configuration is reserved", 409)
    pool = session.scalar(
        select(WorkspacePool)
        .where(WorkspacePool.id == pool_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if pool is None:
        raise AppError("WORKSPACE_POOL_NOT_FOUND", "Workspace pool not found", status_code=404)
    submitted_updates = payload.model_dump(exclude_unset=True)
    fill_missing_compatibility = bool(submitted_updates.pop("fill_missing_compatibility", False))
    updates = {
        key: value
        for key, value in submitted_updates.items()
        if not (key == "compatibility_key" and value is None)
    }
    member_count = int(
        session.scalar(
            select(func.count(WorkspaceInstance.id)).where(WorkspaceInstance.pool_id == pool.id)
        )
        or 0
    )
    if fill_missing_compatibility:
        if pool.compatibility_key and pool.compatibility_key.strip():
            raise AppError(
                "WORKSPACE_POOL_CONFIGURATION_CHANGED",
                "Workspace pool compatibility is already configured",
                status_code=409,
            )
        member_ids = session.scalars(
            select(WorkspaceInstance.id)
            .where(WorkspaceInstance.pool_id == pool.id)
            .limit(1)
            .with_for_update()
        ).all()
        member_count = len(member_ids)
        if member_count:
            raise AppError(
                "WORKSPACE_POOL_COMPATIBILITY_LOCKED",
                "Pool compatibility cannot be filled after a member is bound",
                status_code=409,
            )
        if "compatibility_key" not in updates:
            raise AppError(
                "WORKSPACE_COMPATIBILITY_UNAVAILABLE",
                "Workspace pool compatibility is required",
                status_code=422,
            )
    if "compatibility_key" in updates and member_count:
        raise AppError(
            "WORKSPACE_POOL_COMPATIBILITY_LOCKED",
            "Pool compatibility cannot change after a member is bound",
            status_code=409,
        )
    if updates.get("enabled") is True:
        from app.workspaces.registration import admission_reason

        members = session.scalars(
            select(WorkspaceInstance)
            .where(
                WorkspaceInstance.pool_id == pool.id,
                WorkspaceInstance.reuse_status == WorkspaceReuseStatus.READY,
                WorkspaceInstance.status == WorkspaceInstanceStatus.AVAILABLE,
            )
            .with_for_update()
        ).all()
        ready_count = sum(admission_reason(member) is None for member in members)
        if ready_count == 0:
            raise AppError(
                "WORKSPACE_POOL_NOT_READY",
                "A pool needs at least one verified ready member",
                status_code=409,
            )
    for key, value in updates.items():
        setattr(pool, key, value)
    if updates:
        _audit_pool(
            session,
            actor=admin,
            action="WORKSPACE_POOL_UPDATED",
            pool_id=pool.id,
            fields=sorted(updates),
            source_ip=_source_ip(request),
        )
    session.commit()
    return _pool_response(session, pool)


@router.get(
    "/admin/workspace-registration/pve-instances", response_model=RegistrationVmListResponse
)
def registration_pve_instances(
    _admin: AdminUser,
    provider: ProxmoxProviderDependency,
    response: Response,
    offset: int = Query(default=0, ge=0, le=1000),
    limit: int = Query(default=50, ge=1, le=100),
) -> RegistrationVmListResponse:
    from app.registration_source import selection_marker
    from app.workspaces.registration import discover

    response.headers["Cache-Control"] = "no-store"
    at = datetime.now(timezone.utc)
    try:
        values = discover(provider)
    except AppError:
        return RegistrationVmListResponse(
            availability="QUERY_FAILED",
            reason="PVE_QUERY_FAILED",
            snapshot_at=at,
            total=0,
            offset=offset,
            limit=limit,
            items=[],
        )
    return RegistrationVmListResponse(
        availability="AVAILABLE",
        reason=None,
        snapshot_at=at,
        total=len(values),
        offset=offset,
        limit=limit,
        items=[
            RegistrationVmResponse(
                node=x.node,
                vm_id=x.vm_id,
                name=x.name,
                status=x.status.value,
                selection_marker=selection_marker(x.node, x.vm_id, x.name, x.status.value),
            )
            for x in values[offset : offset + limit]
        ],
    )


class RdpSearch(PrivateFilters):
    proxmox_node: str = Field(min_length=1, max_length=128)
    proxmox_vm_id: int = Field(ge=0, le=2**31 - 1)


@router.post("/admin/workspace-registration/rdp-options/search", dependencies=[Depends(body_only)])
def search_rdp_options(
    session: DBSession, admin: AdminUser, response: Response, filters: RdpSearch
) -> RegistrationRdpOptionsResponse:
    return registration_rdp_options(session, admin, response, **filters.model_dump())


@router.get(
    "/admin/workspace-registration/rdp-options", response_model=RegistrationRdpOptionsResponse
)
def registration_rdp_options(
    session: DBSession,
    _admin: AdminUser,
    response: Response,
    proxmox_node: str = Query(min_length=1, max_length=128),
    proxmox_vm_id: int = Query(ge=0, le=2**31 - 1),
) -> RegistrationRdpOptionsResponse:
    from app.core.config import get_settings
    from app.workspaces.registration import bound_connection_ids, current_source

    response.headers["Cache-Control"] = "no-store"
    registered_instance_id = session.scalar(
        select(WorkspaceInstance.id).where(
            WorkspaceInstance.proxmox_node == proxmox_node,
            WorkspaceInstance.proxmox_vm_id == proxmox_vm_id,
        )
    )

    try:
        source = current_source()
    except AppError:
        return RegistrationRdpOptionsResponse(
            availability="UNAVAILABLE",
            reason="CATALOG_OPTION_SOURCE_UNAVAILABLE",
            source_version_marker=None,
            items=[],
            asset_resolution="REGISTERED" if registered_instance_id is not None else "BLOCKED",
            asset_resolution_reason=(
                None if registered_instance_id is not None else "CATALOG_OPTION_SOURCE_UNAVAILABLE"
            ),
            registered_instance_id=registered_instance_id,
        )
    # The source parser requires each PVE pair and each connection ID to be unique.
    declaration = next(
        (
            item
            for item in source.declared
            if item["proxmox_node"] == proxmox_node and item["proxmox_vm_id"] == proxmox_vm_id
        ),
        None,
    )
    option = (
        RegistrationRdpOptionResponse(**source.option(declaration))
        if declaration is not None
        and declaration["connection_id"] not in bound_connection_ids(session)
        else None
    )
    asset_resolution: Literal["REGISTERED", "USE_APPROVED", "NEW_CONNECTION", "BLOCKED"]
    asset_resolution_reason = None
    if registered_instance_id is not None:
        asset_resolution = "REGISTERED"
    elif declaration is None:
        asset_resolution = "NEW_CONNECTION"
    elif option is None:
        asset_resolution = "BLOCKED"
        asset_resolution_reason = "APPROVED_RDP_CONNECTION_ALREADY_BOUND"
    elif option.compatibility_marker == "TEST_DEDICATED_EXCEPTION":
        asset_resolution = "BLOCKED"
        asset_resolution_reason = "APPROVED_RDP_POLICY_INCOMPATIBLE_WITH_INVENTORY"
    elif (
        option.compatibility_marker == "COMPANY_TEST_VM_EXCEPTION"
        and not get_settings().company_test_rdp_certificate_exception_enabled
    ):
        asset_resolution = "BLOCKED"
        asset_resolution_reason = "COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_DISABLED"
    else:
        asset_resolution = "USE_APPROVED"
    return RegistrationRdpOptionsResponse(
        availability="AVAILABLE",
        reason=None if option is not None else "NO_APPROVED_UNBOUND_TARGETS",
        source_version_marker=source.marker,
        items=[option] if option is not None else [],
        asset_resolution=asset_resolution,
        asset_resolution_reason=asset_resolution_reason,
        registered_instance_id=registered_instance_id,
    )


@router.get(
    "/workspace-instances",
    response_model=list[WorkspaceInstanceResponse] | WorkspaceInstanceListResponse,
)
def list_workspace_instances(
    session: DBSession,
    user: CurrentUser,
    status: WorkspaceInstanceStatus | None = None,
    pool_id: UUID | None = None,
    dedicated_environment_id: UUID | None = None,
    offset: int = Query(default=0, ge=0, le=100_000),
    limit: int = Query(default=50, ge=1, le=100),
    include_freshness: bool = Query(default=False, include_in_schema=False),
) -> list[WorkspaceInstanceResponse] | WorkspaceInstanceListResponse:
    if hospital_access_enforced() and user.role != UserRole.ADMIN:
        raise AppError("FORBIDDEN", "Administrator access required", 403)
    query = select(WorkspaceInstance).where(
        or_(
            WorkspaceInstance.pool_id.is_(None),
            WorkspaceInstance.pool_id != WINDOWS_ASSET_INVENTORY_POOL_ID,
        )
    )
    if status is not None:
        query = query.where(WorkspaceInstance.status == status)
    if pool_id is not None:
        query = query.where(WorkspaceInstance.pool_id == pool_id)
    if dedicated_environment_id is not None:
        query = query.where(WorkspaceInstance.dedicated_environment_id == dedicated_environment_id)
    instances = session.scalars(
        query.order_by(WorkspaceInstance.id).offset(offset).limit(limit)
    ).all()
    items = [_instance_response(item) for item in instances]
    if include_freshness:
        return WorkspaceInstanceListResponse(
            items=items,
            freshness=api_freshness(*(instance.updated_at for instance in instances)),
        )
    return items


@router.get("/admin/windows-assets", response_model=WindowsAssetInventoryResponse)
def list_windows_assets(
    session: DBSession,
    _admin: AdminUser,
    response: Response,
) -> WindowsAssetInventoryResponse:
    _no_store(response)
    items = list(
        session.scalars(
            select(WorkspaceInstance)
            .options(selectinload(WorkspaceInstance.pool))
            .order_by(WorkspaceInstance.vm_name, WorkspaceInstance.id)
        )
    )
    linked = _linked_environments(session, [item.id for item in items])
    activity = asset_activity(session, items, linked)
    networks = {row.instance_id: row for row in session.scalars(select(AssetNetwork))}
    return WindowsAssetInventoryResponse(
        items=[
            WindowsAssetResponse(
                **serialize_workspace_instance_admin(
                    session, item, linked_environment_ids=linked.get(item.id, []), networks=networks
                ).model_dump(),
                activity=activity[item.id],
            )
            for item in items
        ],
        inventory_pool_id=WINDOWS_ASSET_INVENTORY_POOL_ID,
    )


@router.post("/admin/windows-assets/inventory", response_model=WorkspacePoolResponse)
def prepare_windows_asset_inventory(
    session: DBSession, _admin: AdminUser, response: Response
) -> WorkspacePoolResponse:
    _no_store(response)
    assert_new_activity_allowed(session)
    try:
        pool = ensure_windows_asset_inventory(session)
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise AppError(
            "WINDOWS_ASSET_INVENTORY_INVALID", "Windows asset inventory is unavailable", 409
        ) from exc
    return _pool_response(session, pool)


@router.get(
    "/admin/workspace-instances",
    response_model=list[WorkspaceInstanceAdminResponse] | WorkspaceInstanceAdminListResponse,
)
def list_admin_workspace_instances(
    session: DBSession,
    _admin: AdminUser,
    status: WorkspaceInstanceStatus | None = None,
    pool_id: UUID | None = None,
    dedicated_environment_id: UUID | None = None,
    offset: int = Query(default=0, ge=0, le=100_000),
    limit: int = Query(default=50, ge=1, le=100),
    include_freshness: bool = Query(default=False, include_in_schema=False),
) -> list[WorkspaceInstanceAdminResponse] | WorkspaceInstanceAdminListResponse:
    query = select(WorkspaceInstance).options(selectinload(WorkspaceInstance.pool))
    if status is not None:
        query = query.where(WorkspaceInstance.status == status)
    if pool_id is not None:
        query = query.where(WorkspaceInstance.pool_id == pool_id)
    if dedicated_environment_id is not None:
        query = query.where(WorkspaceInstance.dedicated_environment_id == dedicated_environment_id)
    instances = session.scalars(
        query.order_by(WorkspaceInstance.id).offset(offset).limit(limit)
    ).all()
    linked = _linked_environments(session, [item.id for item in instances])
    networks = {row.instance_id: row for row in session.scalars(
        select(AssetNetwork).where(AssetNetwork.instance_id.in_([i.id for i in instances]))
    )}
    items = [
        serialize_workspace_instance_admin(
            session, item, linked_environment_ids=linked.get(item.id, []), networks=networks
        )
        for item in instances
    ]
    if include_freshness:
        return WorkspaceInstanceAdminListResponse(
            items=items,
            freshness=api_freshness(*(instance.updated_at for instance in instances)),
        )
    return items


@router.get(
    "/admin/workspace-instances/{instance_id}", response_model=WorkspaceInstanceAdminResponse
)
def get_admin_workspace_instance(
    instance_id: Annotated[UUID, Path()], session: DBSession, _admin: AdminUser
) -> WorkspaceInstanceAdminResponse:
    instance = session.get(WorkspaceInstance, instance_id)
    if instance is None:
        raise AppError("WORKSPACE_NOT_FOUND", "Workspace instance not found", 404)
    return serialize_workspace_instance_admin(session, instance)


@router.get("/workspace-instances/{instance_id}", response_model=WorkspaceInstanceResponse)
def get_workspace_instance(
    instance_id: Annotated[UUID, Path()], session: DBSession, user: CurrentUser
) -> WorkspaceInstanceResponse:
    if hospital_access_enforced() and user.role != UserRole.ADMIN:
        raise AppError("FORBIDDEN", "Administrator access required", 403)
    instance = session.get(WorkspaceInstance, instance_id)
    if instance is None or instance.pool_id == WINDOWS_ASSET_INVENTORY_POOL_ID:
        raise AppError("WORKSPACE_NOT_FOUND", "Workspace instance not found", 404)
    return _instance_response(instance)


@router.post("/workspace-instances", response_model=WorkspaceInstanceAdminResponse, status_code=201)
def create_workspace_instance(
    payload: WorkspaceInstanceCreate,
    request: Request,
    session: DBSession,
    admin: AdminUser,
    provider: ProxmoxProviderDependency,
) -> WorkspaceInstanceAdminResponse:
    from app.workspaces.registration import (
        register_workspace_instance_in_transaction,
        validate_final_registration_policy,
        validate_new_selection,
    )

    # Authentication has completed before any provider call. Both old/raw and
    # browser POSTs pass this same service policy.
    vm, source = validate_new_selection(session, payload, provider)
    assert_new_activity_allowed(
        session,
        proxmox_node=payload.proxmox_node,
        proxmox_vm_id=payload.proxmox_vm_id,
        connection_id=payload.guacamole_connection_id,
    )
    compatibility_key = _validate_assignment(
        session,
        pool_id=payload.pool_id,
        environment_id=payload.dedicated_environment_id,
        compatibility_key=payload.compatibility_key,
        pool_config_version=payload.pool_config_version,
        allow_disabled_pool=True,
    )
    validate_final_registration_policy(
        session,
        proxmox_node=payload.proxmox_node,
        proxmox_vm_id=payload.proxmox_vm_id,
        connection_id=payload.guacamole_connection_id,
        source_version_marker=source.marker,
        pool_id=payload.pool_id,
        dedicated_environment_id=payload.dedicated_environment_id,
        compatibility_key=compatibility_key,
        pool_config_version=payload.pool_config_version,
    )
    try:
        instance = register_workspace_instance_in_transaction(
            session,
            actor_user_id=admin.id,
            proxmox_node=payload.proxmox_node,
            proxmox_vm_id=payload.proxmox_vm_id,
            vm_name=vm.name,
            pool_id=payload.pool_id,
            dedicated_environment_id=payload.dedicated_environment_id,
            compatibility_key=compatibility_key,
            vm_ip=None,
            connection_id=payload.guacamole_connection_id,
            registration_source_marker=source.marker,
            source_ip=_source_ip(request),
            audit_fields=list(payload.model_fields_set),
            pve_selection_marker=payload.pve_selection_marker,
            source_version_marker=str(payload.rdp_source_version_marker),
            vm_power_enabled=payload.vm_power_enabled,
        )
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise AppError(
            "WORKSPACE_INSTANCE_CONFLICT",
            "Workspace instance conflicts with an existing instance",
            409,
        ) from exc
    return serialize_workspace_instance_admin(session, instance)


@router.patch("/workspace-instances/{instance_id}", response_model=WorkspaceInstanceAdminResponse)
def update_workspace_instance(
    payload: WorkspaceInstancePatch,
    instance_id: Annotated[UUID, Path()],
    request: Request,
    session: DBSession,
    admin: AdminUser,
) -> WorkspaceInstanceAdminResponse:
    # Read the target identity without a lock, then take the GLOBAL fence
    # before the authoritative row lock.  The identity predicates close the
    # gap where a CREATE reservation has the same VM/CID but no instance_id.
    target_snapshot = session.get(WorkspaceInstance, instance_id)
    if target_snapshot is None:
        raise AppError("WORKSPACE_NOT_FOUND", "Workspace instance not found", 404)
    assert_new_activity_allowed(
        session,
        target_instance_id=instance_id,
        proxmox_node=target_snapshot.proxmox_node,
        proxmox_vm_id=target_snapshot.proxmox_vm_id,
        connection_id=target_snapshot.guacamole_connection_id,
    )
    instance = session.scalar(
        select(WorkspaceInstance)
        .where(WorkspaceInstance.id == instance_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if instance is None:
        raise AppError("WORKSPACE_NOT_FOUND", "Workspace instance not found", 404)
    submitted_updates: dict[str, Any] = payload.model_dump(exclude_unset=True)
    if "vm_power_enabled" in submitted_updates:
        from app.workspaces.vm_power import set_asset_power_preference

        set_asset_power_preference(
            session,
            instance,
            submitted_updates.pop("vm_power_enabled"),
            admin.id,
            submitted_updates.pop("vm_power_revision", None),
        )
        if not submitted_updates:
            session.commit()
            return serialize_workspace_instance_admin(session, instance)
    if submitted_updates:
        from app.workspaces.wake_request import assert_power_edit_allowed

        status_only = "status" in submitted_updates and all(
            key == "status" or getattr(instance, key, None) == value
            for key, value in submitted_updates.items()
        )
        assert_power_edit_allowed(session, instance.id, status_only=status_only)
    updates = {
        key: value
        for key, value in submitted_updates.items()
        if key != "collaboration_enabled"
        and not (key in {"compatibility_key", "vm_ip", "guacamole_connection_id"} and value is None)
    }
    identity_fields = {
        "proxmox_node",
        "proxmox_vm_id",
        "guacamole_connection_id",
        "pool_id",
        "dedicated_environment_id",
    }
    if any(
        key in identity_fields and getattr(instance, key) != value for key, value in updates.items()
    ):
        raise AppError(
            "RESOURCE_REBIND_REQUIRES_C3",
            "Resource identity changes require an explicit rebind workflow",
            409,
        )
    modern_environments = _modern_environment_ids(session, instance.id)
    if updates.get("status") == WorkspaceInstanceStatus.AVAILABLE:
        from app.workspaces.registration import admission_reason, require_admission

        if instance.pool_id == WINDOWS_ASSET_INVENTORY_POOL_ID and not modern_environments:
            raise AppError("WINDOWS_ASSET_NOT_ASSIGNED", "Assign the Windows asset first", 409)
        if modern_environments:
            environments = session.scalars(
                select(RemoteEnvironment).where(RemoteEnvironment.id.in_(modern_environments))
            )
            if not any(admission_reason(instance, environment=env) is None for env in environments):
                raise AppError(
                    "CATALOG_OPTION_SOURCE_UNAVAILABLE",
                    "Approved resource source is unavailable",
                    409,
                )
        else:
            require_admission(instance)
        if instance.registration_source_marker is not None:
            from app.core.config import get_settings
            from app.workspaces.resource_evaluator import proxmox_snapshot_reason_codes
            from app.workspaces.vm_power import power_admission, power_control

            reasons = proxmox_snapshot_reason_codes(
                instance,
                now=datetime.now(timezone.utc).replace(tzinfo=None),
                max_age_seconds=get_settings().proxmox_snapshot_max_age_seconds,
            )
            managed_stop = (
                status_only and instance.proxmox_status == ProxmoxStatus.STOPPED
                and reasons == ("INSTANCE_PROXMOX_NOT_RUNNING",)
                and power_admission(power_control(session, instance.id), instance) == "COLD"
            )
            if instance.reuse_status != WorkspaceReuseStatus.READY or (
                reasons and not managed_stop
            ):
                raise AppError(
                    "VM_EXTERNAL_STATUS_UNSAFE", "Resource is not ready to become available", 409
                )
    if (
        "status" in submitted_updates
        and submitted_updates["status"] not in ADMIN_MANAGEABLE_INSTANCE_STATUSES
    ):
        raise AppError(
            "WORKSPACE_INSTANCE_STATUS_CONFLICT",
            "Runtime workspace states are controlled by the lease lifecycle",
            409,
        )
    if updates and instance_has_active_facts(session, instance.id):
        raise AppError("WORKSPACE_IN_USE", "Workspace instance has an active lease", 409)
    pool_id = updates.get("pool_id", instance.pool_id)
    environment_id = updates.get("dedicated_environment_id", instance.dedicated_environment_id)
    compatibility_key = updates.get("compatibility_key", instance.compatibility_key)
    if not modern_environments or "compatibility_key" in updates:
        if pool_id == WINDOWS_ASSET_INVENTORY_POOL_ID and "compatibility_key" not in updates:
            compatibility_key = WINDOWS_ASSET_INVENTORY_KEY
        _validate_assignment(
            session,
            pool_id=pool_id,
            environment_id=environment_id,
            compatibility_key=compatibility_key,
            allow_disabled_pool=True,
        )
    assignment_changed = (
        pool_id != instance.pool_id or environment_id != instance.dedicated_environment_id
    )
    observation_binding_fields = {
        "pool_id",
        "dedicated_environment_id",
        "proxmox_node",
        "proxmox_vm_id",
        "vm_name",
        "vm_ip",
        "guacamole_connection_id",
        "compatibility_key",
    }
    binding_changed = any(
        key in observation_binding_fields and getattr(instance, key) != value
        for key, value in updates.items()
    )
    for key, value in updates.items():
        setattr(instance, key, value)
    if binding_changed:
        invalidate_observation_binding(instance)
    if assignment_changed or "compatibility_key" in updates:
        instance.reuse_status = (
            WorkspaceReuseStatus.CLEANUP_REQUIRED
            if instance.pool_id is not None
            else WorkspaceReuseStatus.READY
        )
        instance.reuse_verified_at = None
        instance.reuse_verified_by = None
        instance.reuse_verification_key_hash = None
        if instance.pool_id is not None and "status" not in updates:
            instance.status = WorkspaceInstanceStatus.MAINTENANCE
    try:
        session.flush()
        if updates:
            _audit_instance(
                session,
                actor=admin,
                action="WORKSPACE_INSTANCE_UPDATED",
                instance_id=instance.id,
                fields=list(updates),
                source_ip=_source_ip(request),
            )
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise AppError(
            "WORKSPACE_INSTANCE_CONFLICT", "Workspace instance could not be updated", 409
        ) from exc
    return serialize_workspace_instance_admin(session, instance)


@router.get(
    "/admin/workspace-instances/{instance_id}/rebind-options",
    response_model=WorkspaceRebindOptionsResponse,
)
def get_rebind_options(
    instance_id: UUID,
    session: DBSession,
    _admin: AdminUser,
    provider: ProxmoxProviderDependency,
    response: Response,
    offset: int = Query(default=0, ge=0, le=100_000),
    limit: int = Query(default=50, ge=1, le=100),
) -> WorkspaceRebindOptionsResponse:
    instance = session.get(WorkspaceInstance, instance_id)
    if instance is None:
        raise AppError("WORKSPACE_NOT_FOUND", "Workspace instance not found", 404)
    response.headers["Cache-Control"] = "no-store"
    try:
        options = bindings.rebind_options(session, instance, provider)
    except AppError as exc:
        options = {
            "availability": "UNAVAILABLE",
            "reason": exc.code,
            "items": [],
            "expected_binding_marker": None,
            "source_version_marker": None,
        }
    items = options.pop("items")
    return WorkspaceRebindOptionsResponse(
        current=serialize_workspace_instance_admin(session, instance),
        **options,
        items=items[offset : offset + limit],
        total=len(items),
        offset=offset,
        limit=limit,
    )


@router.post(
    "/admin/workspace-instances/{instance_id}/rebindings",
    response_model=WorkspaceRebindResponse,
)
def rebind_workspace_instance(
    instance_id: UUID,
    payload: WorkspaceRebindRequest,
    request: Request,
    session: DBSession,
    admin: AdminUser,
    provider: ProxmoxProviderDependency,
) -> WorkspaceRebindResponse:
    actor_id = admin.id
    instance, record, replay = bindings.rebind_instance(
        session,
        instance_id=instance_id,
        actor_user_id=actor_id,
        payload=payload,
        provider=provider,
        source_ip=_source_ip(request),
    )
    return WorkspaceRebindResponse(
        current=serialize_workspace_instance_admin(session, instance),
        record=bindings.record_projection(record),
        idempotent_replay=replay,
    )


@router.get(
    "/admin/workspace-instances/{instance_id}/binding-history",
    response_model=WorkspaceBindingHistoryResponse,
)
def get_binding_history(
    instance_id: UUID,
    session: DBSession,
    _admin: AdminUser,
    response: Response,
    offset: int = Query(default=0, ge=0, le=100),
    limit: int = Query(default=50, ge=1, le=100),
) -> WorkspaceBindingHistoryResponse:
    response.headers["Cache-Control"] = "no-store"
    if session.get(WorkspaceInstance, instance_id) is None:
        raise AppError("WORKSPACE_NOT_FOUND", "Workspace instance not found", 404)
    return WorkspaceBindingHistoryResponse(
        **bindings.binding_history(session, instance_id, offset, limit)
    )


@router.post(
    "/workspace-instances/{instance_id}/reuse-verifications",
    response_model=WorkspaceInstanceAdminResponse,
)
def verify_reuse(
    payload: WorkspaceReuseVerificationRequest,
    instance_id: Annotated[UUID, Path()],
    request: Request,
    session: DBSession,
    admin: AdminUser,
) -> WorkspaceInstanceAdminResponse:
    assert_new_activity_allowed(session, target_instance_id=instance_id)
    pool_id = session.scalar(
        select(WorkspaceInstance.pool_id)
        .where(WorkspaceInstance.id == instance_id)
        .with_for_update()
    )
    if pool_id == WINDOWS_ASSET_INVENTORY_POOL_ID and not _modern_environment_ids(
        session, instance_id
    ):
        raise AppError("WINDOWS_ASSET_NOT_ASSIGNED", "Assign the Windows asset first", 409)
    instance = verify_workspace_reuse(
        session,
        instance_id=instance_id,
        actor_user_id=admin.id,
        idempotency_key=payload.idempotency_key,
        source_ip=_source_ip(request),
    )
    return serialize_workspace_instance_admin(session, instance)


@router.post(
    "/workspace-instances/{instance_id}/proxmox-refresh",
    response_model=WorkspaceInstanceAdminResponse,
    summary="Refresh a workspace instance's Proxmox status",
)
def refresh_proxmox_status(
    instance_id: Annotated[UUID, Path()],
    request: Request,
    session: DBSession,
    admin: AdminUser,
    provider: ProxmoxProviderDependency,
) -> WorkspaceInstanceAdminResponse:
    instance = refresh_workspace_instance(
        session,
        instance_id=instance_id,
        actor_user_id=admin.id,
        provider=provider,
        source_ip=_source_ip(request),
    )
    return serialize_workspace_instance_admin(session, instance)


@router.post(
    "/remote-environments/{environment_id}/leases",
    response_model=WorkspaceLeaseResponse,
    responses={202: {"model": WorkspaceWakeResponse}},
    status_code=201,
)
def create_lease(
    payload: LeaseAcquireRequest,
    environment_id: Annotated[UUID, Path()],
    request: Request,
    session: DBSession,
    user: CurrentUser,
    provider: ProxmoxProviderDependency,
) -> WorkspaceLeaseResponse | Response:
    from fastapi.responses import JSONResponse

    from app.workspaces.wake_request import WakeQueued

    try:
        lease = acquire_lease_with_on_demand_refresh(
            session,
            environment_id=environment_id,
            user_id=user.id,
            duration_minutes=payload.duration_minutes,
            reason=payload.reason,
            idempotency_key=payload.idempotency_key,
            ticket_no=payload.ticket_no,
            source_ip=_source_ip(request),
            provider=provider,
        )
    except WakeQueued as pending:
        receipt = WorkspaceWakeResponse(
            request_id=pending.request_id, remote_environment_id=environment_id, state="STARTING",
            **network_progress(session, pending.request_id, True),
        )
        return JSONResponse(
            receipt.model_dump(mode="json"), status_code=202, headers={"Cache-Control": "no-store"}
        )
    return _owner_lease_response(session, lease, user.id)


@router.post("/workspace-wake-requests/{request_id}/cancel")
def cancel_wake(
    request_id: UUID, session: DBSession, user: CurrentUser, response: Response
) -> dict[str, bool]:
    from app.db.models import WorkspaceLeaseAcquisition
    from app.workspaces.vm_power import audit_power, release_wake
    from app.workspaces.wake_request import STARTING, WorkspaceWakeRequest

    assert_new_activity_allowed(session)
    record = session.scalar(select(WorkspaceLeaseAcquisition).where(
        WorkspaceLeaseAcquisition.id == request_id, WorkspaceLeaseAcquisition.user_id == user.id
    ).with_for_update().execution_options(populate_existing=True))
    if record is None or record.lease_id or record.result_error_code != STARTING:
        raise AppError("POWER_QUEUE_CONFLICT", "Request is not pending", 409)
    from app.workspaces.network import NetworkWait

    request = session.get(
        WorkspaceWakeRequest, request_id, with_for_update=True, populate_existing=True
    )
    wait = session.get(NetworkWait, request_id, with_for_update=True, populate_existing=True)
    if request is None or (wait and (wait.finished or wait.instance_id != request.instance_id)):
        raise AppError("POWER_QUEUE_CONFLICT", "Request is not pending", 409)
    session.get(WorkspaceInstance, request.instance_id, with_for_update=True)
    record.result_error_code, record.result_status_code = "WORKSPACE_WAKE_CANCELLED", 409
    release_wake(session, request.instance_id, request_id)
    audit_power(session, "WORKSPACE_WAKE_CANCELLED", request.instance_id, "SUCCESS",
                {"request_id": str(request_id)}, user.id)
    session.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"cancelled": True}


def _my_wake_requests(session: Session, user_id: UUID) -> list[WorkspaceWakeResponse]:
    from app.db.models import WorkspaceLeaseAcquisition
    from app.workspaces.wake_request import FAILED, STARTING, WorkspaceWakeRequest

    now = utcnow()
    rows = session.execute(
        select(
            WorkspaceWakeRequest.id,
            WorkspaceWakeRequest.environment_id,
            RemoteEnvironment.name,
            WorkspaceWakeRequest.deadline_at,
            WorkspaceLeaseAcquisition.result_error_code,
        )
        .join(WorkspaceLeaseAcquisition, WorkspaceLeaseAcquisition.id == WorkspaceWakeRequest.id)
        .join(RemoteEnvironment, RemoteEnvironment.id == WorkspaceWakeRequest.environment_id)
        .where(
            WorkspaceLeaseAcquisition.user_id == user_id,
            WorkspaceLeaseAcquisition.lease_id.is_(None),
            or_(
                WorkspaceLeaseAcquisition.result_error_code == STARTING,
                and_(
                    WorkspaceLeaseAcquisition.result_error_code == FAILED,
                    WorkspaceLeaseAcquisition.created_at >= now - timedelta(days=1),
                ),
            ),
            hospital_scope_filter(user_id, RemoteEnvironment.hospital_id),
        )
        .order_by(WorkspaceLeaseAcquisition.created_at.desc())
        .limit(50)
    )
    result = []
    for request_id, environment_id, name, deadline, code in rows:
        state: Literal["STARTING", "CHECK_REQUIRED", "FAILED"] = "STARTING"
        if code == FAILED:
            state = "FAILED"
        elif deadline <= now:
            state = "CHECK_REQUIRED"
        result.append(WorkspaceWakeResponse(
            request_id=request_id, remote_environment_id=environment_id,
            environment_name=name, state=state,
            **network_progress(session, request_id, code == STARTING),
        ))
    return result


_HISTORY_TIMESTAMP_PATTERN = (
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(\.[0-9]{1,6})?(Z|[+-](0[0-9]|1[0-9]|2[0-3]):[0-5][0-9])$"
)
_HISTORY_TIMESTAMP_ADAPTER = TypeAdapter(AwareDatetime)


def _history_utc_boundary(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        instant = _HISTORY_TIMESTAMP_ADAPTER.validate_python(value)
        boundary = instant.astimezone(timezone.utc).replace(tzinfo=None)
        if boundary.date() >= MYSQL_DATETIME_MIN_DATE:
            return boundary
    except (ValueError, OverflowError):
        pass
    raise AppError(
        "INVALID_LEASE_FILTER",
        "ended timestamp filters must resolve to MySQL DATETIME values in UTC",
        status_code=422,
    )


@router.get("/leases/mine", response_model=WorkspaceLeaseListResponse)
def list_my_leases(
    session: DBSession,
    user: CurrentUser,
    response: Response,
    offset: int = Query(default=0, ge=0, le=100_000),
    limit: int = Query(default=50, ge=1, le=100),
    scope: Literal["current", "history", "all"] | None = Query(default=None),
    status: Annotated[WorkspaceLeaseStatus | None, Query()] = None,
    ended_from: Annotated[date | None, Query()] = None,
    ended_to: Annotated[date | None, Query()] = None,
    ended_at_from: Annotated[str | None, Query(pattern=_HISTORY_TIMESTAMP_PATTERN)] = None,
    ended_at_before: Annotated[str | None, Query(pattern=_HISTORY_TIMESTAMP_PATTERN)] = None,
) -> WorkspaceLeaseListResponse:
    """List the caller's leases with an optional server-side lifecycle scope.

    ``scope`` is optional so older clients retain the historical all-leases
    response.  New clients must request ``current`` or ``history`` explicitly;
    the count is calculated from the scoped query before pagination.  History
    date filters use ``released_at`` in UTC: the lower date is inclusive and
    the upper date includes the full UTC calendar day. Alternatively, use
    timezone-qualified timestamps with an inclusive lower bound and exclusive
    upper bound. Calendar dates and timestamps cannot be combined. A terminal record with
    no actual end time remains visible without a date filter but cannot match
    a date range. Date filters accept the MySQL DATETIME calendar range
    1000-01-01 through 9999-12-31. Current includes unknown persisted states
    as diagnostic rows; history contains only known terminal states.
    """

    _no_store(response)
    uses_calendar_dates = ended_from is not None or ended_to is not None
    uses_timestamps = ended_at_from is not None or ended_at_before is not None
    if uses_calendar_dates and uses_timestamps:
        raise AppError(
            "INVALID_LEASE_FILTER",
            "ended calendar dates and timestamp bounds cannot be combined",
            status_code=422,
        )
    if ended_from is not None and ended_to is not None and ended_from > ended_to:
        raise AppError(
            "INVALID_LEASE_FILTER",
            "ended_from must not be later than ended_to",
            status_code=422,
        )
    if (ended_from is not None and ended_from < MYSQL_DATETIME_MIN_DATE) or (
        ended_to is not None and ended_to < MYSQL_DATETIME_MIN_DATE
    ):
        raise AppError(
            "INVALID_LEASE_FILTER",
            "ended date filters must be between 1000-01-01 and 9999-12-31",
            status_code=422,
        )
    if scope == "current" and (
        status in HISTORY_LEASE_STATUSES or uses_calendar_dates or uses_timestamps
    ):
        raise AppError(
            "INVALID_LEASE_FILTER",
            "current scope only accepts current lease statuses and no ended date range",
            status_code=422,
        )
    if scope == "history" and status in CURRENT_LEASE_STATUSES:
        raise AppError(
            "INVALID_LEASE_FILTER",
            "history scope only accepts terminal lease statuses",
            status_code=422,
        )
    utc_from = _history_utc_boundary(ended_at_from)
    utc_before = _history_utc_boundary(ended_at_before)
    if utc_from is not None and utc_before is not None and utc_from >= utc_before:
        raise AppError(
            "INVALID_LEASE_FILTER",
            "ended_at_from must be earlier than ended_at_before",
            status_code=422,
        )

    filters = [WorkspaceLease.user_id == user.id]
    if scope == "current":
        # status is nullable=False, so NOT IN has no NULL fall-through here;
        # it deliberately includes only persisted values outside the known
        # enum as diagnostic UNKNOWN rows.
        filters.append(
            or_(
                WorkspaceLease.status.in_(CURRENT_LEASE_STATUSES),
                WorkspaceLease.status.not_in(KNOWN_LEASE_STATUSES),
            )
        )
    elif scope == "history":
        filters.append(WorkspaceLease.status.in_(HISTORY_LEASE_STATUSES))
    if status is not None:
        filters.append(WorkspaceLease.status == status)
    if ended_from is not None:
        filters.append(WorkspaceLease.released_at >= _utc_day_start(ended_from))
    if ended_to is not None:
        if ended_to == date.max:
            # date.max has no representable following day; use its inclusive
            # end instead of overflowing while preserving the full-day range.
            filters.append(WorkspaceLease.released_at <= _utc_day_end(ended_to))
        else:
            filters.append(
                WorkspaceLease.released_at < _utc_day_start(ended_to + timedelta(days=1))
            )
    if utc_from is not None:
        filters.append(WorkspaceLease.released_at >= utc_from)
    if utc_before is not None:
        filters.append(WorkspaceLease.released_at < utc_before)
    total = session.scalar(select(func.count(WorkspaceLease.id)).where(*filters))
    if scope == "history":
        order_by = (
            func.coalesce(WorkspaceLease.released_at, WorkspaceLease.started_at).desc(),
            WorkspaceLease.id.desc(),
        )
    else:
        order_by = (WorkspaceLease.started_at.desc(), WorkspaceLease.id.desc())
    lease_query = (
        select(WorkspaceLease)
        .options(
            selectinload(WorkspaceLease.remote_environment).selectinload(
                RemoteEnvironment.hospital
            ),
            selectinload(WorkspaceLease.workspace_instance),
        )
        .where(*filters)
        .order_by(*order_by)
        .offset(offset)
        .limit(limit)
    )
    try:
        leases: list[Any] = list(session.scalars(lease_query).all())
    except LookupError:
        # SQLAlchemy's SAEnum raises while materializing an unknown persisted
        # value. Retry through the casted read-only projection so current /
        # history / all retain the same count and pagination contract.
        session.rollback()
        leases = _lease_read_projections(
            session,
            filters=filters,
            order_by=order_by,
            offset=offset,
            limit=limit,
        )
    hospital_ids = {
        lease.remote_environment.hospital_id
        for lease in leases
        if lease.remote_environment is not None
    }
    now = datetime.now(timezone.utc)
    scope_enforced = hospital_access_enforced()
    hospital_rows = (
        session.execute(
            select(Hospital.id, and_(*hospital_detail_visibility(user.role))).where(
                Hospital.id.in_(hospital_ids), hospital_scope_filter(user.id, Hospital.id, at=now)
            )
        ).all()
        if hospital_ids
        else []
    )
    accessible_hospital_ids = {identifier for identifier, _visible in hospital_rows}
    navigation_hospital_ids = {identifier for identifier, visible in hospital_rows if visible}
    redacted_lease_ids = {
        lease.id
        for lease in leases
        if scope_enforced
        and (
            lease.remote_environment is None
            or lease.remote_environment.hospital_id not in accessible_hospital_ids
        )
    }
    historical_bindings = bindings.lease_binding_snapshots(
        session, [lease for lease in leases if lease.id not in redacted_lease_ids]
    )
    from app.collaboration.service import collaboration_available

    return WorkspaceLeaseListResponse(
        wake_requests=(
            _my_wake_requests(session, user.id) if scope == "current" and offset == 0 else []
        ),
        items=[
            _lease_response(
                lease,
                historical_binding=historical_bindings.get(lease.id),
                navigation_hospital_ids=navigation_hospital_ids,
                hospital_access_revoked=lease.id in redacted_lease_ids,
                can_collaborate=(
                    lease.id not in redacted_lease_ids
                    and isinstance(lease, WorkspaceLease)
                    and user.role == UserRole.OPERATOR
                    and lease.user_id == user.id
                    and collaboration_available(session, lease)
                ),
            )
            for lease in leases
        ],
        offset=offset,
        limit=limit,
        total=int(total or 0),
        freshness=api_freshness(*(lease.updated_at for lease in leases)),
    )


def _disconnected_desktop_exit_state(session: Session, lease_id: UUID) -> DesktopExitState:
    latest = session.scalar(
        select(RemoteSession)
        .where(RemoteSession.lease_id == lease_id)
        .order_by(RemoteSession.connected_at.desc(), RemoteSession.id.desc())
        .limit(1)
    )
    if latest is None or latest.disconnected_at is None:
        return "reconnectable"
    collaboration = session.scalar(
        select(WorkspaceCollaboration)
        .where(
            WorkspaceCollaboration.lease_id == lease_id,
            WorkspaceCollaboration.remote_session_id == latest.id,
            or_(
                WorkspaceCollaboration.state == "stopping",
                (WorkspaceCollaboration.state == "closed")
                & or_(
                    WorkspaceCollaboration.release_after_close.is_(True),
                    WorkspaceCollaboration.close_witness_id.is_not(None),
                ),
            ),
        )
        .order_by(WorkspaceCollaboration.created_at.desc(), WorkspaceCollaboration.id.desc())
        .limit(1)
    )
    if collaboration is not None:
        if collaboration.state == "stopping" or collaboration.release_after_close:
            return "ending"
        # finish_closure keeps a prior ordinary disconnect reason when that
        # receipt won the race. Its own close witness still proves the end.
        return "collaboration_ended_reconnectable"
    if latest.disconnect_reason == "COLLABORATION_CLOSED":
        return "collaboration_ended_reconnectable"
    return "reconnectable"


@router.get(
    "/leases/{lease_id}/desktop-exit",
    response_model=DesktopExitResponse,
    response_model_exclude_none=True,
)
def desktop_exit_status(
    lease_id: Annotated[UUID, Path()],
    response: Response,
    session: DBSession,
    actor: DesktopAuth,
    collaboration_id: Annotated[UUID | None, Query()] = None,
    include_expiry: Annotated[bool, Query()] = False,
) -> DesktopExitResponse:
    """Return only confirmed lifecycle facts for the desktop's own participant."""

    auth, user = actor
    lease = session.get(WorkspaceLease, lease_id)
    guest_collaboration = None
    if collaboration_id is not None:
        guest_collaboration = session.scalar(
            select(WorkspaceCollaboration).where(
                WorkspaceCollaboration.id == collaboration_id,
                WorkspaceCollaboration.lease_id == lease_id,
                WorkspaceCollaboration.guest_user_id == user.id,
                WorkspaceCollaboration.guest_auth_session_id == auth.id,
            )
        )
        authorized = guest_collaboration is not None
    else:
        authorized = lease is not None and lease.user_id == user.id

    if lease is None or not authorized:
        raise AppError("DESKTOP_NOT_FOUND", "Desktop not found", status_code=404)

    _no_store(response)
    terminal = DESKTOP_TERMINAL_LEASE_STATES.get(lease.status)
    if terminal is not None:
        return DesktopExitResponse(state=terminal)
    if guest_collaboration is not None and guest_collaboration.guest_left_at is not None:
        return DesktopExitResponse(state="collaboration_ended")
    if not _lease_hospital_access_allowed(session, lease, lease.user_id):
        return DesktopExitResponse(state="ending")
    if lease.status == WorkspaceLeaseStatus.RELEASING or lease.disconnect_requested_at is not None:
        return DesktopExitResponse(state="ending")
    if guest_collaboration is not None:
        if guest_collaboration.state == "closed":
            return DesktopExitResponse(
                state="ending" if guest_collaboration.release_after_close else "collaboration_ended"
            )
        if guest_collaboration.state == "stopping":
            return DesktopExitResponse(state="ending")
    else:
        if lease.status == WorkspaceLeaseStatus.DISCONNECTED:
            return DesktopExitResponse(state=_disconnected_desktop_exit_state(session, lease_id))
        collaboration = open_collaboration(session, lease.id)
        if collaboration is not None and collaboration.state == "stopping":
            return DesktopExitResponse(state="ending")

    if (
        include_expiry
        and lease.status in (WorkspaceLeaseStatus.LEASED, WorkspaceLeaseStatus.IN_USE)
        and (guest_collaboration is None or guest_collaboration.state == "active")
    ):
        observed_at = utcnow()
        if lease.expected_end_at > observed_at:
            return DesktopExitResponse(
                state="active",
                lease_expiry=DesktopLeaseExpiry(
                    server_time=observed_at,
                    expected_end_at=lease.expected_end_at,
                    can_renew=guest_collaboration is None,
                ),
            )
    return DesktopExitResponse(state="active")


@router.post("/leases/{lease_id}/renew", response_model=WorkspaceLeaseResponse)
def renew(
    payload: LeaseRenewRequest,
    lease_id: Annotated[UUID, Path()],
    request: Request,
    session: DBSession,
    user: CurrentUser,
) -> WorkspaceLeaseResponse:
    lease = renew_lease(
        session,
        lease_id=lease_id,
        user_id=user.id,
        duration_minutes=payload.duration_minutes,
        idempotency_key=payload.idempotency_key,
        expected_end_at=payload.expected_end_at,
        source_ip=_source_ip(request),
    )
    return _owner_lease_response(session, lease, user.id)


@router.post("/leases/{lease_id}/release", response_model=WorkspaceLeaseResponse)
def release(
    lease_id: Annotated[UUID, Path()],
    request: Request,
    session: DBSession,
    user: CurrentUser,
    provider: ProxmoxProviderDependency,
) -> WorkspaceLeaseResponse:
    lease = release_lease(
        session,
        lease_id=lease_id,
        user_id=user.id,
        source_ip=_source_ip(request),
        proxmox_provider=provider,
    )
    return _owner_lease_response(session, lease, user.id)


@router.post("/leases/{lease_id}/disconnect", response_model=WorkspaceLeaseResponse)
def disconnect(
    payload: LeaseDisconnectRequest,
    lease_id: Annotated[UUID, Path()],
    request: Request,
    response: Response,
    session: DBSession,
    user: CurrentUser,
) -> WorkspaceLeaseResponse:
    result = disconnect_lease(
        session,
        lease_id=lease_id,
        user_id=user.id,
        idempotency_key=payload.idempotency_key,
        source_ip=_source_ip(request),
    )
    _no_store(response)
    return _owner_lease_response(session, result, user.id)


@router.post("/leases/{lease_id}/launch", response_model=GuacamoleLaunchResponse)
def launch(
    payload: GuacamoleLaunchRequest,
    lease_id: Annotated[UUID, Path()],
    request: Request,
    response: Response,
    session: DBSession,
    user: CurrentUser,
    provider: GuacamoleProviderDependency,
    proxmox_provider: ProxmoxProviderDependency,
) -> GuacamoleLaunchResponse:
    result = _launch_response(
        launch_lease(
            session,
            lease_id=lease_id,
            user_id=user.id,
            idempotency_key=payload.idempotency_key,
            provider=provider,
            proxmox_provider=proxmox_provider,
            source_ip=_source_ip(request),
        )
    )
    _no_store(response)
    return result


@router.post(
    "/guacamole/events/connect",
    response_model=GuacamoleEventResponse,
    dependencies=[Depends(require_guacamole_event)],
)
def guacamole_connect_event(
    payload: GuacamoleConnectEvent,
    request: Request,
    response: Response,
    session: DBSession,
) -> GuacamoleEventResponse:
    from app.core.config import get_settings

    if get_settings().environment.lower() in {"controlled", "production"} and (
        payload.event_id is None or payload.event_type != "CONNECT"
    ):
        raise AppError("EVENT_SCHEMA_VERSION_REQUIRED", "v1 event schema is required", 422)
    result = _event_response(
        record_connect_event(
            session,
            lease_id=payload.lease_id,
            connection_id=payload.connection_id,
            launch_reference=payload.launch_reference,
            guacamole_session_id=payload.guacamole_session_id,
            source_ip=_source_ip(request),
            event_id=payload.event_id,
            ticket_digest=payload.ticket_digest,
            browser_session_digest=payload.browser_session_digest,
            canonicalization_version=payload.canonicalization_version,
            payload_sha256=payload.payload_sha256,
        )
    )
    _no_store(response)
    return result


@router.post(
    "/guacamole/launch-authorizations",
    response_model=GuacamoleAuthorizeResponse,
    dependencies=[Depends(require_guacamole_control)],
)
def guacamole_authorize(
    payload: GuacamoleAuthorizeRequest,
    response: Response,
    session: DBSession,
) -> GuacamoleAuthorizeResponse:
    authorization_result: GuacamoleAuthorizationResult = authorize_launch_claim(
        session,
        endpoint_contract=payload.endpoint_contract,
        lease_id=payload.lease_id,
        launch_reference=payload.launch_reference,
        redeem_attempt_id=payload.redeem_attempt_id,
        operation=payload.operation,
    )
    response_model = GuacamoleAuthorizeResponse(
        authorization_id=authorization_result.claim.id,
        lease_id=authorization_result.lease.id,
        launch_reference=authorization_result.intent.launch_reference,
        operation=authorization_result.claim.operation,
        lease_status=authorization_result.lease.status,
        expires_at=authorization_result.intent.expires_at,
        connected_expires_at=authorization_result.lease.expected_end_at,
        claim_expires_at=authorization_result.claim.claim_expires_at,
        file_upload_enabled=bool(authorization_result.lease.file_upload_enabled),
        file_download_enabled=bool(authorization_result.lease.file_download_enabled),
        file_transfer_label=derive_policy_label(
            bool(authorization_result.lease.file_upload_enabled),
            bool(authorization_result.lease.file_download_enabled),
        ),
        file_transfer_drive_name=DRIVE_NAME,
        file_transfer_drive_path=(
            str(policy_path_for_lease(authorization_result.lease))
            if authorization_result.lease.file_upload_enabled
            or authorization_result.lease.file_download_enabled
            else None
        ),
        file_transfer_create_drive_path=True,
        # A missing singleton is a fail-closed response for the extension.  A
        # fully migrated database always has the explicit global row.
        file_transfer_kill_switch_enabled=(
            bool(global_setting.kill_switch_enabled)
            if (global_setting := session.get(FileTransferSetting, GLOBAL_SETTING_ID)) is not None
            else True
        ),
    )
    _no_store(response)
    return response_model


@router.post(
    "/guacamole/transfer-policy",
    response_model=GuacamoleTransferPolicyResponse,
    dependencies=[Depends(require_guacamole_control)],
)
def guacamole_transfer_policy(
    payload: GuacamoleTransferPolicyRequest,
    response: Response,
    session: DBSession,
) -> GuacamoleTransferPolicyResponse:
    """Return the lease-frozen extension policy over the control channel.

    This endpoint is server-to-server only.  It is intentionally separate
    from browser responses so the host path, lease identity, and catalog
    remain outside the browser trust boundary.
    """

    context = resolve_transfer_launch_context(
        session,
        lease_id=payload.lease_id,
        launch_reference=payload.launch_reference,
    )
    lease = context.lease
    require_lease_hospital_access(session, lease)
    upload = bool(lease.file_upload_enabled)
    download = bool(lease.file_download_enabled)
    setting = session.get(FileTransferSetting, GLOBAL_SETTING_ID)
    return_model = GuacamoleTransferPolicyResponse(
        file_upload_enabled=upload,
        file_download_enabled=download,
        file_transfer_label=derive_policy_label(upload, download),
        file_transfer_drive_name=DRIVE_NAME,
        file_transfer_drive_path=(
            str(policy_path_for_lease(lease)) if upload or download else None
        ),
        file_transfer_create_drive_path=True,
        file_transfer_kill_switch_enabled=bool(setting.kill_switch_enabled) if setting else True,
    )
    _no_store(response)
    return return_model


@router.post(
    "/guacamole/transfer-status",
    response_model=GuacamoleTransferStatusResponse,
    dependencies=[Depends(require_guacamole_control)],
)
def guacamole_transfer_status(
    payload: GuacamoleTransferPolicyRequest,
    response: Response,
    session: DBSession,
) -> GuacamoleTransferStatusResponse:
    """Return the current, versioned transfer gate for one live launch."""

    context = resolve_transfer_launch_context(
        session,
        lease_id=payload.lease_id,
        launch_reference=payload.launch_reference,
    )
    lease = context.lease

    setting = session.get(FileTransferSetting, GLOBAL_SETTING_ID)
    now = datetime.now(timezone.utc)
    scope: Literal["LEASE", "GLOBAL"]
    if setting is None:
        state_version = 0
        kill_switch_enabled = True
        allowed = False
        reason_code = "GLOBAL_TRANSFER_STATE_UNAVAILABLE"
        scope = "GLOBAL"
    else:
        try:
            state_version = int(setting.state_version)
        except (TypeError, ValueError, OverflowError):
            state_version = 0
            kill_switch_enabled = True
            allowed = False
            reason_code = "GLOBAL_TRANSFER_STATE_UNAVAILABLE"
            scope = "GLOBAL"
        else:
            kill_switch_enabled = bool(setting.kill_switch_enabled)
            if state_version < 0 or state_version > MAX_TRANSFER_STATE_VERSION:
                state_version = 0
                kill_switch_enabled = True
                allowed = False
                reason_code = "GLOBAL_TRANSFER_STATE_UNAVAILABLE"
                scope = "GLOBAL"
            elif kill_switch_enabled:
                allowed = False
                reason_code = "GLOBAL_TRANSFER_DISABLED"
                scope = "GLOBAL"
            elif not _lease_hospital_access_allowed(session, lease):
                allowed = False
                reason_code = "HOSPITAL_ACCESS_REVOKED"
                scope = "LEASE"
            elif not (lease.file_upload_enabled or lease.file_download_enabled):
                allowed = False
                reason_code = "FILE_TRANSFER_NOT_ENABLED"
                scope = "LEASE"
            else:
                allowed = True
                reason_code = "OK"
                # A healthy response includes the current global setting and
                # therefore is the explicit process-wide recovery proof used
                # by the extension after a transient status outage.  Keep
                # lease-only denials above scoped to the affected lease; do
                # not turn every response into a global assertion.
                scope = "GLOBAL"
    result = GuacamoleTransferStatusResponse(
        contract_version="v1",
        scope=scope,
        kill_switch_enabled=kill_switch_enabled,
        state_version=state_version,
        lease_transfer_allowed=allowed,
        lease_status=lease.status,
        reason_code=reason_code,
        observed_at=now,
    )
    _no_store(response)
    return result


@router.post(
    "/guacamole/launch-authorizations/{authorization_id}/commit",
    response_model=GuacamoleCommitResponse,
    dependencies=[Depends(require_guacamole_control)],
)
def guacamole_commit(
    payload: GuacamoleCommitRequest,
    authorization_id: Annotated[UUID, Path()],
    response: Response,
    session: DBSession,
) -> GuacamoleCommitResponse:
    result: GuacamoleAuthorizationResult = commit_launch_claim(
        session,
        endpoint_contract=payload.endpoint_contract,
        authorization_id=authorization_id,
        lease_id=payload.lease_id,
        launch_reference=payload.launch_reference,
        browser_session_digest=payload.browser_session_digest,
    )
    response_model = GuacamoleCommitResponse(
        authorization_id=result.claim.id,
        lease_id=result.lease.id,
        launch_reference=result.intent.launch_reference,
        status=result.claim.state,
        expires_at=result.intent.expires_at,
    )
    _no_store(response)
    return response_model


@router.post(
    "/guacamole/events/disconnect",
    response_model=GuacamoleDisconnectResponse,
    dependencies=[Depends(require_guacamole_event)],
)
def guacamole_disconnect_event(
    payload: GuacamoleDisconnectEvent,
    request: Request,
    response: Response,
    session: DBSession,
    provider: ProxmoxProviderDependency,
) -> GuacamoleDisconnectResponse:
    from app.core.config import get_settings

    if get_settings().environment.lower() in {"controlled", "production"} and (
        payload.event_id is None or payload.event_type != "DISCONNECT"
    ):
        raise AppError("EVENT_SCHEMA_VERSION_REQUIRED", "v1 event schema is required", 422)
    result: GuacamoleDisconnectResult = record_disconnect_event(
        session,
        lease_id=payload.lease_id,
        guacamole_session_id=payload.guacamole_session_id,
        disconnect_reason=payload.disconnect_reason,
        source_ip=_source_ip(request),
        proxmox_provider=provider,
        event_id=payload.event_id,
        connection_id=payload.connection_id,
        launch_reference=payload.launch_reference,
        ticket_digest=payload.ticket_digest,
        browser_session_digest=payload.browser_session_digest,
        canonicalization_version=payload.canonicalization_version,
        payload_sha256=payload.payload_sha256,
    )
    response_model = GuacamoleDisconnectResponse(
        lease_id=result.lease.id,
        workspace_instance_id=result.lease.workspace_instance_id,
        remote_session_id=result.remote_session.id,
        status=result.lease.status,
        disconnect_requested_at=result.lease.disconnect_requested_at,
        expires_at=result.lease.expected_end_at,
        replayed=result.replayed,
        accepted_release_generation=result.accepted_release_generation,
        current_release_generation=result.current_release_generation,
    )
    _no_store(response)
    return response_model


@router.post("/leases/{lease_id}/force-release", response_model=WorkspaceLeaseResponse)
def force_release(
    payload: ForceReleaseRequest,
    lease_id: Annotated[UUID, Path()],
    request: Request,
    session: DBSession,
    admin: AdminUser,
    provider: ProxmoxProviderDependency,
) -> WorkspaceLeaseResponse:
    return _lease_response(
        release_lease(
            session,
            lease_id=lease_id,
            user_id=admin.id,
            force=True,
            release_reason=payload.reason,
            source_ip=_source_ip(request),
            proxmox_provider=provider,
        )
    )


__all__ = ["router"]
