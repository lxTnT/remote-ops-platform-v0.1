"""One server-side C2 source and admission policy; legacy rows remain unchanged."""

from __future__ import annotations

import hashlib
import json
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, object_session

from app.api.errors import AppError
from app.core.config import Settings, get_settings
from app.db.models import (
    AuditLog,
    EnvironmentType,
    RemoteEnvironment,
    ResourceOnboardingOperation,
    ResourceOnboardingStage,
    ResourceOnboardingStatus,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspacePolicy,
    WorkspacePool,
    WorkspaceReuseStatus,
)
from app.onboarding_contract import CERTIFICATE_EXCEPTION_APPROVAL, CERTIFICATE_POLICIES
from app.proxmox.provider import ProxmoxProvider, ProxmoxProviderError, ProxmoxVmSnapshot
from app.registration_source import RegistrationSource, SourceError, active_source, selection_marker

EDITABLE_CONNECTION_STATES = frozenset(
    {
        WorkspaceInstanceStatus.AVAILABLE,
        WorkspaceInstanceStatus.MAINTENANCE,
        WorkspaceInstanceStatus.OFFLINE,
        WorkspaceInstanceStatus.ERROR,
    }
)


def connection_update_source(
    session: Session, instance: WorkspaceInstance
) -> tuple[RegistrationSource, str]:
    source = current_source()
    matches = [
        item for item in source.declared
        if item["connection_id"] == instance.guacamole_connection_id
        or (item["proxmox_node"], item["proxmox_vm_id"])
        == (instance.proxmox_node, instance.proxmox_vm_id)
    ]
    if (
        source.state != "ACTIVE"
        or len(matches) != 1
        or not source.permits(
            instance.proxmox_node, instance.proxmox_vm_id, instance.guacamole_connection_id or ""
        )
    ):
        raise AppError("SOURCE_CHANGED", "Approved resource mapping changed", 409)
    policy = matches[0]["certificate_policy"]
    if not _policy_assignment_allowed(
        session,
        certificate_policy=policy,
        pool_id=instance.pool_id,
        dedicated_environment_id=instance.dedicated_environment_id,
        settings=get_settings(),
    ):
        raise AppError("SOURCE_CHANGED", "Approved resource policy changed", 409)
    return source, policy


