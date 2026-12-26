"""Asset-scoped admission and immutable attribution for PVE snapshot requests."""

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.errors import AppError
from app.db.models import (
    AuditLog,
    GuacamoleMaintenanceFence,
    LocalCredential,
    User,
    UserRole,
    UserStatus,
    VmSnapshotCapability,
    VmSnapshotOperation,
    VmSnapshotScopeBinding,
    WorkspaceCollaboration,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceReuseStatus,
    utcnow,
)
from app.workspaces.onboarding import (
    _activity_reason,
    assert_new_activity_allowed,
    lock_maintenance_fence,
)
from app.workspaces.snapshot_scope import (
    SET_SCOPE,
    SnapshotScope,
    default_inventory_maintenance,
    scope_matches,
    snapshot_scope,
)
from app.workspaces.vm_power import (
    VmPowerControl,
    VmPowerOperation,
    cancel_idle,
    matches,
    power_control,
)


def snapshot_operation(
    session: Session, instance_id: UUID, *, lock: bool = False
) -> VmSnapshotOperation | None:
    query = select(VmSnapshotOperation).where(VmSnapshotOperation.active_instance_id == instance_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return session.scalar(query)


def snapshot_asset(session: Session, instance_id: UUID, *, lock: bool = False) -> WorkspaceInstance:
    query = select(WorkspaceInstance).where(WorkspaceInstance.id == instance_id)
    if lock:
        if lock_maintenance_fence(session).phase != "IDLE":
            raise AppError("SNAPSHOT_MAINTENANCE", "Platform maintenance is in progress", 409)
        query = query.with_for_update().execution_options(populate_existing=True)
    asset = session.scalar(query)
    if asset is None:
        raise AppError("WORKSPACE_NOT_FOUND", "Windows asset not found", 404)
    return asset


def asset_block_reason(
    session: Session, asset: WorkspaceInstance, ctl: VmPowerControl, scope: SnapshotScope
) -> str | None:
    from app.workspaces.network import AssetNetwork

    network = session.get(AssetNetwork, asset.id)
    if network and network.reservation:
        return "SNAPSHOT_TARGET_BUSY"
    if ctl.wake_request_id or ctl.phase not in {"ONLINE", "IDLE", "PARKED", "DORMANT"}:
        return "SNAPSHOT_TARGET_BUSY"
    if ctl.phase == "PARKED" and not parked_origin(session, ctl):
        return "SNAPSHOT_TARGET_BUSY"
    if ctl.operation_id:
        power_op = session.get(VmPowerOperation, ctl.operation_id)
        if not power_op or power_op.state not in {"FAILED", "SUCCEEDED"}:
            return "SNAPSHOT_TARGET_BUSY"
    if _activity_reason(session, asset.id) or session.scalar(
        select(WorkspaceCollaboration.id)
        .where(
            WorkspaceCollaboration.instance_id == asset.id, WorkspaceCollaboration.state != "closed"
        )
        .limit(1)
    ):
        return "SNAPSHOT_TARGET_BUSY"
    if (
        asset.status == WorkspaceInstanceStatus.AVAILABLE
        and asset.reuse_status == WorkspaceReuseStatus.READY
    ):
        return None
    if (
        scope.unassigned_inventory
        and asset.status == WorkspaceInstanceStatus.MAINTENANCE
        and asset.reuse_status == WorkspaceReuseStatus.CLEANUP_REQUIRED
    ):
        return (
            None
            if default_inventory_maintenance(session, asset, scope)
            else "SNAPSHOT_INVENTORY_REVIEW_REQUIRED"
        )
    return "SNAPSHOT_TARGET_BUSY"


def parked_origin(session: Session, ctl: VmPowerControl) -> VmPowerOperation | None:
    origin = session.get(VmPowerOperation, ctl.operation_id) if ctl.operation_id else None
    if (
        origin
        and origin.instance_id == ctl.instance_id
        and origin.target_digest == ctl.target_digest
        and origin.action == "SHUTDOWN"
        and origin.state == "SUCCEEDED"
        and origin.task_upid
        and origin.completed_at
    ):
        return origin
    return None


def verified_parked_tasks(session: Session, origin: VmPowerOperation) -> frozenset[str]:
    assert origin.completed_at is not None
    tasks = session.scalars(
        select(VmSnapshotOperation.task_upid).where(
            VmSnapshotOperation.instance_id == origin.instance_id,
            VmSnapshotOperation.target_digest == origin.target_digest,
            VmSnapshotOperation.created_at >= origin.completed_at,
            VmSnapshotOperation.finished_at.is_not(None),
            VmSnapshotOperation.original_running.is_(False),
            VmSnapshotOperation.state == "SUCCEEDED",
            VmSnapshotOperation.action.in_(("CREATE", "RESTORE")),
            VmSnapshotOperation.task_upid.is_not(None),
        )
    )
    return frozenset(task for task in tasks if task is not None)


def actor_allowed(session: Session, actor_id: UUID) -> bool:
    actor = session.get(User, actor_id)
    credential = session.get(LocalCredential, actor_id)
    return bool(
        actor
        and actor.role == UserRole.ADMIN
        and actor.status == UserStatus.ACTIVE
        and not (credential and credential.password_must_change)
    )


def availability(
    session: Session, asset: WorkspaceInstance, now: datetime, scope: SnapshotScope
) -> str | None:
    from app.workspaces.registration import current_source

    fence = session.get(GuacamoleMaintenanceFence, "GLOBAL")
    if (fence and fence.phase != "IDLE") or scope.maintenance_hold:
        return "SNAPSHOT_MAINTENANCE"
    if snapshot_operation(session, asset.id):
        return "SNAPSHOT_IN_PROGRESS"
    if not asset.registration_source_marker:
        return "SNAPSHOT_ASSET_UNREGISTERED"
    try:
        source = current_source()
    except AppError:
        return "SNAPSHOT_ASSET_UNREGISTERED"
    if not source.permits(
        asset.proxmox_node, asset.proxmox_vm_id, asset.guacamole_connection_id or ""
    ):
        return "SNAPSHOT_ASSET_UNREGISTERED"
    ctl = power_control(session, asset.id)
    cap = session.get(VmSnapshotCapability, asset.id)
    if not cap or not now - timedelta(seconds=90) <= cap.observed_at <= now:
        return "SNAPSHOT_WORKER_UNAVAILABLE"
    if cap.error_code:
        return cap.error_code
    if not ctl or not matches(ctl, asset) or ctl.target_digest != cap.target_digest:
        return "SNAPSHOT_BINDING_CHANGED"
    return asset_block_reason(session, asset, ctl, scope)


def audit_snapshot(session: Session, op: VmSnapshotOperation, event: str, result: str) -> None:
    session.add(
        AuditLog(
            actor_user_id=op.actor_id,
            action=event,
            result=result,
            object_type="VM_SNAPSHOT",
            object_id=op.id,
            change_summary={
                "action": op.action,
                "state": op.state,
                "instance_id": str(op.instance_id),
                "snapshot_id": str(op.snapshot_id),
                "purpose": op.purpose,
                "error_code": op.error_code,
                "pve_task": op.task_upid,
            },
        )
    )


def request_snapshot(
    session: Session,
    instance_id: UUID,
    actor_id: UUID,
    request_id: UUID,
    *,
    purpose: str | None = None,
    restore: UUID | None = None,
) -> VmSnapshotOperation:
    action = "RESTORE" if restore is not None else "CREATE"
    # Authentication may have opened a repeatable-read view before the last lease was committed.
    session.rollback()
    asset = snapshot_asset(session, instance_id, lock=True)
    if not actor_allowed(session, actor_id):
        raise AppError("SNAPSHOT_NOT_AUTHORIZED", "Snapshot administrator required", 403)
    existing = session.get(
        VmSnapshotOperation, request_id, with_for_update=True, populate_existing=True
    )
    if existing:
        if (
            existing.actor_id != actor_id
            or existing.instance_id != instance_id
            or existing.action != action
            or existing.snapshot_id != (restore or request_id)
            or (action == "CREATE" and existing.purpose != purpose)
        ):
            raise AppError("SNAPSHOT_REQUEST_CONFLICT", "Request identifier already used", 409)
        return existing
    scope = snapshot_scope(session, asset)
    reason = availability(session, asset, utcnow(), scope)
    if reason:
        raise AppError(reason, "Snapshot operation unavailable", 409)
    assert_new_activity_allowed(
        session,
        target_instance_id=asset.id,
        proxmox_node=asset.proxmox_node,
        proxmox_vm_id=asset.proxmox_vm_id,
        connection_id=asset.guacamole_connection_id,
    )
    cap = session.get(VmSnapshotCapability, asset.id)
    assert cap is not None
    snapshot_time = None
    if restore is not None:
        owner = session.get(VmSnapshotOperation, restore)
        if (
            not owner
            or owner.instance_id != asset.id
            or owner.action != "CREATE"
            or owner.state != "SUCCEEDED"
            or owner.finished_at is None
            or not owner.pve_snapshot_time
        ):
            raise AppError("SNAPSHOT_NOT_FOUND", "Snapshot not found on this asset", 404)
        if owner.target_digest != cap.target_digest or not scope_matches(
            session, asset, owner, scope
        ):
            raise AppError("SNAPSHOT_BINDING_CHANGED", "Snapshot ownership has changed", 409)
        purpose = owner.purpose
        snapshot_time = owner.pve_snapshot_time
    assert purpose is not None
    op = VmSnapshotOperation(
        id=request_id,
        snapshot_id=restore or request_id,
        actor_id=actor_id,
        instance_id=asset.id,
        active_instance_id=asset.id,
        environment_id=SET_SCOPE,
        target_digest=cap.target_digest,
        action=action,
        pve_snapshot_time=snapshot_time,
        state="QUEUED",
        purpose=purpose,
    )
    session.add(op)
    session.flush()
    session.add(VmSnapshotScopeBinding(operation_id=op.id, scope_fingerprint=scope.fingerprint))
    ctl = power_control(session, asset.id, lock=True)
    if ctl and ctl.phase == "IDLE":
        cancel_idle(session, asset)
        audit_snapshot(session, op, "VM_SNAPSHOT_IDLE_TIMER_CANCELLED", "SUCCESS")
    audit_snapshot(session, op, "VM_SNAPSHOT_REQUESTED", "SUCCESS")
    session.commit()
    return op


def change_snapshot(
    db: Session, op: VmSnapshotOperation, state: str, code: str | None = None
) -> None:
    if op.state == state and op.error_code == code:
        return
    op.state, op.error_code, op.updated_at = state, code, utcnow()
    if state in {"SUCCEEDED", "FAILED"}:
        op.active_instance_id = None
        op.finished_at = op.updated_at
    audit_snapshot(db, op, "VM_SNAPSHOT_" + state, "FAILURE" if code else "SUCCESS")
