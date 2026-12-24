"""End-to-end scheduling against a file-backed synthetic DB and a fake PVE/RDP peer."""

import threading
from collections import Counter
from dataclasses import replace
from datetime import timedelta
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from test_vm_power_worker import Peer
from test_vm_power_worker import lab as lab

from app.api.vm_power import Admission, set_power_settings
from app.db.models import (
    EnvironmentType,
    ProxmoxStatus,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    User,
    UserRole,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseSlot,
    WorkspacePolicy,
    utcnow,
)
from app.tasks.vm_capacity import collect, start_busy
from app.tasks.vm_power import PowerWorker, serve
from app.workspaces.capacity import CapacityNode, PowerEnrollment, queue_progress, queued
from app.workspaces.service import acquire_lease, finalize_wake_acquisition
from app.workspaces.vm_power import VmPowerControl, VmPowerOperation
from app.workspaces.wake_request import WakeQueued


class Fleet(Peer):
    """Each guest becomes running separately, after a successful start task."""

    def __init__(self, config):
        super().__init__(config)
        self.online = {t.vm_id for t in config.targets[:10]}
        self.starts = []
        self.reads = Counter()

    def _call(self, target, path):
        self.reads[path] += 1
        if path == "qemu":
            return [
                {
                    "vmid": t.vm_id,
                    "maxmem": 8 << 30,
                    "status": "running" if t.vm_id in self.online else "stopped",
                }
                for t in self.config.targets
            ]
        return super()._call(target, path)

    def state(self, t):
        status = ProxmoxStatus.RUNNING if t.vm_id in self.online else ProxmoxStatus.STOPPED
        return replace(super().state(t), status=status, memory_max_bytes=8 << 30)

    def submit(self, target, action):
        assert action == "START" and target.vm_id not in self.online
        self.starts.append(target.vm_id)
        return super().submit(target, action)


@pytest.fixture
def fleet(lab):
    db, ids, first, _, peer = lab
    targets = [first]
    environments = {first.vm_id: ids.env}
    users = []
    with db.begin() as s:
        for n in range(1, 40):
            t = first.model_copy(update={
                "vm_id": first.vm_id + n, "instance_id": uuid4(),
                "vm_uuid": uuid4(), "connection_id": f"fixture-{n}",
            })
            targets.append(t)
            env = RemoteEnvironment(
                id=uuid4(), hospital_id=ids.hospital, name=f"Env {n}",
                environment_type=EnvironmentType.TEST, status=RemoteEnvironmentStatus.ENABLED,
                workspace_policy=WorkspacePolicy.DEDICATED,
            )
            environments[t.vm_id] = env.id
            s.add(env)
            s.flush()
            s.add(WorkspaceInstance(
                id=t.instance_id, dedicated_environment_id=env.id, vm_name=f"VM {n}",
                proxmox_node=t.node, proxmox_vm_id=t.vm_id, guacamole_connection_id=t.connection_id,
                status=WorkspaceInstanceStatus.AVAILABLE,
                proxmox_status=ProxmoxStatus.RUNNING if n < 10 else ProxmoxStatus.STOPPED,
                proxmox_last_synced_at=utcnow(),
            ))
        for n in range(10):
            users.append(uuid4())
            s.add(User(id=users[-1], name=f"Operator {n}", role=UserRole.OPERATOR))
    pve = Fleet(peer.config.model_copy(update={"targets": targets}))
    worker = PowerWorker(db, pve)
    for target in targets:
        worker.tick(target)
        with db() as s:
            set_power_settings(
                target.instance_id, Admission(
                    enabled=True, mode="AUTO", revision=0, confirm_enrollment=True, exclusive=True
                ), s, s.get(User, ids.admin),
            )
    # Simulate the first observation after boot. No previous platform shutdown exists.
    worker = PowerWorker(db, pve)
    for t in targets:
        worker.tick(t)
    assert not pve.submissions
    with db() as s:
        assert s.scalar(select(func.count()).select_from(PowerEnrollment)) == 40
        assert Counter(s.scalars(select(VmPowerControl.phase))) == {"DORMANT": 30, "ONLINE": 10}
        assert s.get(CapacityNode, first.node).policy["max_running"] == 14
    return db, pve, targets, users, environments


