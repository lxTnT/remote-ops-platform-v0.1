"""Ownership and idle inventory checks for administrative disk snapshots."""

import hashlib
import json
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.db.models import (
    AuditLog,
    RemoteEnvironment,
    RemoteEnvironmentAsset,
    RemoteEnvironmentStatus,
    VmSnapshotOperation,
    VmSnapshotScopeBinding,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspacePool,
    WorkspaceReuseStatus,
)
from app.workspaces.assets import (
    WINDOWS_ASSET_INVENTORY_KEY,
    WINDOWS_ASSET_INVENTORY_NAME,
    WINDOWS_ASSET_INVENTORY_POOL_ID,
)
from app.workspaces.vm_power import dedicated_scope

# 0035's NOT NULL environment column describes only the original dedicated contract.
# New requests use a binding row exclusively; a missing row cannot fall back to single ownership.
SET_SCOPE = UUID(int=0)


@dataclass(frozen=True)
class SnapshotScope:
    fingerprint: str
    unassigned_inventory: bool
    maintenance_hold: bool


def snapshot_scope(session: Session, asset: WorkspaceInstance) -> SnapshotScope:
    link = RemoteEnvironmentAsset
    env = RemoteEnvironment
    explicit = (link.remote_environment_id == env.id) & (link.workspace_instance_id == asset.id)
    owner_conditions = [link.workspace_instance_id.is_not(None)]
    if asset.dedicated_environment_id:
        owner_conditions.append(env.id == asset.dedicated_environment_id)
    if asset.pool_id:
        owner_conditions.append(
            (env.workspace_pool_id == asset.pool_id) & env.asset_list_enabled.is_(False)
        )
    owners = session.execute(
        select(env.hospital_id, env.id, env.status)
        .outerjoin(link, explicit)
        .where(or_(*owner_conditions))
        .order_by(env.hospital_id, env.id)
    ).all()
    # Keep dormant owners too. Hospital display names, registration refresh markers,
    # runtime observations and membership of unrelated assets do not change this set.
    data = [
        1,
        str(asset.id),
        asset.proxmox_node,
        asset.proxmox_vm_id,
        asset.guacamole_connection_id,
        str(asset.pool_id) if asset.pool_id else None,
        str(asset.dedicated_environment_id) if asset.dedicated_environment_id else None,
        [[str(hospital_id), str(env_id)] for hospital_id, env_id, _ in owners],
    ]
    key = hashlib.sha256(json.dumps(data, separators=(",", ":")).encode()).hexdigest()
    inventory = False
    if (
        not owners
        and asset.pool_id == WINDOWS_ASSET_INVENTORY_POOL_ID
        and not asset.dedicated_environment_id
    ):
        pool = session.get(WorkspacePool, asset.pool_id)
        inventory = bool(
            pool
            and not pool.enabled
            and pool.pool_type == "SHARED"
            and pool.compatibility_key == WINDOWS_ASSET_INVENTORY_KEY
            and pool.name == WINDOWS_ASSET_INVENTORY_NAME
        )
    return SnapshotScope(
        key,
        inventory,
        any(status == RemoteEnvironmentStatus.MAINTENANCE for _, _, status in owners),
    )


def scope_matches(
    session: Session, asset: WorkspaceInstance, operation: VmSnapshotOperation, scope: SnapshotScope
) -> bool:
    binding = session.get(VmSnapshotScopeBinding, operation.id)
    if operation.environment_id == SET_SCOPE:
        return bool(binding and binding.scope_fingerprint == scope.fingerprint)
    # Material from 0035 always had a single dedicated owner. Preserve that
    # narrower meaning when its pre-existing ledger contains no scope row.
    return binding is None and dedicated_scope(session, asset) == operation.environment_id


def default_inventory_maintenance(
    session: Session, asset: WorkspaceInstance, scope: SnapshotScope
) -> bool:
    if not (
        scope.unassigned_inventory
        and asset.status == WorkspaceInstanceStatus.MAINTENANCE
        and asset.reuse_status == WorkspaceReuseStatus.CLEANUP_REQUIRED
    ):
        return False
    # Inventory registration intentionally starts in MAINTENANCE/CLEANUP_REQUIRED.
    # An explicit administrative status edit is a maintenance hold even if the
    # administrator selected the same value. Old untyped edits stay fail-closed.
    edits = session.scalars(
        select(AuditLog.change_summary).where(
            AuditLog.object_id == asset.id,
            AuditLog.object_type == "WORKSPACE_INSTANCE",
            AuditLog.action == "WORKSPACE_INSTANCE_UPDATED",
            AuditLog.result == "SUCCESS",
        )
    )
    for edit in edits:
        if (
            not isinstance(edit, dict)
            or not isinstance(edit.get("fields"), list)
            or "status" in edit["fields"]
        ):
            return False
    latest = session.scalars(
        select(WorkspaceLease)
        .where(WorkspaceLease.workspace_instance_id == asset.id)
        .order_by(WorkspaceLease.started_at.desc(), WorkspaceLease.id.desc())
        .limit(1)
    ).first()
    if latest is None:
        return True
    release = session.scalar(
        select(AuditLog)
        .where(
            AuditLog.object_id == latest.id,
            AuditLog.object_type == "WORKSPACE_LEASE",
            AuditLog.action.in_(
                (
                    "LEASE_RELEASED",
                    "LEASE_FORCE_RELEASED",
                    "LEASE_NO_SESSION_RELEASED",
                    "LEASE_EXPIRED",
                )
            ),
            AuditLog.result == "SUCCESS",
        )
        .order_by(AuditLog.occurred_at.desc(), AuditLog.id.desc())
        .limit(1)
    )
    # Some previous release formats have no reuse verdict. A recorded failed
    # verdict must have a later positive review before treating this as default inventory.
    if release is None:
        return latest.released_at is not None
    summary = release.change_summary or {}
    if summary.get("reuse_status") in (None, "READY") and not summary.get("reuse_reason_codes"):
        return True
    return (
        session.scalar(
            select(AuditLog.id)
            .where(
                AuditLog.object_id == asset.id,
                AuditLog.object_type == "WORKSPACE_INSTANCE",
                AuditLog.action.in_(
                    ("WORKSPACE_REUSE_VERIFIED", "WORKSPACE_REUSE_AUTO_REEVALUATED")
                ),
                AuditLog.result == "SUCCESS",
                AuditLog.occurred_at > release.occurred_at,
            )
            .limit(1)
        )
        is not None
    )
