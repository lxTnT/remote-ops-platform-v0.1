"""One server-side C2 source and admission policy; legacy rows remain unchanged."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.errors import AppError
from app.core.config import Settings, get_settings
from app.db.models import WorkspaceInstance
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