def test_forty_managed_guests_restart_and_ten_requests_admit_exactly_four(fleet):
    db, peer, targets, users, envs = fleet
    waiting = targets[10:20]
    requests = []
    started = monotonic()
    for target, user in zip(waiting, users, strict=True):
        with db() as s:
            args = dict(
                user_id=user, environment_id=envs[target.vm_id], reason="capacity QA",
                duration_minutes=60, idempotency_key=f"capacity-{target.vm_id}",
            )
            with pytest.raises(WakeQueued) as first:
                acquire_lease(s, **args)
            with pytest.raises(WakeQueued) as retry:
                acquire_lease(s, **args)
            assert first.value.request_id == retry.value.request_id
            requests.append(first.value.request_id)
    with db() as s:
        assert [row.id for row, _ in queued(s, "qa")] == requests
        assert s.scalar(select(func.count()).select_from(WorkspaceLease)) == 0
    collect(db, peer, targets[0])
    with db() as s:
        assert s.get(CapacityNode, "qa").observation["slots"] == 4
    # The first applicant has no competing queue predecessor. A previous
    # unconfirmed operation on a different guest must still fence this node.
    with db.begin() as s:
        unresolved_id = uuid4()
        s.add(VmPowerOperation(
            id=unresolved_id, instance_id=targets[0].instance_id, node="qa",
            vm_id=targets[0].vm_id, target_digest=peer.config.target_digest(targets[0]),
            state="UNKNOWN", action="START", issued_at=utcnow(),
        ))
    PowerWorker(db, peer).tick(waiting[0])
    assert not peer.starts
    with db.begin() as s:
        previous = s.get(VmPowerOperation, unresolved_id)
        previous.state, previous.completed_at = "SUCCEEDED", utcnow()
    for n, target in enumerate(waiting[:4]):
        worker = PowerWorker(db, peer)
        peer.task_result, peer.ready = "running", False
        # Deliberately poll the rest first: target iteration order must not grant priority.
        for other in reversed(waiting[n:]):
            worker.tick(other)
        assert peer.starts == [t.vm_id for t in waiting[: n + 1]]
        with db() as s:
            assert start_busy(s, "qa")
            assert queue_progress(s, requests[n])["stage"] == "STARTING"
        # Process loss while the start is still in flight. A second worker sees
        # the original operation, not a new start. RDP readiness is also required.
        worker = PowerWorker(db, peer)
        worker.tick(target)
        worker.tick(waiting[n + 1])
        peer.task_result = "ok"
        peer.online.add(target.vm_id)
        worker.tick(target)
        with db() as s:
            assert start_busy(s, "qa")
            assert queue_progress(s, requests[n])["stage"] == "WAIT_RDP"
            assert s.scalar(select(func.count()).select_from(WorkspaceLease)) == n
        peer.ready = True
        ready_at = utcnow()
        PowerWorker(db, peer).tick(target)
        with db() as s:
            assert not start_busy(s, "qa")
            finalize_wake_acquisition(s, requests[n])
            finalize_wake_acquisition(s, requests[n])
            lease = s.scalars(select(WorkspaceLease).where(
                WorkspaceLease.workspace_instance_id == target.instance_id
            )).one()
            assert lease.user_id == users[n] and lease.started_at >= ready_at
            assert lease.expected_end_at - lease.started_at == timedelta(hours=1)
    for _ in range(2):
        worker = PowerWorker(db, peer)
        for t in waiting:
            worker.tick(t)
    assert len(peer.online) == 14
    assert peer.submissions == ["START"] * 4
    assert peer.starts == [t.vm_id for t in waiting[:4]]
    with db() as s:
        assert s.scalar(select(func.count()).select_from(VmPowerOperation).where(
            VmPowerOperation.id != unresolved_id
        )) == 4
        assert s.scalar(select(func.count()).select_from(WorkspaceLeaseSlot)) == 4
        assert s.scalar(select(func.count()).select_from(WorkspaceLease)) == 4
        assert [row.id for row, _ in queued(s, "qa")] == requests[4:]
        assert queue_progress(s, requests[4])["reason"] == "COUNT"
        assert queue_progress(s, requests[-1])["ahead"] == 5
        assert s.get(CapacityNode, "qa").observation["slots"] == 0
        assert "REVIEW" not in s.scalars(select(VmPowerControl.phase)).all()
    print(f"dispatch simulation: {monotonic()-started:.3f}s; QEMU reads={peer.reads['qemu']}")


def test_one_stalled_target_does_not_block_other_guests_or_node_sampling(fleet, monkeypatch):
    db, peer, targets, _, _ = fleet
    worker = PowerWorker(db, peer)
    stopping = threading.Event()
    stalled = threading.Event()
    release = threading.Event()
    progress = threading.Event()
    complete = set()
    snapshot_checks = set()
    lock = threading.Lock()
    errors = []
    original_tick = worker.tick
    original_check = peer.check_capability

    def delayed(target):
        if target == targets[0]:
            stalled.set()
            if not release.wait(10):
                errors.append("slow target timed out")
        original_check(target)

    def completed(target):
        try:
            original_tick(target)
            with lock:
                complete.add(target.vm_id)
                if len(complete) == 39:
                    progress.set()
        except Exception as exc:
            errors.append(type(exc).__name__)
            raise

    def snapshot(target):
        with lock:
            snapshot_checks.add(target.vm_id)

    monkeypatch.setattr(peer, "check_capability", delayed)
    monkeypatch.setattr(worker, "tick", completed)
    driver = threading.Thread(
        target=serve, args=(worker, SimpleNamespace(tick=snapshot), stopping), daemon=True
    )
    start = monotonic()
    driver.start()
    try:
        assert stalled.wait(3)
        assert progress.wait(5), errors
        assert targets[0].vm_id not in complete
        assert len(snapshot_checks) == 40
        with db() as s:
            assert s.get(CapacityNode, "qa").observation["running"] == 10
        print(f"39 other targets progressed after {monotonic()-start:.3f}s")
    finally:
        stopping.set()
        release.set()
        driver.join(timeout=5)
    assert not driver.is_alive()
    assert len(complete) == 40
    assert not errors
    assert not peer.starts