def pool_configuration_version(pool: WorkspacePool) -> str:
    """Return an opaque token for the current pool assignment configuration."""

    encoded = json.dumps(
        {
            "pool_id": str(pool.id),
            "pool_type": pool.pool_type,
            "updated_at": pool.updated_at.isoformat() if pool.updated_at else None,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _policy_assignment_allowed(
    session: Session | None,
    *,
    certificate_policy: str,
    pool_id: UUID | None,
    dedicated_environment_id: UUID | None,
    settings: Settings,
) -> bool:
    """Check declaration policy against the immutable workspace assignment.

    ``TEST_DEDICATED_EXCEPTION`` remains the legacy dedicated-only policy.
    ``COMPANY_TEST_VM_EXCEPTION`` is site-authorized and applies to both
    valid dedicated assignments and valid pools.
    The pool's normal enablement, cleanup and lease gates remain owned by the
    existing workspace lifecycle and are deliberately not bypassed here.
    """

    if certificate_policy == "STRICT":
        return True
    if certificate_policy == "TEST_DEDICATED_EXCEPTION":
        if session is None:
            return False
        environment = (
            session.get(RemoteEnvironment, dedicated_environment_id)
            if dedicated_environment_id is not None
            else None
        )
        return bool(
            environment
            and environment.environment_type == EnvironmentType.TEST
            and environment.workspace_policy == WorkspacePolicy.DEDICATED
        )
    if certificate_policy != "COMPANY_TEST_VM_EXCEPTION" or (
        not settings.company_test_rdp_certificate_exception_enabled
    ):
        return False
    # The company policy is a typed site authority for all valid Windows RDP
    # assignments. It must not be inferred from environment labels or a
    # pool's linked environment; ordinary assignment and pool lifecycle gates
    # remain enforced by the caller.
    return (pool_id is None) != (dedicated_environment_id is None)


def _validate_policy_approval(certificate_policy: str, approval: str | None) -> None:
    if certificate_policy not in CERTIFICATE_POLICIES:
        raise AppError("SOURCE_CHANGED", "Approved resource source changed", 409)
    expected = (
        CERTIFICATE_EXCEPTION_APPROVAL
        if certificate_policy == "COMPANY_TEST_VM_EXCEPTION"
        else None
    )
    if approval != expected:
        raise AppError("SOURCE_CHANGED", "Approved resource policy changed", 409)


def current_source(settings: Settings | None = None) -> RegistrationSource:
    settings = settings or get_settings()
    try:
        return active_source(settings.registration_source_json, settings.registration_enabled)
    except SourceError:
        raise AppError(
            "CATALOG_OPTION_SOURCE_UNAVAILABLE", "Approved resource source is unavailable", 409
        ) from None


def bound_connection_ids(session: Session) -> set[str]:
    return {
        value
        for value in session.scalars(
            select(WorkspaceInstance.guacamole_connection_id).where(
                WorkspaceInstance.guacamole_connection_id.is_not(None)
            )
        )
        if value
    }


def admission_reason(
    instance: WorkspaceInstance,
    settings: Settings | None = None,
    *,
    environment: RemoteEnvironment | None = None,
) -> str | None:
    if instance.registration_source_marker is None:
        return None
    try:
        source = current_source() if settings is None else current_source(settings)
    except AppError:
        return "CATALOG_OPTION_SOURCE_UNAVAILABLE"
    if not source.permits(
        instance.proxmox_node, instance.proxmox_vm_id, instance.guacamole_connection_id or ""
    ):
        return "CATALOG_OPTION_SOURCE_UNAVAILABLE"
    item = next(
        x for x in source.declared if x["connection_id"] == instance.guacamole_connection_id
    )
    session = object_session(instance)
    if item["certificate_policy"] == "STRICT":
        return None
    if (
        environment is not None
        and environment.asset_list_enabled
        and item["certificate_policy"] == "TEST_DEDICATED_EXCEPTION"
    ):
        # Pre-list approval is specific to the original dedicated TEST
        # environment. The new association never widens that authority.
        if (
            instance.pool_id is None
            and instance.dedicated_environment_id == environment.id
            and environment.environment_type == EnvironmentType.TEST
            and environment.workspace_policy == WorkspacePolicy.DEDICATED
            and environment.workspace_pool_id is None
        ):
            return None
        return "CATALOG_OPTION_SOURCE_UNAVAILABLE"
    if item["certificate_policy"] == "TEST_DEDICATED_EXCEPTION" and session is None:
        environment = instance.dedicated_environment
        if (
            environment is None
            or environment.environment_type != EnvironmentType.TEST
            or environment.workspace_policy != WorkspacePolicy.DEDICATED
        ):
            return "CATALOG_OPTION_SOURCE_UNAVAILABLE"
        return None
    if not _policy_assignment_allowed(
        session,
        certificate_policy=item["certificate_policy"],
        pool_id=instance.pool_id,
        dedicated_environment_id=instance.dedicated_environment_id,
        settings=settings or get_settings(),
    ):
        return "CATALOG_OPTION_SOURCE_UNAVAILABLE"
    return None


def require_admission(
    instance: WorkspaceInstance,
    settings: Settings | None = None,
    *,
    environment: RemoteEnvironment | None = None,
) -> None:
    if code := admission_reason(instance, settings, environment=environment):
        raise AppError(code, "Approved resource source is unavailable", 409)


def discover(provider: ProxmoxProvider) -> tuple[ProxmoxVmSnapshot, ...]:
    try:
        return provider.discover_vms()
    except ProxmoxProviderError:
        raise AppError("PVE_QUERY_FAILED", "Read-only resource discovery failed", 503) from None


def validate_new_selection(
    session: Session, payload, provider: ProxmoxProvider
) -> tuple[ProxmoxVmSnapshot, RegistrationSource]:
    source = current_source()
    if source.marker != str(payload.rdp_source_version_marker):
        raise AppError(
            "RESOURCE_REGISTRATION_SOURCE_CHANGED",
            "Resource selection changed; reload sources",
            409,
        )
    if not source.permits(
        payload.proxmox_node, payload.proxmox_vm_id, payload.guacamole_connection_id
    ):
        raise AppError(
            "RESOURCE_REGISTRATION_SOURCE_CHANGED", "Approved resource pairing changed", 409
        )
    declaration = next(
        x for x in source.declared if x["connection_id"] == payload.guacamole_connection_id
    )
    if not _policy_assignment_allowed(
        session,
        certificate_policy=declaration["certificate_policy"],
        pool_id=payload.pool_id,
        dedicated_environment_id=payload.dedicated_environment_id,
        settings=get_settings(),
    ):
        raise AppError(
            "RESOURCE_REGISTRATION_POLICY_INVALID",
            "Selected resource policy does not match its assignment",
            409,
        )
    vm = next(
        (
            x
            for x in discover(provider)
            if x.node == payload.proxmox_node and x.vm_id == payload.proxmox_vm_id
        ),
        None,
    )
    if vm is None:
        raise AppError("PVE_VM_NOT_OBSERVED", "Selected resource was not observed", 409)
    marker = selection_marker(vm.node, vm.vm_id, vm.name, vm.status.value)
    if marker != payload.pve_selection_marker:
        raise AppError(
            "RESOURCE_REGISTRATION_SOURCE_CHANGED",
            "Resource selection changed; reload sources",
            409,
        )
    if payload.guacamole_connection_id in bound_connection_ids(session):
        raise AppError("WORKSPACE_INSTANCE_CONFLICT", "Resource is already registered", 409)
    return vm, source


def validate_final_registration_policy(
    session: Session,
    *,
    proxmox_node: str,
    proxmox_vm_id: int,
    connection_id: str,
    source_version_marker: str,
    pool_id: UUID | None,
    dedicated_environment_id: UUID | None,
    compatibility_key: str | None,
    pool_config_version: str | None = None,
    instance_id: UUID | None = None,
    certificate_policy: str | None = None,
    certificate_exception_approval: str | None = None,
    settings: Settings | None = None,
) -> WorkspaceInstance | None:
    """Lock and recheck the current source, assignment and policy at commit time."""

    settings = settings or get_settings()
    if certificate_policy is None:
        source = current_source()
        if source.state != "ACTIVE" or source.marker != source_version_marker:
            raise AppError("SOURCE_CHANGED", "Approved resource source changed", 409)
        declaration = next(
            (
                item
                for item in source.declared
                if item["proxmox_node"] == proxmox_node
                and item["proxmox_vm_id"] == proxmox_vm_id
                and item["connection_id"] == connection_id
            ),
            None,
        )
        if declaration is None:
            raise AppError("SOURCE_CHANGED", "Approved resource source changed", 409)
        certificate_policy = declaration["certificate_policy"]
        certificate_exception_approval = (
            CERTIFICATE_EXCEPTION_APPROVAL
            if certificate_policy == "COMPANY_TEST_VM_EXCEPTION"
            else None
        )
    else:
        # A completed host job carries the policy from its first durable
        # authorization.  Do not re-read the mutable current source here:
        # revoking the site switch must not rewrite an already accepted job.
        _validate_policy_approval(certificate_policy, certificate_exception_approval)

    pool = None
    environment = None
    if pool_id is not None:
        pool = session.scalar(
            select(WorkspacePool)
            .where(WorkspacePool.id == pool_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if pool_config_version is not None and (
            pool is None or pool_config_version != pool_configuration_version(pool)
        ):
            raise AppError(
                "WORKSPACE_POOL_CONFIGURATION_CHANGED",
                "Workspace pool configuration changed; reload and retry",
                409,
            )
        if (
            pool is None
            or not pool.compatibility_key
            or not pool.compatibility_key.strip()
            or compatibility_key != pool.compatibility_key
        ):
            raise AppError(
                "WORKSPACE_COMPATIBILITY_INVALID", "Workspace assignment is invalid", 409
            )
    elif dedicated_environment_id is not None:
        if pool_config_version is not None:
            raise AppError(
                "WORKSPACE_ASSIGNMENT_INVALID",
                "Pool configuration version requires a shared pool assignment",
                422,
            )
        environment = session.scalar(
            select(RemoteEnvironment)
            .where(RemoteEnvironment.id == dedicated_environment_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if (
            environment is None
            or environment.workspace_policy != WorkspacePolicy.DEDICATED
            or environment.workspace_pool_id is not None
        ):
            raise AppError("TARGET_CHANGED", "Workspace assignment changed", 409)
    else:
        raise AppError("TARGET_CHANGED", "Workspace assignment changed", 409)

    if not _policy_assignment_allowed(
        session,
        certificate_policy=certificate_policy,
        pool_id=pool_id,
        dedicated_environment_id=dedicated_environment_id,
        settings=settings,
    ):
        raise AppError("TARGET_CHANGED", "Resource policy changed", 409)

    if instance_id is not None:
        instance = session.scalar(
            select(WorkspaceInstance)
            .where(WorkspaceInstance.id == instance_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if (
            instance is None
            or instance.status not in EDITABLE_CONNECTION_STATES
            or instance.proxmox_node != proxmox_node
            or instance.proxmox_vm_id != proxmox_vm_id
            or instance.guacamole_connection_id != connection_id
            or instance.pool_id != pool_id
            or instance.dedicated_environment_id != dedicated_environment_id
            or instance.compatibility_key != compatibility_key
        ):
            raise AppError("TARGET_CHANGED", "Workspace target changed", 409)
        return instance

    existing = session.scalar(
        select(WorkspaceInstance)
        .where(
            or_(
                (WorkspaceInstance.proxmox_node == proxmox_node)
                & (WorkspaceInstance.proxmox_vm_id == proxmox_vm_id),
                WorkspaceInstance.guacamole_connection_id == connection_id,
            )
        )
        .with_for_update()
    )
    if existing is not None:
        raise AppError("WORKSPACE_INSTANCE_CONFLICT", "Resource is already registered", 409)
    return None


def validate_frozen_registration_source(
    *,
    proxmox_node: str,
    proxmox_vm_id: int,
    connection_id: str,
    source_version_marker: str,
    certificate_policy: str,
    certificate_exception_approval: str | None,
) -> None:
    """Validate the current ACTIVE source witness for an accepted job.

    The policy and initial source proof remain frozen in the job/audit. The
    normal STAGED/shadow/ACTIVE pipeline may publish a later source marker;
    this check binds that phase witness to the same operation target and
    policy without re-deriving authority from a mutable site switch.
    """

    _validate_policy_approval(certificate_policy, certificate_exception_approval)
    source = current_source()
    if source.state != "ACTIVE" or source.marker != source_version_marker:
        raise AppError("SOURCE_CHANGED", "Approved resource source changed", 409)
    declaration = next(
        (
            item
            for item in source.declared
            if item["proxmox_node"] == proxmox_node
            and item["proxmox_vm_id"] == proxmox_vm_id
            and item["connection_id"] == connection_id
        ),
        None,
    )
    if declaration is None or declaration["certificate_policy"] != certificate_policy:
        raise AppError("SOURCE_CHANGED", "Approved resource source changed", 409)


def register_workspace_instance_in_transaction(
    session: Session,
    *,
    actor_user_id: UUID | None,
    proxmox_node: str,
    proxmox_vm_id: int,
    vm_name: str,
    pool_id: UUID | None,
    dedicated_environment_id: UUID | None,
    compatibility_key: str | None,
    vm_ip: str | None,
    connection_id: str,
    registration_source_marker: str,
    source_ip: str | None = None,
    audit_action: str = "WORKSPACE_INSTANCE_CREATED",
    audit_fields: list[str] | None = None,
    pve_selection_marker: str | None = None,
    source_version_marker: str | None = None,
    onboarding_operation: ResourceOnboardingOperation | None = None,
    vm_power_enabled: bool = True,
) -> WorkspaceInstance:
    """Create a maintained instance and its audit in the caller transaction.

    FE-013D calls this helper while holding the maintenance fence.  The
    operation result is updated before the caller commits, so a registration
    cannot be observed without its audit or vice versa.  The legacy admin
    registration route uses the same helper and retains its existing policy
    validation before entering this transaction.
    """

    if (pool_id is None) == (dedicated_environment_id is None):
        raise AppError(
            "WORKSPACE_ASSIGNMENT_INVALID",
            "Exactly one workspace assignment is required",
            status_code=422,
        )
    instance = WorkspaceInstance(
        pool_id=pool_id,
        dedicated_environment_id=dedicated_environment_id,
        proxmox_node=proxmox_node,
        proxmox_vm_id=proxmox_vm_id,
        vm_name=vm_name,
        compatibility_key=compatibility_key,
        vm_ip=vm_ip,
        guacamole_connection_id=connection_id,
        registration_source_marker=registration_source_marker,
        vm_power_enabled=vm_power_enabled,
        status=WorkspaceInstanceStatus.MAINTENANCE,
        reuse_status=(
            WorkspaceReuseStatus.CLEANUP_REQUIRED
            if pool_id is not None
            else WorkspaceReuseStatus.READY
        ),
    )
    session.add(instance)
    session.flush()
    fields = audit_fields or [
        "proxmox_node",
        "proxmox_vm_id",
        "vm_name",
        "assignment",
        "guacamole_connection_id",
    ]
    markers: dict[str, str] = {"registration_source_marker": registration_source_marker}
    if source_version_marker is not None:
        markers["rdp_source_version_marker"] = source_version_marker
    if pve_selection_marker is not None:
        markers["pve_selection_marker"] = pve_selection_marker
    session.add(
        AuditLog(
            actor_user_id=actor_user_id,
            action=audit_action,
            object_type="WORKSPACE_INSTANCE",
            object_id=instance.id,
            result="SUCCESS",
            source_ip=source_ip,
            change_summary={
                "fields": sorted(fields),
                "registration_sources": markers,
                "proxmox_vm_id": instance.proxmox_vm_id,
            },
        )
    )
    if onboarding_operation is not None:
        onboarding_operation.result_instance_id = instance.id
        onboarding_operation.connection_id = connection_id
        onboarding_operation.status = ResourceOnboardingStatus.REGISTERING
        onboarding_operation.stage = ResourceOnboardingStage.REGISTERED
    return instance
