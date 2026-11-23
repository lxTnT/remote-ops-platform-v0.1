"""Administrator asset inventory and transactional environment binding."""

from uuid import UUID, uuid4

from sqlalchemy import or_, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.api.errors import AppError
from app.db.models import (
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspacePolicy,
    WorkspacePool,
    WorkspaceReuseStatus,
)
from app.proxmox.service import invalidate_observation_binding
from app.workspaces.onboarding import assert_new_activity_allowed
from app.workspaces.registration import admission_reason, current_source, require_admission
from app.workspaces.resource_evaluator import instance_has_active_facts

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


def _materialize_pool(
    session: Session,
    environment: RemoteEnvironment,
    selected_instances: list[WorkspaceInstance],
    generated_pool: WorkspacePool | None,
) -> WorkspacePool:
    keys = {
        item.compatibility_key
        for item in selected_instances
        if item.compatibility_key and item.compatibility_key != WINDOWS_ASSET_INVENTORY_KEY
    }
    if len(keys) > 1:
        raise AppError("WORKSPACE_COMPATIBILITY_INVALID", "Selected assets are incompatible", 422)
    compatibility_key = next(iter(keys), f"remoteops-env:{environment.id}")
    if generated_pool is None:
        pool_id = uuid4()
        generated_pool = WorkspacePool(
            id=pool_id,
            name=(
                f"{environment.name[:160]}{GENERATED_ASSET_GROUP_SUFFIX}"
                f"{environment.id}:{pool_id.hex[:12]}"
            ),
            pool_type="SHARED",
            compatibility_key=compatibility_key,
            enabled=False,
        )
        session.add(generated_pool)
        session.flush()
    else:
        generated_pool.compatibility_key = compatibility_key
        generated_pool.enabled = False
    return generated_pool


def _move_asset(
    session: Session,
    instance: WorkspaceInstance,
    *,
    pool: WorkspacePool | None,
    dedicated_environment_id: UUID | None,
) -> None:
    instance.pool_id = pool.id if pool is not None else None
    instance.dedicated_environment_id = dedicated_environment_id
    if pool is not None and pool.id != WINDOWS_ASSET_INVENTORY_POOL_ID:
        instance.compatibility_key = pool.compatibility_key
    elif pool is None and instance.compatibility_key == WINDOWS_ASSET_INVENTORY_KEY:
        instance.compatibility_key = None
    instance.status = WorkspaceInstanceStatus.MAINTENANCE
    if pool is not None:
        instance.reuse_status = WorkspaceReuseStatus.CLEANUP_REQUIRED
    instance.reuse_verified_at = None
    instance.reuse_verified_by = None
    instance.reuse_verification_key_hash = None
    invalidate_observation_binding(instance)
    if pool is not None and pool.id == WINDOWS_ASSET_INVENTORY_POOL_ID:
        return
    if instance.registration_source_marker is None:
        # Legacy rows have no explicit source marker. Before turning them
        # into a new binding, qualify the existing VM-to-catalog pair.
        source = current_source()
        if not source.permits(
            instance.proxmox_node, instance.proxmox_vm_id, instance.guacamole_connection_id or ""
        ):
            raise AppError(
                "CATALOG_OPTION_SOURCE_UNAVAILABLE", "Approved resource source is unavailable", 409
            )
        instance.registration_source_marker = source.marker
    require_admission(instance)


