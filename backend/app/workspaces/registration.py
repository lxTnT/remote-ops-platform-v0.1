"""One server-side C2 source and admission policy; legacy rows remain unchanged."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.api.errors import AppError
from app.core.config import Settings, get_settings
from app.db.models import (
    AuditLog,
    EnvironmentType,
    ResourceOnboardingOperation,
    ResourceOnboardingStage,
    ResourceOnboardingStatus,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspacePool,
    WorkspacePolicy,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    WorkspaceReuseStatus,
)
from app.proxmox.provider import ProxmoxProvider, ProxmoxProviderError, ProxmoxVmSnapshot
from app.registration_source import RegistrationSource, SourceError, active_source, selection_marker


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


def admission_reason(instance: WorkspaceInstance, settings: Settings | None = None) -> str | None:
    if instance.registration_source_marker is None:
        return None
    try:
        source = current_source(settings)
    except AppError:
        return "CATALOG_OPTION_SOURCE_UNAVAILABLE"
    if not source.permits(
        instance.proxmox_node, instance.proxmox_vm_id, instance.guacamole_connection_id or ""
    ):
        return "CATALOG_OPTION_SOURCE_UNAVAILABLE"
    item = next(
        x for x in source.declared if x["connection_id"] == instance.guacamole_connection_id
    )
    if item["certificate_policy"] == "TEST_DEDICATED_EXCEPTION":
        from app.db.models import EnvironmentType, WorkspacePolicy

        environment = instance.dedicated_environment
        if (
            environment is None
            or environment.environment_type != EnvironmentType.TEST
            or environment.workspace_policy != WorkspacePolicy.DEDICATED
        ):
            return "CATALOG_OPTION_SOURCE_UNAVAILABLE"
    return None


def require_admission(instance: WorkspaceInstance, settings: Settings | None = None) -> None:
    if code := admission_reason(instance, settings):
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
    if declaration["certificate_policy"] == "TEST_DEDICATED_EXCEPTION":
        from app.db.models import EnvironmentType, RemoteEnvironment, WorkspacePolicy

        environment = (
            session.get(RemoteEnvironment, payload.dedicated_environment_id)
            if payload.dedicated_environment_id
            else None
        )
        if (
            environment is None
            or environment.environment_type != EnvironmentType.TEST
            or environment.workspace_policy != WorkspacePolicy.DEDICATED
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
    instance_id: UUID | None = None,
) -> WorkspaceInstance | None:
    """Lock and recheck the current source, assignment and policy at commit time."""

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
    certificate_policy = declaration["certificate_policy"] if declaration else "STRICT"

    pool = None
    environment = None
    if pool_id is not None:
        pool = session.scalar(
            select(WorkspacePool)
            .where(WorkspacePool.id == pool_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if (
            pool is None
            or not pool.enabled
            or not pool.compatibility_key
            or compatibility_key != pool.compatibility_key
        ):
            raise AppError("WORKSPACE_COMPATIBILITY_INVALID", "Workspace assignment is invalid", 409)
    elif dedicated_environment_id is not None:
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
            or environment.status != RemoteEnvironmentStatus.ENABLED
        ):
            raise AppError("TARGET_CHANGED", "Workspace assignment changed", 409)
    else:
        raise AppError("TARGET_CHANGED", "Workspace assignment changed", 409)

    if certificate_policy == "TEST_DEDICATED_EXCEPTION":
        if (
            environment is None
            or environment.environment_type != EnvironmentType.TEST
            or environment.workspace_policy != WorkspacePolicy.DEDICATED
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
            or instance.status != WorkspaceInstanceStatus.MAINTENANCE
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
            change_summary={"fields": sorted(fields), "registration_sources": markers},
        )
    )
    if onboarding_operation is not None:
        onboarding_operation.result_instance_id = instance.id
        onboarding_operation.connection_id = connection_id
        onboarding_operation.status = ResourceOnboardingStatus.REGISTERING
        onboarding_operation.stage = ResourceOnboardingStage.REGISTERED
    return instance
