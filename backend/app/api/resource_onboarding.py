"""Administrator resource-onboarding API.

The public API persists only the operation reservation and non-secret state.
Credentials are validated in memory and sent once through the bounded Unix
socket client; no request, response, audit, or exception contains them.
"""

from __future__ import annotations

import ipaddress
import re
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from pydantic import ConfigDict, Field, SecretStr, field_validator, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.auth import require_admin
from app.api.dependencies import get_db
from app.api.errors import AppError
from app.api.schema import ApiModel
from app.core.config import Settings, get_settings
from app.db.models import (
    ResourceOnboardingOperation,
    User,
    WorkspaceInstance,
    WorkspaceLease,
)
from app.onboarding_contract import (
    MAX_REQUEST_BYTES,
    PROTOCOL_VERSION,
    PUBLIC_CERTIFICATE_POLICIES,
    PUBLIC_STATUSES,
    REASON_CODES,
    OnboardingMode,
    OnboardingStage,
    certificate_exception_approval,
    site_certificate_policy,
)
from app.proxmox.provider import ProxmoxProvider, ProxmoxProviderError
from app.registration_source import SourceError, active_source, configuration_identity
from app.workspaces.assets import WINDOWS_ASSET_INVENTORY_POOL_ID
from app.workspaces.onboarding import (
    ACTIVE_LEASE_STATUSES,
    apply_host_projection,
    confirm_operation,
    create_operation,
    lock_maintenance_fence,
    operation_projection,
    require_connection_update_target,
    submit_credentials,
)
from app.workspaces.onboarding_rpc import OnboardingRpcClient, OnboardingRpcError
from app.workspaces.registration import connection_update_source

router = APIRouter(prefix="/api/v1/admin/resource-onboarding", tags=["resource-onboarding"])
DBSession = Annotated[Session, Depends(get_db)]
AdminUser = Annotated[User, Depends(require_admin)]
SettingsDependency = Annotated[Settings, Depends(get_settings)]


def get_onboarding_proxmox_provider() -> ProxmoxProvider:
    from app.proxmox.provider import HttpProxmoxProvider

    return HttpProxmoxProvider(get_settings())


ProxmoxProviderDependency = Annotated[
    ProxmoxProvider, Depends(get_onboarding_proxmox_provider)
]


def _reject_control_chars(value: str, *, field: str, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value):
        raise ValueError(f"{field} is invalid")
    if len(value) > 255 or "\x00" in value or "\r" in value or "\n" in value:
        raise ValueError(f"{field} is invalid")
    return value


def _clean_text(value: str, *, field: str) -> str:
    value = _reject_control_chars(value, field=field).strip()
    if not value:
        raise ValueError(f"{field} is invalid")
    return value


class CreateCredentials(ApiModel):
    model_config = ConfigDict(extra="forbid")

    hostname: str = Field(min_length=1, max_length=255)
    port: int = Field(ge=1, le=65535, strict=True)
    username: str = Field(min_length=1, max_length=255)
    password: SecretStr
    domain: str | None

    @field_validator("hostname", "username")
    @classmethod
    def validate_identity(cls, value: str, info: Any) -> str:
        return _clean_text(value, field=info.field_name)

    @field_validator("domain")
    @classmethod
    def validate_domain(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = _reject_control_chars(value, field="domain", allow_empty=True).strip()
        return value or None

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: SecretStr) -> SecretStr:
        secret = value.get_secret_value()
        if not secret or "\x00" in secret or "\r" in secret or "\n" in secret:
            raise ValueError("password is invalid")
        return value


