"""Ownership and idle inventory checks for administrative disk snapshots."""

import hashlib
import json
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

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
    WorkspaceLeaseStatus,
    WorkspacePool,
    WorkspaceReuseStatus,
)
from app.proxmox.service import binding_hash
from app.workspaces.assets import (
    WINDOWS_ASSET_INVENTORY_KEY,
    WINDOWS_ASSET_INVENTORY_NAME,
    WINDOWS_ASSET_INVENTORY_POOL_ID,
)
from app.workspaces.reuse import binding_fingerprint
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
    owner_conditions: list[ColumnElement[bool]] = [link.workspace_instance_id.is_not(None)]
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
    return _used_inventory_verified(session, asset)


def _used_inventory_verified(session: Session, asset: WorkspaceInstance) -> bool:
    """Only a proven return or a later, binding-specific review clears the last use."""
    leases = select(WorkspaceLease).where(WorkspaceLease.workspace_instance_id == asset.id)
    latest = session.scalar(
        leases.order_by(WorkspaceLease.started_at.desc(), WorkspaceLease.id.desc()).limit(1)
    )
    if latest is None:
        return True
    if latest.released_at is None or latest.status not in {
        WorkspaceLeaseStatus.RELEASED,
        WorkspaceLeaseStatus.FORCE_RELEASED,
        WorkspaceLeaseStatus.EXPIRED,
    }:
        return False

    terminal_events = session.scalars(
        select(AuditLog)
        .join(WorkspaceLease, WorkspaceLease.id == AuditLog.object_id)
        .where(
            WorkspaceLease.workspace_instance_id == asset.id,
            AuditLog.object_type == "WORKSPACE_LEASE",
            AuditLog.action.in_(
                (
                    "LEASE_RELEASED",
                    "LEASE_FORCE_RELEASED",
                    "LEASE_NO_SESSION_RELEASED",
                    "LEASE_EXPIRED",
                    "P2_003E_LAUNCH_COMPENSATED",
                )
            ),
        )
        .order_by(AuditLog.occurred_at.desc(), AuditLog.id.desc())
        .limit(2)
    ).all()
    terminal = terminal_events[0] if terminal_events else None
    last_end = session.scalar(
        select(func.max(WorkspaceLease.released_at)).where(
            WorkspaceLease.workspace_instance_id == asset.id
        )
    )
    if last_end is None:
        return False
    cutoff = last_end
    if terminal is not None:
        cutoff = max(cutoff, terminal.occurred_at)
    review = session.scalar(
        select(AuditLog)
        .where(
            AuditLog.object_id == asset.id,
            AuditLog.object_type == "WORKSPACE_INSTANCE",
            AuditLog.action.in_(("WORKSPACE_REUSE_VERIFIED", "WORKSPACE_REUSE_AUTO_REEVALUATED")),
            AuditLog.occurred_at > cutoff,
        )
        .order_by(AuditLog.occurred_at.desc(), AuditLog.id.desc())
        .limit(1)
    )

    if review is not None:
        summary = review.change_summary
        if (
            review.result != "SUCCESS"
            or not isinstance(summary, dict)
            or summary.get("reuse_status") != "READY"
        ):
            return False
        if review.action == "WORKSPACE_REUSE_VERIFIED" and review.actor_user_id is None:
            return False
        if review.action == "WORKSPACE_REUSE_AUTO_REEVALUATED" and summary.get("lease_id") != str(
            latest.id
        ):
            return False
        witness = review
    else:
        if (
            latest.released_at != last_end
            or terminal is None
            or terminal.object_id != latest.id
            or terminal.result != "SUCCESS"
            or terminal.action == "P2_003E_LAUNCH_COMPENSATED"
            or terminal.occurred_at < latest.released_at
            or (len(terminal_events) > 1 and terminal.occurred_at == terminal_events[1].occurred_at)
        ):
            return False
        summary = terminal.change_summary
        if (
            not isinstance(summary, dict)
            or summary.get("workspace_instance_id") != str(asset.id)
            or summary.get("remote_environment_id") != str(latest.remote_environment_id)
            or summary.get("reuse_status") != "READY"
            or summary.get("reuse_reason_codes") != []
            or summary.get("active_session") is not False
        ):
            return False
        file_lease = (
            latest.file_upload_enabled
            or latest.file_download_enabled
            or latest.transfer_directory_name is not None
        )
        cleanup = (
            {"DIRECTORY_ALREADY_ABSENT", "DIRECTORY_CLEANED"}
            if file_lease
            else {"DIRECTORY_NOT_REQUIRED", "FILE_TRANSFER_DISABLED_NO_DIRECTORY"}
        )
        if summary.get("directory_cleanup") not in cleanup:
            return False
        witness = terminal

    # A validated return/review applies to one physical binding. Current records
    # include its hash; historical records require the original release fence to
    # still match exactly. Rebinding invalidates a witness even on an A-B-A cycle.
    if session.scalar(
        select(AuditLog.id)
        .where(
            AuditLog.object_id == asset.id,
            AuditLog.object_type == "WORKSPACE_INSTANCE",
            AuditLog.action == "WORKSPACE_INSTANCE_REBOUND",
            AuditLog.result == "SUCCESS",
            AuditLog.occurred_at >= witness.occurred_at,
        )
        .limit(1)
    ):
        return False
    if "asset_binding_hash" in summary:
        recorded_hash = summary["asset_binding_hash"]
        return isinstance(recorded_hash, str) and recorded_hash == binding_hash(asset)
    env = session.get(RemoteEnvironment, latest.remote_environment_id)
    pool = (
        session.get(WorkspacePool, env.workspace_pool_id) if env and env.workspace_pool_id else None
    )
    return bool(
        env
        and latest.release_generation
        and latest.release_binding_fingerprint
        and latest.release_binding_fingerprint
        == binding_fingerprint(env, asset, pool, session=session)
    )
