"""Continue one original acquisition across network waits and one bounded failover."""

from __future__ import annotations

from datetime import datetime, timedelta
from math import ceil
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.errors import AppError
from app.auth.hospital_access import lock_hospital_access
from app.core.config import get_settings
from app.db.models import WorkspaceInstance, WorkspaceLeaseAcquisition, utcnow
from app.workspaces.network import (
    AssetNetwork,
    Binding,
    NetworkWait,
    Observation,
    audit,
    inspect_address,
    network_state,
    record,
)
from app.workspaces.onboarding import lock_maintenance_fence
from app.workspaces.vm_power import (
    VmPowerOperation,
    cancel_idle,
    power_control,
    release_wake,
    reserve_wake,
)
from app.workspaces.wake_request import FAILED, STARTING, WorkspaceWakeRequest, wake_authorized


def reserve_network(
    db: Session,
    asset: WorkspaceInstance,
    key: UUID,
    now: datetime,
    *,
    cold: bool,
    wait: NetworkWait | None = None,
) -> None:
    policy = db.get(AssetNetwork, asset.id, with_for_update=True, populate_existing=True)
    if policy and policy.mode == "AUTO":
        if policy.reservation or not Binding.of(asset).matches(policy):
            raise AppError("WORKSPACE_BUSY", "Network reservation unavailable", 409)
        policy.reservation = key
        # The reservation itself blocks shutdown. Preserve the original IDLE
        # timer until a real lease is committed.
        if wait is None:
            wait = NetworkWait(request_id=key, first_instance_id=asset.id)
            db.add(wait)
    if wait is not None:
        if wait.started_at:
            wait.budget_seconds -= max(0, ceil((now - wait.started_at).total_seconds()))
        wait.address_seen = False
        wait.instance_id, wait.cold = asset.id, cold
        wait.started_at, wait.due_at = None if cold else now, now
        wait.finished = False
        wait.reason = None


def clear_recovery(db: Session, asset: WorkspaceInstance, policy: AssetNetwork) -> None:
    if not policy.recovery_start:
        return
    ctl = power_control(db, asset.id, lock=True)
    if ctl and ctl.phase == "IDLE" and ctl.operation_id == policy.recovery_start:
        from app.workspaces.vm_power import mark_released

        cancel_idle(db, asset)
        db.flush()
        mark_released(db, asset, utcnow())
    policy.recovery_start = None


def _limit(wait: NetworkWait) -> int:
    return wait.budget_seconds if wait.address_seen else min(180, wait.budget_seconds)


def progress(db: Session, key: UUID, pending: bool) -> dict[str, Any]:
    from app.workspaces.capacity import queue_progress

    wait = db.get(NetworkWait, key)
    info = queue_progress(db, key) if pending else {}
    if wait is None:
        return info
    info.update(network_reason=wait.reason, switched=wait.first_instance_id != wait.instance_id)
    if pending and wait.started_at:
        stage = network_state(wait.reason)
        info.update(
            stage=stage if stage in ("WAIT_DHCP", "WAIT_RDP", "WAIT_AGENT") else "STARTING",
            deadline_at=wait.started_at + timedelta(seconds=_limit(wait)),
            cancellable=True,
        )
    if pending and info["switched"] and not wait.started_at and not info.get("stage"):
        info.update(stage="SWITCHING", cancellable=True)
    return info


