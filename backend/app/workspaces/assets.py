"""Administrator asset inventory and transactional environment binding."""

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.api.errors import AppError
from app.core.config import get_settings
from app.db.models import (
    AuditLog,
    RemoteEnvironment,
    RemoteEnvironmentAsset,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspacePolicy,
    WorkspacePool,
    WorkspaceReuseStatus,
)
from app.proxmox.service import binding_hash
from app.workspaces.onboarding import assert_new_activity_allowed
from app.workspaces.registration import admission_reason, current_source
from app.workspaces.resource_evaluator import instance_has_active_facts, proxmox_snapshot_is_safe

WINDOWS_ASSET_INVENTORY_POOL_ID = UUID("a0617cc4-34fd-4d83-82a6-e17b49c59c41")
WINDOWS_ASSET_INVENTORY_KEY = "remoteops-windows-inventory"
WINDOWS_ASSET_INVENTORY_NAME = "Windows 资产库存"
GENERATED_ASSET_GROUP_SUFFIX = " · Windows 资产组 "
_ACTIVE_INSTANCE_STATUSES = {
    WorkspaceInstanceStatus.LEASED,
    WorkspaceInstanceStatus.IN_USE,
    WorkspaceInstanceStatus.DISCONNECTED,
    WorkspaceInstanceStatus.RELEASING,
}


