"""Node admission. Network reads are outside the writer fence, reservations are not."""

from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import VmSnapshotOperation, WorkspaceInstance, utcnow
from app.proxmox import capacity
from app.proxmox.power import PowerError, PowerProvider, Target
from app.workspaces.capacity import (
    PENDING,
    CapacityNode,
    CapacitySample,
    NodePolicy,
    PowerEnrollment,
    enrollment_matches,
    queue_deadline,
    queued,
    registered_ids,
)
from app.workspaces.onboarding import lock_maintenance_fence
from app.workspaces.vm_power import (
    DEFAULT_IDLE_MINUTES,
    VmPowerControl,
    VmPowerOperation,
    VmPowerPolicy,
    dedicated_scope,
    matches,
    worker_online,
)
from app.workspaces.wake_request import WorkspaceWakeRequest, wake_authorized

Sample = dict[str, Any]


def start_busy(db: Session, node: str) -> bool:
    return (
        db.scalar(
            select(VmPowerOperation.id)
            .where(
                VmPowerOperation.node == node,
                VmPowerOperation.action == "START",
                VmPowerOperation.state.in_(PENDING),
            )
            .limit(1)
            .with_for_update(read=True)
        )
        is not None
    )


def restoring(db: Session, node: str) -> bool:
    return (
        db.scalar(
            select(VmSnapshotOperation.id)
            .join(WorkspaceInstance, WorkspaceInstance.id == VmSnapshotOperation.active_instance_id)
            .where(WorkspaceInstance.proxmox_node == node, VmSnapshotOperation.action == "RESTORE")
            .limit(1)
            .with_for_update(read=True)
        )
        is not None
    )


def locked_node(db: Session, node: str) -> CapacityNode:
    row = db.get(CapacityNode, node, with_for_update=True, populate_existing=True)
    if row is None:
        row = CapacityNode(node=node)
        db.add(row)
        db.flush()
    return row


def reservations(db: Session, row: CapacityNode, sample: Sample) -> dict[int, int]:
    """Hold a disappearing VM until the actual power task has been reconciled."""
    held: dict[int, int] = {}
    for op in db.scalars(
        select(VmPowerOperation).where(
            VmPowerOperation.node == row.node, VmPowerOperation.state.in_(PENDING)
        )
    ):
        guest = sample["qemu"].get(str(op.vm_id))
        if not guest:
            raise PowerError("POWER_CAPACITY_UNKNOWN")
        amount = row.dispatch.get("budget", {}).get(str(op.id), 0)
        held[op.vm_id] = max(held.get(op.vm_id, 0), guest["maxmem"], amount)
    return held


