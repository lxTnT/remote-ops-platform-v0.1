"""Durable queue and controller integration with synthetic node, API and VM facts."""

from datetime import timedelta
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import Response
from sqlalchemy import select
from test_vm_power_worker import lab as lab
from test_vm_power_worker import wake

from app.api.errors import AppError
from app.api.vm_power import (
    Admission,
    CapacityEdit,
    capacity_overview,
    save_capacity,
    set_power_settings,
)
from app.api.workspaces import cancel_wake
from app.db.models import (
    EnvironmentType,
    ProxmoxStatus,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    User,
    UserStatus,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseAcquisition,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
    utcnow,
)
from app.proxmox.power import PowerError
from app.tasks.vm_capacity import collect
from app.tasks.vm_power import PowerWorker
from app.tasks.workspace_finalizer import WorkspaceFinalizer
from app.workspaces.capacity import CapacityNode, NodePolicy, PowerEnrollment, queue_progress
from app.workspaces.service import acquire_lease, finalize_wake_acquisition
from app.workspaces.vm_power import VmPowerControl, mark_released
from app.workspaces.wake_request import WakeQueued, WorkspaceWakeRequest


def enroll(db, ids, mode="AUTO"):
    with db() as s:
        asset = s.get(WorkspaceInstance, ids.asset)
        return set_power_settings(
            ids.asset,
            Admission(
                enabled=mode != "MANUAL",
                revision=asset.vm_power_revision,
                mode=mode,
                exclusive=mode == "AUTO",
                confirm_enrollment=True,
            ),
            s,
            s.get(User, ids.admin),
        )


def stopped(lab, mode="AUTO"):
    db, ids, t, worker, peer = lab
    with db.begin() as s:
        s.get(WorkspaceInstance, ids.asset).proxmox_status = ProxmoxStatus.STOPPED
    peer.running = False
    assert enroll(db, ids, mode).enrolled
    worker.tick(t)
    assert not peer.submissions
    with db() as s:
        assert s.get(VmPowerControl, ids.asset).phase == "DORMANT"


@pytest.mark.parametrize("mode", ["AUTO", "ALWAYS_ON"])
def test_node_restart_recovers_on_original_request_only(lab, mode):
    db, ids, t, _, peer = lab
    stopped(lab, mode)
    worker = PowerWorker(db, peer)
    worker.tick(t)
    assert not peer.submissions
    with db() as s, pytest.raises(WakeQueued) as pending:
        acquire_lease(
            s,
            environment_id=ids.env,
            user_id=ids.user,
            reason="test",
            idempotency_key=str(uuid4()),
            duration_minutes=30,
        )
    key = pending.value.request_id
    worker.tick(t)
    assert peer.submissions == ["START"]
    peer.running, peer.task_result = True, "ok"
    PowerWorker(db, peer).tick(t)
    with db() as s:
        assert queue_progress(s, key)["stage"] == "WAIT_RDP"
        assert not s.get(WorkspaceLeaseAcquisition, key).lease_id
    peer.ready = True
    worker.tick(t)
    with db() as s:
        finalize_wake_acquisition(s, key)
        finalize_wake_acquisition(s, key)
        assert s.get(WorkspaceLeaseAcquisition, key).lease_id
        assert len(s.scalars(select(WorkspaceLease)).all()) == 1
    assert peer.submissions == ["START"]


@pytest.mark.parametrize("action", ["START", "SHUTDOWN"])
def test_runtime_dynamic_binding_takes_precedence_over_empty_static_map(lab, monkeypatch, action):
    from test_vm_power_worker import idle

    db, ids, target, worker, peer = lab
    peer.config = peer.config.model_copy(update={"dynamic_rdp": True, "rdp_endpoints": {}})
    if action == "START":
        stopped(lab)
        wake(db, ids)
    else:
        enroll(db, ids)
        idle(db, ids)
    resolved = []

    def endpoint(digest):
        resolved.append(digest)
        return ("192.0.2.8", 3389) if len(resolved) > 1 else None

    monkeypatch.setattr("app.tasks.vm_power._current_rdp_endpoint", endpoint)
    worker.tick(target)
    assert peer.submissions == []
    worker.tick(target)
    assert peer.submissions == [action]
    assert resolved == [peer.config.target_digest(target)] * 2


def test_missing_static_binding_cannot_dispatch(lab):
    db, ids, target, worker, peer = lab
    peer.config = peer.config.model_copy(update={"dynamic_rdp": False, "rdp_endpoints": {}})
    stopped(lab)
    wake(db, ids)
    worker.tick(target)
    assert not peer.submissions
    with db() as s:
        assert s.get(VmPowerControl, ids.asset).last_error == "POWER_TARGET_MISMATCH"


def test_always_on_and_manual_never_auto_shutdown(lab):
    db, ids, t, w, peer = lab
    for mode in ("ALWAYS_ON", "MANUAL"):
        enroll(db, ids, mode)
        with db.begin() as s:
            mark_released(s, s.get(WorkspaceInstance, ids.asset), utcnow() - timedelta(hours=1))
        w.tick(t)
        assert not peer.submissions
        with db() as s:
            assert not s.get(VmPowerControl, ids.asset).idle_due_at
    with db() as s:
        assert not s.get(PowerEnrollment, ids.asset)