class UpdateCredentials(ApiModel):
    model_config = ConfigDict(extra="forbid")

    password: SecretStr | None = None
    hostname: str | None = Field(default=None, min_length=1, max_length=255)
    port: int | None = Field(default=None, ge=1, le=65535, strict=True)
    revision: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    username_action: Literal["KEEP", "SET"]
    username: str | None = Field(default=None, max_length=255)
    domain_action: Literal["KEEP", "SET", "CLEAR"]
    domain: str | None = Field(default=None, max_length=255)

    @field_validator("hostname")
    @classmethod
    def validate_address(cls, value: str | None) -> str | None:
        if value is None:
            return None
        host = _clean_text(value, field="hostname")
        if "%" in host:
            raise ValueError("Invalid host")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            if (
                len(host) > 253
                or re.fullmatch(r"[0-9.]+", host)
                or not all(
                    re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
                    for label in host.split(".")
                )
            ):
                raise ValueError("Invalid host") from None
        return host

    @field_validator("username")
    @classmethod
    def validate_username(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _clean_text(value, field="username")

    @field_validator("domain")
    @classmethod
    def validate_domain(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _reject_control_chars(value, field="domain", allow_empty=True).strip()

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None or not value.get_secret_value():
            return None
        secret = value.get_secret_value()
        if len(secret) > 4096 or any(char in secret for char in "\x00\r\n"):
            raise ValueError("password is invalid")
        return value

    @model_validator(mode="after")
    def validate_actions(self) -> UpdateCredentials:
        if not self.revision and (
            self.hostname is not None or self.port is not None or self.password is None
        ):
            raise ValueError("Read the current connection before editing")
        if (
            self.password is None
            and self.hostname is None
            and self.port is None
            and self.username_action == "KEEP"
            and self.domain_action == "KEEP"
        ):
            raise ValueError("Select a connection field to change")
        if self.username_action == "SET" and self.username is None:
            raise ValueError("username is required when username_action is SET")
        if self.username_action == "KEEP" and self.username is not None:
            raise ValueError("username must be omitted when username_action is KEEP")
        if self.domain_action == "SET" and not self.domain:
            raise ValueError("domain is required when domain_action is SET")
        if self.domain_action != "SET" and self.domain is not None:
            raise ValueError("domain must be omitted unless domain_action is SET")
        return self


class ResourceOnboardingCreateRequest(ApiModel):
    model_config = ConfigDict(extra="forbid")

    operation_key: UUID
    mode: OnboardingMode
    vm_power_enabled: bool = Field(default=True, strict=True)
    proxmox_node: str | None = Field(default=None, max_length=128)
    proxmox_vm_id: int | None = Field(default=None, ge=0, le=2**31 - 1, strict=True)
    pve_selection_marker: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    pool_id: UUID | None = None
    dedicated_environment_id: UUID | None = None
    compatibility_key: str | None = Field(default=None, max_length=255)
    pool_config_version: str | None = Field(default=None, min_length=64, max_length=64)
    instance_id: UUID | None = None
    retry_of: UUID | None = None
    credentials: CreateCredentials | UpdateCredentials

    @field_validator("operation_key", "retry_of", "pool_id", "dedicated_environment_id", "instance_id", mode="before")
    @classmethod
    def canonical_uuid(cls, value: object) -> object:
        if value is None or isinstance(value, UUID):
            return value
        if not isinstance(value, str) or value != value.strip() or value != value.lower():
            raise ValueError("UUID must use canonical lowercase text")
        parsed = UUID(value)
        if str(parsed) != value:
            raise ValueError("UUID must use canonical lowercase text")
        return parsed

    @field_validator("proxmox_node")
    @classmethod
    def clean_node(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _clean_text(value, field="proxmox_node")

    @field_validator("compatibility_key")
    @classmethod
    def clean_compatibility_key(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _clean_text(value, field="compatibility_key")

    @model_validator(mode="after")
    def validate_mode_contract(self) -> ResourceOnboardingCreateRequest:
        if self.mode == OnboardingMode.CREATE:
            if not isinstance(self.credentials, CreateCredentials):
                raise ValueError("CREATE requires CREATE credentials")
            if self.proxmox_node is None or self.proxmox_vm_id is None:
                raise ValueError("CREATE requires a Proxmox target")
            if self.pve_selection_marker is None:
                raise ValueError("CREATE requires pve_selection_marker")
            if (self.pool_id is None) == (self.dedicated_environment_id is None):
                raise ValueError("CREATE requires exactly one assignment")
            if self.instance_id is not None:
                raise ValueError("CREATE cannot include instance_id")
        else:
            if self.proxmox_node is not None or self.proxmox_vm_id is not None:
                raise ValueError("The asset determines the target")
            if self.pve_selection_marker is not None:
                raise ValueError("The service determines the target version")
            if "vm_power_enabled" in self.model_fields_set:
                raise ValueError("CREDENTIAL_UPDATE cannot change power settings")
            if not isinstance(self.credentials, UpdateCredentials):
                raise ValueError("CREDENTIAL_UPDATE requires update credentials")
            if self.instance_id is None:
                raise ValueError("CREDENTIAL_UPDATE requires instance_id")
            if any(
                value is not None
                for value in (
                    self.pool_id,
                    self.dedicated_environment_id,
                    self.compatibility_key,
                    self.pool_config_version,
                )
            ):
                raise ValueError("CREDENTIAL_UPDATE cannot change assignment")
        return self


class ResourceOnboardingOperationResponse(ApiModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    operation_key: UUID
    mode: OnboardingMode
    status: str
    stage: str
    reason_code: str
    credentials_received: bool
    proxmox_node: str
    proxmox_vm_id: int
    pool_id: UUID | None
    dedicated_environment_id: UUID | None
    instance_id: UUID | None
    result_instance_id: UUID | None
    retry_of: UUID | None
    last_host_sequence: int
    backend_reachable: bool | None = None
    created_at: datetime
    updated_at: datetime


class ResourceOnboardingOperationListResponse(ApiModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ResourceOnboardingOperationResponse]
    offset: int
    limit: int
    total: int


class ResourceOnboardingCapabilitiesResponse(ApiModel):
    model_config = ConfigDict(extra="forbid")

    ready: bool
    available: bool
    available_modes: list[OnboardingMode]
    modes: list[OnboardingMode]
    certificate_policy: Literal["STRICT", "COMPANY_TEST_VM_EXCEPTION"]
    certificate_exception_approval: str | None
    rpc_version: int
    reason_code: str | None


def _body_size_guard(request: Request) -> None:
    value = request.headers.get("content-length")
    if value is not None:
        try:
            if int(value) > MAX_REQUEST_BYTES:
                raise AppError("REQUEST_TOO_LARGE", "Request body is too large", 413)
        except ValueError:
            raise AppError("INVALID_INPUT", "Request body is invalid", 422) from None


def _response(
    operation: ResourceOnboardingOperation,
    *,
    backend_reachable: bool | None = None,
) -> ResourceOnboardingOperationResponse:
    projection = operation_projection(operation)
    return ResourceOnboardingOperationResponse(
        id=projection["id"],
        operation_key=UUID(projection["operation_key"]),
        mode=OnboardingMode(projection["mode"]),
        status=projection["status"],
        stage=projection["stage"],
        reason_code=projection["reason_code"],
        credentials_received=projection["credentials_received"],
        proxmox_node=projection["proxmox_node"],
        proxmox_vm_id=projection["proxmox_vm_id"],
        pool_id=projection["pool_id"],
        dedicated_environment_id=projection["dedicated_environment_id"],
        instance_id=projection["instance_id"],
        result_instance_id=projection["result_instance_id"],
        retry_of=projection["retry_of"],
        last_host_sequence=projection["last_host_sequence"],
        backend_reachable=backend_reachable,
        created_at=projection["created_at"],
        updated_at=projection["updated_at"],
    )


def _ensure_feature(settings: Settings) -> None:
    if not settings.resource_onboarding_enabled:
        raise AppError("FEATURE_DISABLED", "Resource onboarding is unavailable", 503)


def _trusted_policy_projection(settings: Settings) -> dict[str, str | None]:
    """Derive the effective site policy from typed config and active source."""

    policy = site_certificate_policy(
        settings.company_test_rdp_certificate_exception_enabled
    )
    marker: str | None = None
    if settings.registration_enabled:
        try:
            marker = active_source(
                settings.registration_source_json, settings.registration_enabled
            ).marker
        except SourceError:
            # Capabilities remain a safe read, but the identity is omitted so
            # a new policy cannot claim source consistency without a source.
            marker = None
    return {
        "certificate_policy": policy,
        "certificate_exception_approval": certificate_exception_approval(policy),
        "source_version_marker": marker,
        "configuration_identity": configuration_identity(
            marker, settings.company_test_rdp_certificate_exception_enabled
        ),
    }


def _root_policy_matches(
    settings: Settings, probe: dict[str, Any], expected: dict[str, str | None]
) -> bool:
    """Fail closed when a live root projection disagrees with API config."""

    expected_policy = expected["certificate_policy"]
    expected_approval = expected["certificate_exception_approval"]
    expected_marker = expected["source_version_marker"]
    expected_identity = expected["configuration_identity"]
    has_policy = "certificate_policy" in probe
    has_approval = "certificate_exception_approval" in probe
    has_enabled = "company_test_rdp_certificate_exception_enabled" in probe
    if settings.company_test_rdp_certificate_exception_enabled:
        if not (has_policy and has_approval and has_enabled):
            return False
        if not settings.registration_enabled or expected_marker is None or expected_identity is None:
            return False
        if "source_version_marker" not in probe or "configuration_identity" not in probe:
            return False
    if has_policy and probe.get("certificate_policy") not in PUBLIC_CERTIFICATE_POLICIES:
        return False
    if has_policy and probe.get("certificate_policy") != expected_policy:
        return False
    if has_approval and probe.get("certificate_exception_approval") != expected_approval:
        return False
    if has_enabled and type(probe.get("company_test_rdp_certificate_exception_enabled")) is not bool:
        return False
    if has_enabled and probe.get("company_test_rdp_certificate_exception_enabled") != bool(
        settings.company_test_rdp_certificate_exception_enabled
    ):
        return False
    if "source_version_marker" in probe and probe.get("source_version_marker") != expected_marker:
        return False
    if "configuration_identity" in probe and probe.get("configuration_identity") != expected_identity:
        return False
    return True


def _credential_mapping(credentials: CreateCredentials | UpdateCredentials) -> dict[str, Any]:
    if isinstance(credentials, CreateCredentials):
        return {
            "hostname": credentials.hostname,
            "port": credentials.port,
            "username": credentials.username,
            "password": credentials.password.get_secret_value(),
            "domain": credentials.domain,
        }
    result: dict[str, Any] = {
        "username_action": credentials.username_action,
        "domain_action": credentials.domain_action,
    }
    if credentials.password is not None:
        result["password"] = credentials.password.get_secret_value()
    for key in ("revision", "hostname", "port"):
        value = getattr(credentials, key)
        if value is not None:
            result[key] = value
    if credentials.username_action == "SET":
        result["username"] = credentials.username
    if credentials.domain_action == "SET":
        result["domain"] = credentials.domain
    elif credentials.domain_action == "CLEAR":
        result["domain"] = None
    return result


class ConnectionProfile(ApiModel):
    instance_id: UUID
    editable: bool = False
    reason_code: str | None = None
    occupant_name: str | None = None
    hostname: str | None = None
    port: int | None = None
    username: str | None = None
    domain: str | None = None
    revision: str | None = None


def _connection_profile(
    session: Session, settings: Settings, instance_id: UUID
) -> ConnectionProfile:
    lock_maintenance_fence(session)
    instance = session.scalar(
        select(WorkspaceInstance)
        .where(WorkspaceInstance.id == instance_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if instance is None:
        raise AppError("WORKSPACE_NOT_FOUND", "Workspace instance not found", 404)
    occupant = session.scalar(
        select(User.name)
        .join(WorkspaceLease, WorkspaceLease.user_id == User.id)
        .where(
            WorkspaceLease.workspace_instance_id == instance_id,
            WorkspaceLease.status.in_(ACTIVE_LEASE_STATUSES),
        )
        .order_by(WorkspaceLease.started_at.desc())
        .limit(1)
    )
    if occupant is not None:
        return ConnectionProfile(
            instance_id=instance_id, reason_code="WORKSPACE_IN_USE", occupant_name=occupant
        )
    if not settings.resource_onboarding_enabled:
        return ConnectionProfile(instance_id=instance_id, reason_code="FEATURE_DISABLED")
    try:
        require_connection_update_target(session, instance)
        connection_update_source(session, instance)
    except AppError as exc:
        return ConnectionProfile(instance_id=instance_id, reason_code=exc.code)
    target = (
        instance.guacamole_connection_id or "",
        instance.proxmox_node,
        instance.proxmox_vm_id,
    )
    session.rollback()
    try:
        profile = OnboardingRpcClient(settings).connection(instance_id, *target)
    except OnboardingRpcError as exc:
        return ConnectionProfile(instance_id=instance_id, reason_code=exc.code)
    return ConnectionProfile(
        instance_id=instance_id,
        editable=True,
        hostname=profile["hostname"],
        port=profile["port"],
        username=profile["username"],
        domain=profile["domain"],
        revision=profile["revision"],
    )


@router.get("/instances/{instance_id}/connection", response_model=ConnectionProfile)
def connection_profile(
    instance_id: UUID,
    session: DBSession,
    settings: SettingsDependency,
    response: Response,
    _admin: AdminUser,
) -> ConnectionProfile:
    response.headers["Cache-Control"] = "no-store"
    return _connection_profile(session, settings, instance_id)


@router.get("/capabilities", response_model=ResourceOnboardingCapabilitiesResponse)
def capabilities(
    response: Response,
    settings: SettingsDependency,
    _admin: AdminUser,
) -> ResourceOnboardingCapabilitiesResponse:
    response.headers["Cache-Control"] = "no-store"
    modes = [OnboardingMode.CREATE, OnboardingMode.CREDENTIAL_UPDATE]
    trusted = _trusted_policy_projection(settings)
    if not settings.resource_onboarding_enabled:
        return ResourceOnboardingCapabilitiesResponse(
            ready=False,
            available=False,
            available_modes=[],
            modes=[],
            certificate_policy="STRICT",
            certificate_exception_approval=None,
            rpc_version=PROTOCOL_VERSION,
            reason_code="FEATURE_DISABLED",
        )
    rpc = OnboardingRpcClient(settings)
    try:
        probe = rpc.capabilities()
    except Exception:
        probe = {"available": False, "reason_code": "HOST_UNAVAILABLE"}
    available = bool(probe.get("available", True)) and rpc.enabled
    reason = None if available else str(probe.get("reason_code") or "HOST_UNAVAILABLE")
    if available and not _root_policy_matches(settings, probe, trusted):
        available = False
        reason = "CERTIFICATE_POLICY_MISMATCH"
    public_policy = trusted if available else {
        "certificate_policy": "STRICT",
        "certificate_exception_approval": None,
    }
    return ResourceOnboardingCapabilitiesResponse(
        ready=available,
        available=available,
        available_modes=modes if available else [],
        modes=modes if available else [],
        certificate_policy=public_policy["certificate_policy"],
        certificate_exception_approval=public_policy["certificate_exception_approval"],
        rpc_version=PROTOCOL_VERSION,
        reason_code=reason,
    )


@router.post(
    "/operations",
    response_model=ResourceOnboardingOperationResponse,
    status_code=202,
    dependencies=[Depends(_body_size_guard)],
)
def create_onboarding_operation(
    payload: ResourceOnboardingCreateRequest,
    request: Request,
    response: Response,
    session: DBSession,
    admin: AdminUser,
    settings: SettingsDependency,
    provider: ProxmoxProviderDependency,
) -> ResourceOnboardingOperationResponse:
    del request
    _ensure_feature(settings)
    actor_user_id = admin.id
    pve_selection_marker = payload.pve_selection_marker
    if payload.mode == OnboardingMode.CREATE and (
        payload.pool_id == WINDOWS_ASSET_INVENTORY_POOL_ID
        or settings.registration_enabled
        or settings.registration_source_json
    ):
        existing_id = session.scalar(
            select(ResourceOnboardingOperation.id).where(
                ResourceOnboardingOperation.actor_user_id == actor_user_id,
                ResourceOnboardingOperation.operation_key == str(payload.operation_key),
            )
        )
        if existing_id is None:
            try:
                source = active_source(
                    settings.registration_source_json, settings.registration_enabled
                )
            except SourceError:
                raise AppError(
                    "CATALOG_OPTION_SOURCE_UNAVAILABLE",
                    "Approved resource source is unavailable",
                    409,
                ) from None
            if any(
                item["proxmox_node"] == payload.proxmox_node
                and item["proxmox_vm_id"] == payload.proxmox_vm_id
                for item in source.declared
            ):
                raise AppError(
                    "REGISTRATION_CONFLICT",
                    "Use the existing approved RDP connection for this VM",
                    409,
                )
    if payload.mode == OnboardingMode.CREDENTIAL_UPDATE and pve_selection_marker is None:
        existing = session.scalar(
            select(ResourceOnboardingOperation)
            .where(
                ResourceOnboardingOperation.actor_user_id == admin.id,
                ResourceOnboardingOperation.operation_key == str(payload.operation_key),
            )
            .with_for_update()
        )
        if existing is not None:
            # Same public idempotency input reuses the server-frozen marker;
            # a terminal HMAC replay must not perform fresh PVE I/O or change
            # its metadata fingerprint because the VM status moved later.
            pve_selection_marker = existing.pve_selection_marker
            # Do not carry the FOR UPDATE transaction into submit_credentials;
            # the root socket call must be able to acquire the same row.
            session.rollback()
        else:
            # The browser does not carry a PVE marker for a credential
            # correction. Read the current VM before create_operation takes
            # its target lock; completion obtains a second fresh proof.
            from app.registration_source import selection_marker

            assert payload.instance_id is not None
            assert isinstance(payload.credentials, UpdateCredentials)
            instance = session.get(WorkspaceInstance, payload.instance_id)
            if instance is None:
                raise AppError("WORKSPACE_NOT_FOUND", "Workspace instance not found", 404)
            node = instance.proxmox_node
            vm_id = instance.proxmox_vm_id
            if payload.credentials.revision:
                current = _connection_profile(session, settings, payload.instance_id)
                if not current.editable:
                    raise AppError(
                        current.reason_code or "TARGET_CHANGED", "Connection unavailable", 409
                    )
                if current.revision != payload.credentials.revision:
                    raise AppError("SOURCE_CHANGED", "Reload connection settings", 409)
            session.rollback()
            try:
                snapshot = provider.get_vm_status(node, vm_id)
            except (ProxmoxProviderError, OSError, ValueError):
                raise AppError("TARGET_CHANGED", "Selected resource changed", 409) from None
            if (
                snapshot.node != node
                or snapshot.vm_id != vm_id
                or not isinstance(snapshot.name, str)
                or not snapshot.name
                or not hasattr(snapshot.status, "value")
            ):
                raise AppError("TARGET_CHANGED", "Selected resource changed", 409)
            pve_selection_marker = selection_marker(
                snapshot.node, snapshot.vm_id, snapshot.name, snapshot.status.value
            )
    operation = create_operation(
        session,
        actor_user_id=actor_user_id,
        operation_key=payload.operation_key,
        mode=payload.mode,
        proxmox_node=payload.proxmox_node,
        proxmox_vm_id=payload.proxmox_vm_id,
        pve_selection_marker=pve_selection_marker,
        pool_id=payload.pool_id,
        dedicated_environment_id=payload.dedicated_environment_id,
        compatibility_key=payload.compatibility_key,
        pool_config_version=payload.pool_config_version,
        instance_id=payload.instance_id,
        retry_of=payload.retry_of,
        vm_power_enabled=payload.vm_power_enabled,
        connection_revision=(
            payload.credentials.revision if isinstance(payload.credentials, UpdateCredentials)
            else None
        ),
    )
    rpc = OnboardingRpcClient(settings)
    operation = submit_credentials(
        session,
        operation_id=operation.id,
        credentials=_credential_mapping(payload.credentials),
        rpc=rpc,
    )
    response.headers["Cache-Control"] = "no-store"
    return _response(operation, backend_reachable=rpc.enabled)


@router.get("/operations", response_model=ResourceOnboardingOperationListResponse)
def list_onboarding_operations(
    session: DBSession,
    _admin: AdminUser,
    response: Response,
    offset: int = Query(default=0, ge=0, le=100_000),
    limit: int = Query(default=50, ge=1, le=100),
    instance_id: UUID | None = None,
) -> ResourceOnboardingOperationListResponse:
    filters = (ResourceOnboardingOperation.instance_id == instance_id,) if instance_id else ()
    total = int(session.scalar(select(func.count(ResourceOnboardingOperation.id)).where(*filters)) or 0)
    operations = session.scalars(
        select(ResourceOnboardingOperation)
        .where(*filters)
        .order_by(ResourceOnboardingOperation.created_at.desc(), ResourceOnboardingOperation.id.desc())
        .offset(offset)
        .limit(limit)
    ).all()
    response.headers["Cache-Control"] = "no-store"
    return ResourceOnboardingOperationListResponse(
        items=[_response(operation) for operation in operations],
        offset=offset,
        limit=limit,
        total=total,
    )


@router.get("/operations/{operation_id}", response_model=ResourceOnboardingOperationResponse)
def get_onboarding_operation(
    operation_id: Annotated[UUID, Path()],
    session: DBSession,
    _admin: AdminUser,
    response: Response,
    settings: SettingsDependency,
) -> ResourceOnboardingOperationResponse:
    operation = session.get(ResourceOnboardingOperation, operation_id)
    if operation is None:
        raise AppError("OPERATION_NOT_FOUND", "Onboarding operation was not found", 404)
    backend_reachable: bool | None = None
    if settings.resource_onboarding_enabled:
        rpc = OnboardingRpcClient(settings)
        # End the read-only ORM transaction before the bounded socket call.
        # The trusted projection is reconciled only after the network return,
        # where apply_host_projection reacquires the operation lock.
        session.rollback()
        try:
            probe = rpc.status(operation_id)
            backend_reachable = bool(probe.get("backend_reachable", True))
            if (
                probe.get("status") not in PUBLIC_STATUSES
                or probe.get("stage") not in {item.value for item in OnboardingStage}
                or probe.get("reason_code") not in REASON_CODES
                or type(probe.get("sequence")) is not int
                or probe["sequence"] < 0
            ):
                backend_reachable = False
                session.rollback()
                operation = session.get(ResourceOnboardingOperation, operation_id)
                if operation is None:
                    raise AppError("OPERATION_NOT_FOUND", "Onboarding operation was not found", 404)
                response.headers["Cache-Control"] = "no-store"
                return _response(operation, backend_reachable=backend_reachable)
            try:
                operation = apply_host_projection(
                    session,
                    operation_id=operation_id,
                    sequence=probe.get("sequence"),
                    status=probe.get("status"),
                    stage=probe.get("stage"),
                    reason_code=probe.get("reason_code"),
                    credentials_received=probe.get("credentials_received"),
                    confirmed_missing_input=(
                        probe.get("action") == "status" and probe.get("ok") is True
                        and probe.get("operation_id") == str(operation_id) and backend_reachable
                    ),
                )
                session.commit()
            except AppError as error:
                session.rollback()
                if error.code != "PROTOCOL_INVALID":
                    raise
                # A valid root poll can lag a committed terminal DB result;
                # malformed or stale projections never overwrite that result.
                operation = session.get(ResourceOnboardingOperation, operation_id)
                if operation is None:
                    raise AppError("OPERATION_NOT_FOUND", "Onboarding operation was not found", 404)
        except Exception:
            backend_reachable = False
            session.rollback()
            operation = session.get(ResourceOnboardingOperation, operation_id)
    response.headers["Cache-Control"] = "no-store"
    return _response(operation, backend_reachable=backend_reachable)


@router.post(
    "/operations/{operation_id}/resolve-input",
    response_model=ResourceOnboardingOperationResponse,
    dependencies=[Depends(_body_size_guard)],
)
def resolve_onboarding_input(
    operation_id: Annotated[UUID, Path()],
    session: DBSession,
    _admin: AdminUser,
    response: Response,
    settings: SettingsDependency,
) -> ResourceOnboardingOperationResponse:
    _ensure_feature(settings)
    rpc = OnboardingRpcClient(settings)
    operation = confirm_operation(session, operation_id=operation_id, rpc=rpc, resolve_input=True)
    response.headers["Cache-Control"] = "no-store"
    return _response(operation, backend_reachable=rpc.enabled)


@router.post(
    "/operations/{operation_id}/confirm",
    response_model=ResourceOnboardingOperationResponse,
    dependencies=[Depends(_body_size_guard)],
)
def confirm_onboarding_operation(
    operation_id: Annotated[UUID, Path()],
    session: DBSession,
    _admin: AdminUser,
    response: Response,
    settings: SettingsDependency,
) -> ResourceOnboardingOperationResponse:
    _ensure_feature(settings)
    rpc = OnboardingRpcClient(settings)
    operation = confirm_operation(
        session,
        operation_id=operation_id,
        rpc=rpc,
    )
    response.headers["Cache-Control"] = "no-store"
    return _response(operation, backend_reachable=rpc.enabled)


__all__ = ["router"]