def observe(db: Session, row: CapacityNode, sample: Sample, when: datetime) -> Sample:
    """Update hysteresis and the bounded five-minute dashboard history."""
    if row.sampled_at and row.sampled_at > when:
        raise PowerError("POWER_SAMPLE_SUPERSEDED")
    if not timedelta() <= utcnow() - when <= timedelta(seconds=30):
        raise PowerError("POWER_CAPACITY_UNKNOWN")
    registered = registered_ids(db, row.node)
    if any(str(vmid) not in sample["qemu"] for vmid in registered):
        raise PowerError("POWER_CAPACITY_UNKNOWN")
    policy = NodePolicy.model_validate(row.policy).model_dump()
    metrics = capacity.evaluate(
        sample,
        policy,
        registered,
        row.observation,
        when.replace(tzinfo=timezone.utc).timestamp(),
        reservations=reservations(db, row, sample),
    )
    row.observation, row.sampled_at = metrics, when
    bucket = when.replace(minute=when.minute // 5 * 5, second=0, microsecond=0)
    if db.get(CapacitySample, (row.node, bucket)) is None:
        point = {k: metrics[k] for k in ("running", "available_bytes", "cpu_percent")}
        point["waiting"] = len(queued(db, row.node))
        db.add(CapacitySample(node=row.node, bucket_at=bucket, metrics=point))
        db.execute(
            delete(CapacitySample).where(
                CapacitySample.node == row.node,
                CapacitySample.bucket_at < bucket - timedelta(days=7),
            )
        )
    return metrics


def collect(factory: sessionmaker[Session], provider: PowerProvider, target: Target) -> None:
    when = utcnow()
    try:
        sample = capacity.sample_node(provider, target)
    except PowerError:
        sample = None
    with factory.begin() as db:
        if lock_maintenance_fence(db).phase != "IDLE":
            return
        row = locked_node(db, target.node)
        if sample is not None:
            observe(db, row, sample, when)
        elif not row.sampled_at or row.sampled_at <= when:
            row.sampled_at = None


def waiting(
    row: CapacityNode,
    request_id: UUID,
    reason: str | None,
    pending: list[tuple[WorkspaceWakeRequest, datetime]],
) -> None:
    live = {str(request.id) for request, _ in pending}
    reasons = {k: v for k, v in row.dispatch.get("waiting", {}).items() if k in live}
    if reason:
        reasons[str(request_id)] = reason
    else:
        reasons.pop(str(request_id), None)
    row.dispatch = {**row.dispatch, "waiting": reasons}
    if row.dispatch.get("reclaim_for") == str(request_id):
        row.dispatch = {
            k: v for k, v in row.dispatch.items() if k not in ("reclaim_for", "victim", "checked")
        }


def turn(db: Session, row: CapacityNode, request_id: UUID, now: datetime) -> bool:
    """Only the head may dispatch; allow skipping a blocked disk on a different VM."""
    pending = queued(db, row.node)
    for request, created in pending:
        if request.id == request_id:
            return now < queue_deadline(request, created, row)
        if row.dispatch.get("waiting", {}).get(str(request.id)) != "STORAGE":
            return False
    return False


def select_idle(db: Session, node: CapacityNode, now: datetime) -> UUID | None:
    """Do not disturb an idle guest for CPU, storage, policy or telemetry failures."""
    policy = db.get(VmPowerPolicy, 1)
    regular = policy.idle_minutes if policy else DEFAULT_IDLE_MINUTES
    threshold = node.policy["pressure_idle_minutes"]
    if db.scalar(
        select(VmPowerOperation.id)
        .where(
            VmPowerOperation.node == node.node,
            VmPowerOperation.action == "SHUTDOWN",
            VmPowerOperation.state.in_(PENDING),
        )
        .limit(1)
    ):
        return None
    # A policy edit must never make a recently released guest appear older.
    from sqlalchemy import func

    from app.db.models import WorkspaceLease

    candidates = db.execute(
        select(
            VmPowerControl, WorkspaceInstance, PowerEnrollment, func.max(WorkspaceLease.released_at)
        )
        .join(WorkspaceInstance, WorkspaceInstance.id == VmPowerControl.instance_id)
        .join(PowerEnrollment, PowerEnrollment.instance_id == VmPowerControl.instance_id)
        .join(WorkspaceLease, WorkspaceLease.workspace_instance_id == VmPowerControl.instance_id)
        .where(
            VmPowerControl.node == node.node,
            VmPowerControl.enabled.is_(True),
            VmPowerControl.phase == "IDLE",
            VmPowerControl.wake_request_id.is_(None),
            VmPowerControl.idle_due_at.is_not(None),
            WorkspaceInstance.vm_power_enabled.is_(True),
            PowerEnrollment.mode == "AUTO",
            PowerEnrollment.exclusive.is_(True),
        )
        .group_by(VmPowerControl.instance_id, WorkspaceInstance.id, PowerEnrollment.instance_id)
        .order_by(func.max(WorkspaceLease.released_at), VmPowerControl.instance_id)
    )
    for ctl, asset, entry, released in candidates:
        if not released or released > now - timedelta(minutes=min(threshold, regular)):
            continue
        if (
            matches(ctl, asset)
            and worker_online(ctl, now)
            and enrollment_matches(entry, ctl.target_digest, dedicated_scope(db, asset))
        ):
            from app.api.errors import AppError
            from app.tasks.vm_power import _available

            try:
                _available(db, ctl, asset)
            except (PowerError, AppError):
                continue
            return UUID(str(asset.id))
    return None


def gate_start(
    db: Session,
    target: Target,
    request_id: UUID,
    sample: Sample | None,
    pools: list[str],
    when: datetime,
    hard_limit: bool,
) -> bool:
    """Called with the common activity fence and target lock, before recording ISSUING."""
    row = locked_node(db, target.node)
    pending = queued(db, target.node)
    if not row.revision:
        waiting(row, request_id, "UNCONFIRMED", pending)
        return False
    if (
        not turn(db, row, request_id, utcnow())
        or start_busy(db, target.node)
        or restoring(db, target.node)
    ):
        return False
    if not sample or not pools or row.dispatch.get("changed", "") >= when.isoformat():
        waiting(row, request_id, "UNKNOWN", pending)
        return False
    try:
        previous = row.observation
        observe(db, row, sample, when)
        result = capacity.evaluate(
            sample,
            row.policy,
            registered_ids(db, target.node),
            previous,
            when.replace(tzinfo=timezone.utc).timestamp(),
            vm_id=target.vm_id,
            pools=pools,
            reservations=reservations(db, row, sample),
        )
    except PowerError:
        waiting(row, request_id, "UNKNOWN", pending)
        return False
    reasons = set(result["reasons"])
    if not hard_limit:
        reasons.add("MEMORY")
    reason = result["reason"] or ("MEMORY" if reasons else None)
    if "STORAGE" in reasons:
        reason = "STORAGE"
    waiting(row, request_id, reason, pending)
    if reasons and reasons <= {"MEMORY", "COUNT"}:
        victim = select_idle(db, row, utcnow())
        if victim:
            row.dispatch = {
                **row.dispatch,
                "reclaim_for": str(request_id),
                "victim": str(victim),
                "checked": when.isoformat(),
            }
    return not reasons


def record_change(
    db: Session, node: str, operation_id: UUID | None = None, amount: int | None = None
) -> None:
    row = locked_node(db, node)
    budget = dict(row.dispatch.get("budget", {}))
    if operation_id:
        if amount:
            budget[str(operation_id)] = amount
        else:
            budget.pop(str(operation_id), None)
    row.dispatch = {
        "waiting": row.dispatch.get("waiting", {}),
        "changed": utcnow().isoformat(),
        "budget": budget,
    }
    row.sampled_at = None


def reclaim_request(db: Session, target: Target) -> UUID | None:
    row = db.get(CapacityNode, target.node)
    if row and row.dispatch.get("victim") == str(target.instance_id):
        return UUID(row.dispatch["reclaim_for"])
    return None


def can_reclaim(
    db: Session,
    target: Target,
    request_id: UUID,
    now: datetime,
    waiting_target: Target,
    digest: str,
    sample: Sample,
    pools: list[str],
    when: datetime,
    hard_limit: bool,
) -> bool:
    row = locked_node(db, target.node)
    if (
        not row.revision
        or reclaim_request(db, target) != request_id
        or not turn(db, row, request_id, now)
        or start_busy(db, target.node)
        or restoring(db, target.node)
        or row.sampled_at is None
        or not row.dispatch.get("checked")
        or now - datetime.fromisoformat(row.dispatch["checked"]) > timedelta(seconds=15)
        or row.observation.get("cpu_paused")
        or not timedelta() <= now - row.sampled_at <= timedelta(seconds=15)
        or row.dispatch.get("waiting", {}).get(str(request_id)) not in {"COUNT", "MEMORY"}
    ):
        return False
    for request, _ in queued(db, target.node):
        if request.id != request_id or request.instance_id != waiting_target.instance_id:
            continue
        ctl = db.get(
            VmPowerControl, request.instance_id, with_for_update=True, populate_existing=True
        )
        asset = db.get(
            WorkspaceInstance, request.instance_id, with_for_update=True, populate_existing=True
        )
        if (
            not ctl
            or not asset
            or not asset.vm_power_enabled
            or not ctl.enabled
            or ctl.phase != "STARTING"
            or ctl.target_digest != digest
            or not worker_online(ctl, now)
            or not wake_authorized(db, request_id, request.instance_id, now, locked=True)
        ):
            return False
        from app.api.errors import AppError
        from app.tasks.vm_power import _available

        try:
            _available(db, ctl, asset)
        except (PowerError, AppError):
            return False
        if gate_start(db, waiting_target, request_id, sample, pools, when, hard_limit):
            return False
        return (
            reclaim_request(db, target) == request_id
            and row.dispatch.get("checked") == when.isoformat()
        )
    return False