def test_first_cold_inventory_confirmation_then_enrollment_needs_enabled_scope(lab):
    from app.db.models import RemoteEnvironmentAsset, WorkspaceReuseStatus
    from app.workspaces.assets import confirm_prepared_assets, pending_asset_confirmations
    from app.workspaces.resource_evaluator import evaluate_remote_environment

    db, ids, target, worker, peer = lab
    peer.running = False
    with db.begin() as s:
        env = s.get(RemoteEnvironment, ids.env)
        env.asset_list_enabled = True
        env.status = RemoteEnvironmentStatus.CONFIGURING
        s.add(
            RemoteEnvironmentAsset(remote_environment_id=ids.env, workspace_instance_id=ids.asset)
        )
        item = s.get(WorkspaceInstance, ids.asset)
        item.proxmox_status = ProxmoxStatus.STOPPED
        item.status = WorkspaceInstanceStatus.MAINTENANCE
        item.reuse_status = WorkspaceReuseStatus.CLEANUP_REQUIRED
        s.flush()
        confirm_prepared_assets(
            s, env, pending_asset_confirmations(s, [ids.asset]), admin_id=ids.admin, source_ip=None
        )
        assert item.reuse_status == WorkspaceReuseStatus.READY
    worker.tick(target)
    assert enroll(db, ids).enrolled
    worker.tick(target)
    with db.begin() as s:
        assert not evaluate_remote_environment(s, ids.env).requestable
        s.get(RemoteEnvironment, ids.env).status = RemoteEnvironmentStatus.ENABLED
        s.flush()
        assert evaluate_remote_environment(s, ids.env).wakeable_instance_ids == (ids.asset,)
    assert not peer.submissions
    wake(db, ids)
    worker.tick(target)
    assert peer.submissions == ["START"]


@pytest.mark.parametrize("blocker", ["maintenance", "disabled", "expired", "unconfirmed", "lost"])
def test_rechecks_waiting_owner_and_node_before_dispatch(lab, blocker, monkeypatch):
    db, ids, t, worker, peer = lab
    stopped(lab)
    key = wake(db, ids)
    with db.begin() as s:
        if blocker == "maintenance":
            s.get(WorkspaceInstance, ids.asset).status = WorkspaceInstanceStatus.MAINTENANCE
        if blocker == "disabled":
            s.get(User, ids.user).status = UserStatus.DISABLED
        if blocker == "expired":
            s.get(WorkspaceLeaseAcquisition, key).created_at -= timedelta(minutes=11)
        if blocker == "unconfirmed":
            s.get(CapacityNode, "qa").revision = 0
        if blocker == "lost":
            monkeypatch.setattr(peer, "_request", lambda _: {})
    worker.tick(t)
    assert not peer.submissions
    with db() as s:
        c = s.get(VmPowerControl, ids.asset)
        if blocker in {"unconfirmed", "lost"}:
            assert c.phase == "STARTING" and c.wake_request_id == key
            assert queue_progress(s, key)["reason"] in {"UNCONFIRMED", "UNKNOWN"}
        else:
            assert not c.wake_request_id
            assert (
                s.get(WorkspaceLeaseAcquisition, key).result_error_code == "WORKSPACE_START_FAILED"
            )


@pytest.mark.parametrize("dispatched", [True, False])
def test_cancel_before_or_after_pve_issue(lab, dispatched):
    db, ids, t, w, peer = lab
    stopped(lab)
    key = wake(db, ids)
    if dispatched:
        w.tick(t)
    with db() as s:
        with pytest.raises(AppError) as err:
            cancel_wake(key, s, s.get(User, ids.admin), Response())
        assert err.value.code == "POWER_QUEUE_CONFLICT"
        s.rollback()
        assert cancel_wake(key, s, s.get(User, ids.user), Response()) == {"cancelled": True}
    if dispatched:
        peer.running, peer.ready, peer.task_result = True, True, "ok"
    PowerWorker(db, peer).tick(t)
    with db() as s:
        finalize_wake_acquisition(s, key)
        record = s.get(WorkspaceLeaseAcquisition, key)
        assert record.result_error_code == "WORKSPACE_WAKE_CANCELLED" and not record.lease_id
        assert s.get(VmPowerControl, ids.asset).phase == ("IDLE" if dispatched else "DORMANT")
    assert peer.submissions == (["START"] if dispatched else [])


def test_node_policy_cas_and_sampling_history(lab):
    db, ids, t, _, peer = lab
    collect(db, peer, t)
    collect(db, peer, t)
    with db() as s:
        admin = s.get(User, ids.admin)
        view = capacity_overview(s, admin)["nodes"][0]
        assert view.metrics["running"] == 1 and len(view.history) == 1
        edit = CapacityEdit(node=t.node, revision=view.revision, policy=NodePolicy(max_running=12))
        assert save_capacity(edit, s, admin).revision == view.revision + 1
        with pytest.raises(AppError):
            save_capacity(edit, s, admin)