def _finish_failed(
    db: Session,
    wait: NetworkWait,
    req: WorkspaceWakeRequest,
    row: WorkspaceLeaseAcquisition,
    policy: AssetNetwork,
    now: datetime,
    problem: str,
) -> bool:
    from app.workspaces.resource_evaluator import evaluate_remote_environment

    original = req.instance_id
    wait.reason = problem
    policy.failures += 1
    policy.cooldown_until = now + timedelta(minutes=10)
    policy.retry_at = now + timedelta(seconds=30) if policy.failures < 3 else None
    release_wake(db, original, req.id)
    ctl = power_control(db, original, lock=True)
    if wait.cold and ctl and ctl.operation_id and ctl.phase == "IDLE":
        op = db.get(VmPowerOperation, ctl.operation_id)
        if (
            op
            and op.instance_id == original
            and op.action == "START"
            and op.state == "SUCCEEDED"
            and op.task_upid
            and op.issued_at >= row.created_at
            and op.target_digest == ctl.target_digest
        ):
            policy.recovery_start = op.id
            ctl.idle_due_at = policy.cooldown_until
        else:
            ctl.phase, ctl.idle_due_at = "ONLINE", None
    elif wait.cold and ctl and ctl.phase == "IDLE":
        ctl.phase, ctl.idle_due_at = "ONLINE", None
    audit(
        db,
        original,
        "VM_NETWORK_PREPARATION_FAILED",
        row.user_id,
        reason=problem,
        failures=policy.failures,
        request_id=str(req.id),
    )
    db.flush()
    spent = ceil((now - wait.started_at).total_seconds()) if wait.started_at else 0
    if wait.first_instance_id == original and now < req.deadline_at and spent < wait.budget_seconds:
        evaluation = evaluate_remote_environment(db, req.environment_id, for_update=True)
        if not evaluation.hard_error_code:
            for candidate in (*evaluation.safe_instance_ids, *evaluation.wakeable_instance_ids):
                if candidate == original:
                    continue
                asset = db.get(WorkspaceInstance, candidate, with_for_update=True)
                if asset is None:
                    continue
                cold = candidate in evaluation.wakeable_instance_ids
                req.instance_id = candidate
                db.flush()
                if not wake_authorized(db, req.id, candidate, now, locked=True):
                    req.instance_id = original
                    break
                if cold:
                    reserve_wake(db, asset, req.id, now)
                reserve_network(db, asset, req.id, now, cold=cold, wait=wait)
                audit(
                    db,
                    candidate,
                    "VM_NETWORK_ALTERNATE_SELECTED",
                    row.user_id,
                    request_id=str(req.id),
                )
                # A warm manual alternative must be acquired under these same locks.
                if not cold:
                    db.flush()
                    alternate = db.get(AssetNetwork, candidate)
                    if not alternate or alternate.mode == "MANUAL":
                        return True
                db.commit()
                return False
    row.result_error_code, row.result_status_code = FAILED, 409
    db.commit()
    return False


def retry_seconds(age: float) -> int:
    return 3 if age < 30 else 5 if age < 90 else 10