def _lock_pool(session: Session, pool_id: UUID) -> WorkspacePool | None:
    return session.scalar(
        select(WorkspacePool)
        .where(WorkspacePool.id == pool_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def ensure_windows_asset_inventory(session: Session) -> WorkspacePool:
    """Get the reserved pool while the caller holds the maintenance fence."""

    pool = _lock_pool(session, WINDOWS_ASSET_INVENTORY_POOL_ID)
    if pool is None:
        pool = WorkspacePool(
            id=WINDOWS_ASSET_INVENTORY_POOL_ID,
            name=WINDOWS_ASSET_INVENTORY_NAME,
            pool_type="SHARED",
            compatibility_key=WINDOWS_ASSET_INVENTORY_KEY,
            enabled=False,
        )
        session.add(pool)
        session.flush()
    elif (
        pool.enabled
        or pool.name != WINDOWS_ASSET_INVENTORY_NAME
        or pool.pool_type != "SHARED"
        or pool.compatibility_key != WINDOWS_ASSET_INVENTORY_KEY
    ):
        raise AppError(
            "WINDOWS_ASSET_INVENTORY_INVALID", "Windows asset inventory is unavailable", 409
        )
    return pool


def _is_generated_pool(pool: WorkspacePool, environment_id: UUID) -> bool:
    return f"{GENERATED_ASSET_GROUP_SUFFIX}{environment_id}:" in pool.name


def _has_other_consumers(session: Session, pool_id: UUID, environment_id: UUID) -> bool:
    # Environment association writes take the maintenance fence first. Use a
    # current read because authentication may have opened an older snapshot.
    try:
        return (
            session.scalar(
                select(RemoteEnvironment.id)
                .where(
                    RemoteEnvironment.workspace_pool_id == pool_id,
                    RemoteEnvironment.id != environment_id,
                )
                .limit(1)
                .with_for_update(nowait=True)
            )
            is not None
        )
    except OperationalError as exc:
        # A metadata edit can already hold a referenced environment row.
        # Treat a conflicting write as busy rather than assume sole ownership.
        if getattr(exc.orig, "args", ())[:1] == (3572,):
            raise AppError(
                "WINDOWS_ASSET_ASSIGNMENT_CONFLICT",
                "Asset group configuration is being updated",
                409,
            ) from exc
        raise


def _assert_asset_idle(session: Session, instance: WorkspaceInstance) -> None:
    from app.workspaces.wake_request import assert_power_edit_allowed

    assert_power_edit_allowed(session, instance.id)
    assert_new_activity_allowed(
        session,
        target_instance_id=instance.id,
        proxmox_node=instance.proxmox_node,
        proxmox_vm_id=instance.proxmox_vm_id,
        connection_id=instance.guacamole_connection_id,
    )
    if instance.status in _ACTIVE_INSTANCE_STATUSES or instance_has_active_facts(
        session, instance.id, for_update=True
    ):
        raise AppError("WORKSPACE_IN_USE", "Windows asset has active workspace facts", 409)


def assert_asset_list_idle(session: Session, environment_id: UUID) -> None:
    assets = session.scalars(
        select(WorkspaceInstance)
        .join(
            RemoteEnvironmentAsset,
            RemoteEnvironmentAsset.workspace_instance_id == WorkspaceInstance.id,
        )
        .where(RemoteEnvironmentAsset.remote_environment_id == environment_id)
        .order_by(WorkspaceInstance.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    for item in assets:
        _assert_asset_idle(session, item)


def asset_list_ids(
    session: Session, environment_id: UUID, *, for_update: bool = False
) -> list[UUID]:
    query = (
        select(RemoteEnvironmentAsset.workspace_instance_id)
        .where(RemoteEnvironmentAsset.remote_environment_id == environment_id)
        .order_by(RemoteEnvironmentAsset.workspace_instance_id)
    )
    if for_update:
        query = query.with_for_update()
    return list(session.scalars(query))


def _qualify_asset(instance: WorkspaceInstance, environment: RemoteEnvironment) -> None:
    if instance.registration_source_marker is None:
        # A new link must be authorized even for a historical inventory row.
        source = current_source()
        if not source.permits(
            instance.proxmox_node, instance.proxmox_vm_id, instance.guacamole_connection_id or ""
        ):
            raise AppError(
                "CATALOG_OPTION_SOURCE_UNAVAILABLE", "Approved resource source is unavailable", 409
            )
        instance.registration_source_marker = source.marker
    if reason := admission_reason(instance, environment=environment):
        raise AppError(reason, "Approved resource source is unavailable", 409)


def assign_windows_assets(
    session: Session,
    environment: RemoteEnvironment,
    asset_ids: list[UUID],
    *,
    retire_legacy_gate: bool = False,
    revalidate: bool = False,
) -> bool:
    """Change the environment's links without reassigning physical ownership."""

    selected_ids = set(asset_ids)
    if len(asset_ids) != len(selected_ids):
        raise AppError(
            "WINDOWS_ASSET_SELECTION_INVALID", "Windows asset selection contains duplicates", 422
        )
    legacy = not environment.asset_list_enabled
    if legacy:
        current_filter = (
            WorkspaceInstance.dedicated_environment_id == environment.id
            if environment.workspace_pool_id is None
            else WorkspaceInstance.pool_id == environment.workspace_pool_id
        )
        current_ids = set(
            session.scalars(select(WorkspaceInstance.id).where(current_filter).with_for_update())
        )
    else:
        current_ids = set(asset_list_ids(session, environment.id, for_update=True))
    affected = selected_ids ^ current_ids
    normalize = legacy or bool(affected) or retire_legacy_gate
    if not normalize and not revalidate:
        return False
    retires_pool_binding = normalize and environment.workspace_pool_id is not None

    instances = {
        item.id: item
        for item in session.scalars(
            select(WorkspaceInstance)
            .where(WorkspaceInstance.id.in_(selected_ids | current_ids))
            .order_by(WorkspaceInstance.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    }
    if not selected_ids.issubset(instances):
        raise AppError("WORKSPACE_NOT_FOUND", "Windows asset not found", 404)
    # An effective assignment change can temporarily put the environment in
    # CONFIGURING and can retire a migrated pool binding. Protect retained
    # assets as well as removed or added members from either transition.
    for item in instances.values():
        _assert_asset_idle(session, item)

    environment.asset_list_enabled = True
    if normalize:
        environment.workspace_policy = WorkspacePolicy.DEDICATED
        environment.workspace_pool_id = None
    qualify = selected_ids if legacy or retires_pool_binding else selected_ids - current_ids
    for asset_id in sorted(qualify):
        _qualify_asset(instances[asset_id], environment)
    if revalidate:
        for asset_id in selected_ids & current_ids:
            reason = admission_reason(instances[asset_id], environment=environment)
            if reason:
                raise AppError(reason, "Approved resource source is unavailable", 409)

    if not legacy and affected:
        for asset_id in current_ids - selected_ids:
            link = session.get(RemoteEnvironmentAsset, (environment.id, asset_id))
            if link is not None:
                session.delete(link)
    additions = selected_ids if legacy else selected_ids - current_ids
    for asset_id in additions:
        session.add(
            RemoteEnvironmentAsset(
                remote_environment_id=environment.id, workspace_instance_id=asset_id
            )
        )
    return normalize or revalidate


def _lease_count(session: Session, asset_id: UUID) -> int:
    return (
        session.scalar(
            select(func.count(WorkspaceLease.id)).where(
                WorkspaceLease.workspace_instance_id == asset_id
            )
        )
        or 0
    )


def pending_asset_confirmations(
    session: Session, selected: list[UUID]
) -> dict[UUID, tuple[str, int]]:
    """Bind an administrator confirmation to the actual asset and its use history."""

    query = (
        select(WorkspaceInstance)
        .where(
            WorkspaceInstance.id.in_(selected),
            WorkspaceInstance.reuse_status == WorkspaceReuseStatus.CLEANUP_REQUIRED,
            WorkspaceInstance.status == WorkspaceInstanceStatus.MAINTENANCE,
        )
        .order_by(WorkspaceInstance.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return {
        item.id: (binding_hash(item), _lease_count(session, item.id))
        for item in session.scalars(query)
        if not instance_has_active_facts(session, item.id, for_update=True)
    }


def _new_cold_asset(
    session: Session, asset: WorkspaceInstance, environment: RemoteEnvironment,
    now: datetime, max_age: int, lease_count: int,
) -> bool:
    """Preparation only; activation still needs an explicit power enrollment."""
    from app.db.models import ProxmoxStatus, RemoteEnvironmentStatus
    from app.workspaces.resource_evaluator import proxmox_snapshot_reason_codes
    from app.workspaces.vm_power import dedicated_scope, matches, power_control, worker_online

    if (lease_count or asset.proxmox_status != ProxmoxStatus.STOPPED
            or environment.status != RemoteEnvironmentStatus.CONFIGURING
            or not environment.asset_list_enabled or asset.reuse_verified_at
            or dedicated_scope(session, asset, staging=True) != environment.id
            or proxmox_snapshot_reason_codes(asset, now=now, max_age_seconds=max_age)
            != ("INSTANCE_PROXMOX_NOT_RUNNING",)):
        return False
    ctl = power_control(session, asset.id, lock=True)
    return bool(ctl and ctl.phase == "ONLINE" and not ctl.operation_id and not ctl.wake_request_id
                and matches(ctl, asset) and worker_online(ctl, now))


def confirm_prepared_assets(
    session: Session,
    environment: RemoteEnvironment,
    confirmations: dict[UUID, tuple[str, int]],
    *,
    admin_id: UUID,
    source_ip: str | None,
) -> None:
    """Apply explicit confirmation only to the matching idle generation."""

    if not confirmations:
        return
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    snapshot_max_age = get_settings().proxmox_snapshot_max_age_seconds
    assets = session.scalars(
        select(WorkspaceInstance)
        .where(WorkspaceInstance.id.in_(confirmations))
        .order_by(WorkspaceInstance.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    for item in assets:
        if (
            item.reuse_status != WorkspaceReuseStatus.CLEANUP_REQUIRED
            or item.status != WorkspaceInstanceStatus.MAINTENANCE
            or not (
                proxmox_snapshot_is_safe(item, now=now, max_age_seconds=snapshot_max_age)
                or _new_cold_asset(session, item, environment, now, snapshot_max_age,
                                   confirmations[item.id][1])
            )
            or admission_reason(item, environment=environment) is not None
            or instance_has_active_facts(session, item.id, for_update=True)
            or (binding_hash(item), _lease_count(session, item.id)) != confirmations[item.id]
        ):
            continue
        assert_new_activity_allowed(
            session,
            target_instance_id=item.id,
            proxmox_node=item.proxmox_node,
            proxmox_vm_id=item.proxmox_vm_id,
            connection_id=item.guacamole_connection_id,
        )
        item.reuse_status = WorkspaceReuseStatus.READY
        item.status = WorkspaceInstanceStatus.AVAILABLE
        item.reuse_verified_at = now
        item.reuse_verified_by = admin_id
        item.reuse_verification_key_hash = None
        session.add(
            AuditLog(
                actor_user_id=admin_id,
                action="WORKSPACE_REUSE_VERIFIED",
                object_type="WORKSPACE_INSTANCE",
                object_id=item.id,
                result="SUCCESS",
                source_ip=source_ip,
                change_summary={
                    "reuse_status": "READY",
                    "source": "HOSPITAL_ASSET_CONFIRMATION",
                    "asset_binding_hash": binding_hash(item),
                },
            )
        )


def enable_generated_pool_if_ready(session: Session, environment: RemoteEnvironment) -> None:
    pool_id = environment.workspace_pool_id
    if pool_id is None:
        return
    pool = _lock_pool(session, pool_id)
    if (
        pool is None
        or pool.enabled
        or not _is_generated_pool(pool, environment.id)
        or _has_other_consumers(session, pool_id, environment.id)
    ):
        return
    ready = session.scalars(
        select(WorkspaceInstance)
        .where(
            WorkspaceInstance.pool_id == pool_id,
            WorkspaceInstance.reuse_status == WorkspaceReuseStatus.READY,
            WorkspaceInstance.status == WorkspaceInstanceStatus.AVAILABLE,
        )
        .order_by(WorkspaceInstance.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if any(admission_reason(item) is None for item in ready):
        pool.enabled = True