def test_early_reclaim_only_confirmed_idle_when_capacity_is_binding(lab):
    db, ids, t, w, peer = lab
    stopped(lab)
    other = t.model_copy(
        update=dict(instance_id=uuid4(), vm_id=102, vm_uuid=uuid4(), connection_id="two")
    )
    env = uuid4()
    now = utcnow()
    with db.begin() as s:
        s.get(CapacityNode, t.node).policy = NodePolicy(max_running=1).model_dump()
        s.add(
            RemoteEnvironment(
                id=env,
                hospital_id=ids.hospital,
                name="two",
                environment_type=EnvironmentType.TEST,
                status=RemoteEnvironmentStatus.ENABLED,
                workspace_policy=WorkspacePolicy.DEDICATED,
            )
        )
        s.flush()
        s.add(
            WorkspaceInstance(
                id=other.instance_id,
                dedicated_environment_id=env,
                vm_name="two",
                proxmox_node=t.node,
                proxmox_vm_id=other.vm_id,
                guacamole_connection_id=other.connection_id,
                status=WorkspaceInstanceStatus.AVAILABLE,
                proxmox_status=ProxmoxStatus.RUNNING,
                proxmox_last_synced_at=now,
            )
        )
        s.add(
            WorkspaceLease(
                workspace_instance_id=other.instance_id,
                remote_environment_id=env,
                user_id=ids.user,
                status=WorkspaceLeaseStatus.RELEASED,
                started_at=now - timedelta(minutes=9),
                released_at=now - timedelta(minutes=6),
                expected_end_at=now + timedelta(hours=1),
            )
        )
    peer.config = peer.config.model_copy(update={"targets": [t, other]})
    state = peer.state

    def by_vm(target):
        peer.running = target.vm_id == other.vm_id
        return state(target)

    peer.state = by_vm
    w.tick(other)
    with db() as s:
        set_power_settings(
            other.instance_id,
            Admission(
                enabled=True, revision=0, mode="AUTO", exclusive=True, confirm_enrollment=True
            ),
            s,
            s.get(User, ids.admin),
        )
        mark_released(s, s.get(WorkspaceInstance, other.instance_id), now - timedelta(minutes=6))
        s.commit()
    key = wake(db, ids)
    peer.pool_use = 95
    w.tick(t)
    w.tick(other)
    assert peer.submissions == []
    peer.pool_use = 55
    w.tick(t)
    with db() as s:
        assert queue_progress(s, key)["stage"] == "RECLAIMING"
    # The target disk fills after the selection but before sending shutdown.
    peer.pool_use = 95
    w.tick(other)
    assert not peer.submissions
    peer.pool_use = 55
    w.tick(t)
    w.tick(other)
    assert peer.submissions == ["SHUTDOWN"]
    w.tick(t)
    assert peer.submissions == ["SHUTDOWN"]


@pytest.mark.parametrize("issued", [False, True])
def test_queuing_timeout_without_worker_and_total_deadline(lab, issued):
    db, ids, target, worker, peer = lab
    stopped(lab)
    request = wake(db, ids)
    if issued:
        worker.tick(target)
    with db.begin() as s:
        s.get(WorkspaceLeaseAcquisition, request).created_at -= timedelta(minutes=11)
    finalizer = WorkspaceFinalizer(
        db, SimpleNamespace(workspace_release_finalize_batch_size=10), None
    )
    finalizer.finish_wakes(Event())
    with db.begin() as s:
        assert bool(s.get(VmPowerControl, ids.asset).wake_request_id) == issued
        s.get(WorkspaceWakeRequest, request).deadline_at = utcnow() - timedelta(seconds=1)
    finalizer.finish_wakes(Event())
    with db() as s:
        assert not s.get(VmPowerControl, ids.asset).wake_request_id
        assert (
            s.get(WorkspaceLeaseAcquisition, request).result_error_code == "WORKSPACE_START_FAILED"
        )
    peer.running = peer.ready = True
    peer.task_result = "ok"
    worker.tick(target)
    with db() as s:
        assert not s.get(WorkspaceLeaseAcquisition, request).lease_id
    assert peer.submissions == (["START"] if issued else [])


def test_transient_observation_and_issued_reservation_are_distinct(lab, monkeypatch):
    db, ids, target, worker, peer = lab
    stopped(lab)
    key = wake(db, ids)

    def timeout(_):
        raise PowerError("POWER_HTTP_ERROR")

    with monkeypatch.context() as m:
        m.setattr(peer, "check_capability", timeout)
        PowerWorker(db, peer).tick(target)
        assert not peer.submissions
    with db.begin() as s:
        s.get(CapacityNode, target.node).policy = NodePolicy(max_running=1).model_dump()
    worker.tick(target)
    assert peer.submissions == ["START"]
    collect(db, peer, target)
    with db() as s:
        view = capacity_overview(s, s.get(User, ids.admin))["nodes"][0]
        assert view.starting == 1 and view.waiting == 0
        assert view.metrics["slots"] == 0 and view.metrics["running"] == 0
        assert queue_progress(s, key)["stage"] == "STARTING"