def prepare_network(db: Session, key: UUID) -> bool:
    """No DB lock is held during Guest Agent or RDP IO. Reject late results."""
    from app.workspaces.service import fail_wake_acquisition

    wait = db.get(NetworkWait, key)
    if not wait:
        return True
    now = utcnow()
    if wait.finished or wait.due_at > now:
        db.rollback()
        return False
    instance_id = wait.instance_id
    asset = db.get(WorkspaceInstance, instance_id)
    policy = db.get(AssetNetwork, instance_id)
    started = wait.started_at or now
    if wait.cold:
        ctl = power_control(db, instance_id)
        if not ctl or ctl.phase != "READY" or ctl.wake_request_id != key:
            db.rollback()
            fail_wake_acquisition(db, key, expired_only=True)
            return False
        op = db.get(VmPowerOperation, ctl.operation_id) if ctl.operation_id else None
        if op and op.action == "START":
            started = op.issued_at
    if not policy or policy.mode == "MANUAL":
        if (
            wait.first_instance_id != instance_id
            and wait.cold
            and now < started + timedelta(seconds=wait.budget_seconds)
        ):
            return True
        db.rollback()
        fail_wake_acquisition(db, key)
        return False
    if not asset or policy.reservation != key:
        db.rollback()
        fail_wake_acquisition(db, key)
        return False
    binding, revision, due = Binding.of(asset), policy.revision, wait.due_at
    until = started + timedelta(seconds=_limit(wait))
    timeout_reason = wait.reason or "NETWORK_TIMEOUT"
    db.expunge(policy)
    db.rollback()
    obs = (
        inspect_address(binding, policy, get_settings(), db)
        if utcnow() < until
        else Observation(now, None, timeout_reason)
    )
    lock_hospital_access(db)
    if lock_maintenance_fence(db).phase != "IDLE":
        db.rollback()
        return False
    row = db.get(WorkspaceLeaseAcquisition, key, with_for_update=True, populate_existing=True)
    req = db.get(WorkspaceWakeRequest, key, with_for_update=True, populate_existing=True)
    wait = db.get(NetworkWait, key, with_for_update=True, populate_existing=True)
    if (
        not req
        or not row
        or row.result_error_code != STARTING
        or row.lease_id
        or not wait
        or wait.finished
        or wait.instance_id != instance_id
        or req.instance_id != instance_id
        or wait.due_at != due
    ):
        db.rollback()
        return False
    asset = db.get(WorkspaceInstance, instance_id, with_for_update=True, populate_existing=True)
    policy = db.get(AssetNetwork, instance_id, with_for_update=True, populate_existing=True)
    now = utcnow()
    if (
        not policy
        or not asset
        or policy.reservation != key
        or policy.revision != revision
        or policy.mode != "AUTO"
        or binding != Binding.of(asset)
        or not wake_authorized(db, key, instance_id, now, locked=True)
    ):
        db.rollback()
        fail_wake_acquisition(db, key)
        return False
    if wait.started_at is None:
        ctl = power_control(db, instance_id, lock=True)
        op = db.get(VmPowerOperation, ctl.operation_id) if ctl and ctl.operation_id else None
        wait.started_at = op.issued_at if op and op.action == "START" else started
    age = (now - wait.started_at).total_seconds()
    expired = age >= _limit(wait)
    if expired:
        obs = Observation(now, None, timeout_reason)
    problem = record(db, policy, obs)
    wait.reason = problem
    if not expired and problem in (None, "RDP_NOT_READY"):
        wait.address_seen = True
    if expired or problem in (
        "ADDRESS_CONFLICT",
        "IDENTITY_CHANGED",
        "ADDRESS_INVALID",
        "AGENT_DISABLED",
    ):
        return _finish_failed(db, wait, req, row, policy, now, problem or "NETWORK_TIMEOUT")
    if problem:
        wait.due_at = min(
            now + timedelta(seconds=retry_seconds(age)),
            wait.started_at + timedelta(seconds=_limit(wait)),
        )
        db.commit()
        return False
    db.flush()
    return True


def recover_one(db: Session) -> None:
    """Look only at assets in the bounded recovery window, never scan the fleet."""
    now = utcnow()
    policy = db.scalar(
        select(AssetNetwork)
        .where(
            AssetNetwork.mode == "AUTO",
            AssetNetwork.retry_at <= now,
            AssetNetwork.cooldown_until > now,
            AssetNetwork.failures < 3,
            AssetNetwork.reservation.is_(None),
        )
        .order_by(AssetNetwork.retry_at)
        .limit(1)
    )
    if not policy:
        return
    asset = db.get(WorkspaceInstance, policy.instance_id)
    if not asset:
        return
    binding = Binding.of(asset)
    db.expunge(policy)
    db.rollback()
    obs = inspect_address(binding, policy, get_settings(), db)
    if lock_maintenance_fence(db).phase != "IDLE":
        db.rollback()
        return
    current = db.get(
        WorkspaceInstance, binding.instance_id, with_for_update=True, populate_existing=True
    )
    row = db.get(AssetNetwork, binding.instance_id, with_for_update=True, populate_existing=True)
    if (
        not current
        or Binding.of(current) != binding
        or not row
        or row.reservation
        or row.mode != "AUTO"
        or row.revision != policy.revision
        or row.retry_at != policy.retry_at
        or not row.cooldown_until
        or row.cooldown_until <= utcnow()
    ):
        db.rollback()
        return
    if record(db, row, obs):
        row.retry_at = utcnow() + timedelta(seconds=30)
    else:
        clear_recovery(db, current, row)
        audit(db, binding.instance_id, "VM_NETWORK_RECOVERED")
    db.commit()