def assign_windows_assets(
    session: Session,
    environment: RemoteEnvironment,
    asset_ids: list[UUID],
    *,
    existing_pool_id: UUID | None = None,
) -> bool:
    """Update one environment under the caller's fence and environment lock."""

    if len(asset_ids) != len(set(asset_ids)):
        raise AppError(
            "WINDOWS_ASSET_SELECTION_INVALID", "Windows asset selection contains duplicates", 422
        )
    selected_ids = set(asset_ids)
    old_pool_id = environment.workspace_pool_id
    pool_ids = {WINDOWS_ASSET_INVENTORY_POOL_ID}
    if old_pool_id is not None:
        pool_ids.add(old_pool_id)
    if existing_pool_id is not None:
        if asset_ids or existing_pool_id == WINDOWS_ASSET_INVENTORY_POOL_ID:
            raise AppError(
                "WINDOWS_ASSET_SELECTION_INVALID", "Select assets or a reusable group", 422
            )
        pool_ids.add(existing_pool_id)
    pools = {pool_id: _lock_pool(session, pool_id) for pool_id in sorted(pool_ids, key=str)}
    existing_pool = pools[existing_pool_id] if existing_pool_id is not None else None
    if existing_pool_id is not None:
        if existing_pool is None or not existing_pool.enabled:
            raise AppError("WORKSPACE_POOL_INVALID", "Workspace pool is unavailable", 422)
        if old_pool_id == existing_pool_id:
            return False
    current_filter = (
        WorkspaceInstance.dedicated_environment_id == environment.id
        if old_pool_id is None
        else WorkspaceInstance.pool_id == old_pool_id
    )
    instances = list(
        session.scalars(
            select(WorkspaceInstance)
            .where(or_(current_filter, WorkspaceInstance.id.in_(selected_ids)))
            .order_by(WorkspaceInstance.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    current_ids = {
        item.id
        for item in instances
        if item.dedicated_environment_id == environment.id
        or (old_pool_id is not None and item.pool_id == old_pool_id)
    }
    pooled = existing_pool is not None or len(selected_ids) > 1
    if (
        existing_pool is None
        and selected_ids == current_ids
        and pooled == (old_pool_id is not None)
    ):
        return False

    selected = [item for item in instances if item.id in selected_ids]
    if len(selected) != len(selected_ids):
        raise AppError("WORKSPACE_NOT_FOUND", "Windows asset not found", 404)
    if any(
        item.id not in current_ids and item.pool_id != WINDOWS_ASSET_INVENTORY_POOL_ID
        for item in selected
    ):
        raise AppError(
            "WINDOWS_ASSET_ASSIGNMENT_CONFLICT", "The selected asset already has an assignment", 409
        )
    preserve_old_group = old_pool_id is not None and (
        existing_pool is not None or _has_other_consumers(session, old_pool_id, environment.id)
    )
    if preserve_old_group and selected_ids & current_ids:
        raise AppError(
            "WINDOWS_ASSET_ASSIGNMENT_CONFLICT", "Reuse the complete shared asset group", 409
        )

    for item in instances:
        if preserve_old_group and item.id in current_ids:
            if instance_has_active_facts(
                session, item.id, for_update=True, environment_id=environment.id
            ):
                raise AppError(
                    "WORKSPACE_IN_USE", "Remote environment has active workspace facts", 409
                )
        else:
            _assert_asset_idle(session, item)

    old_pool = pools[old_pool_id] if old_pool_id is not None else None
    destination = existing_pool
    if destination is None and pooled:
        editable_pool = (
            old_pool
            if old_pool is not None
            and not preserve_old_group
            and _is_generated_pool(old_pool, environment.id)
            else None
        )
        destination = _materialize_pool(session, environment, selected, editable_pool)
    if old_pool is not None and not preserve_old_group:
        old_pool.enabled = False

    environment.workspace_policy = WorkspacePolicy.POOL if pooled else WorkspacePolicy.DEDICATED
    environment.workspace_pool_id = destination.id if destination is not None else None
    if existing_pool is None and environment.status == RemoteEnvironmentStatus.ENABLED:
        environment.status = RemoteEnvironmentStatus.CONFIGURING
    # Flush the destination so policy rechecks of legacy certificate
    # exceptions read the prospective environment assignment.
    session.flush()
    spare = [item for item in instances if item.id not in selected_ids and not preserve_old_group]
    if spare:
        inventory = ensure_windows_asset_inventory(session)
        for item in spare:
            _move_asset(session, item, pool=inventory, dedicated_environment_id=None)
    for item in selected:
        target_pool_id = destination.id if destination is not None else None
        target_environment_id = None if destination is not None else environment.id
        if (
            item.pool_id == target_pool_id
            and item.dedicated_environment_id == target_environment_id
        ):
            require_admission(item)
            continue
        _move_asset(session, item, pool=destination, dedicated_environment_id=target_environment_id)
    return True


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
