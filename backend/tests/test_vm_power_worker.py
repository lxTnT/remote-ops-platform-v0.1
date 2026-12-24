"""Exercise the durable worker and real lease hooks with a deterministic PVE/RDP peer."""

from datetime import timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from test_p2_004_admin import _client
from test_p2_004_admin import admin_context as admin_context

from app.api.errors import AppError
from app.api.vm_power import (
    Admission,
    Policy,
    edit_vm_power_policy,
    power_settings,
    set_power_settings,
)
from app.db.base import Base
from app.db.models import (
    EnvironmentType,
    Hospital,
    ProxmoxStatus,
    RemoteEnvironment,
    RemoteEnvironmentAsset,
    RemoteEnvironmentStatus,
    User,
    UserRole,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLeaseAcquisition,
    WorkspacePolicy,
    utcnow,
)
from app.proxmox.power import PowerConfig, PowerError, Target, check_upid
from app.proxmox.provider import ProxmoxVmSnapshot
from app.tasks.vm_power import PowerWorker
from app.workspaces.capacity import CapacityNode, queue_progress
from app.workspaces.vm_power import (
    VmPowerControl,
    VmPowerOperation,
    cancel_idle,
    mark_released,
    power_admission,
    reserve_wake,
)
from app.workspaces.wake_request import WorkspaceWakeRequest


class Peer:
    def __init__(self, config):
        self.config = config
        self.identity = "pilot@pve!power"
        self.running = True
        self.submissions = []
        self.task_result = "running"
        self.lose_reply = False
        self.ready = False
        self.capacity = True
        self.pool_use = 10

    def _request(self, path):
        assert path.startswith("/access/permissions?")
        return {"/vms": {"VM.Audit": 1}}

    def _call(self, target, path):
        if path == "status":
            return {"memory": {"total": 220 << 30, "available": 100 << 30}, "cpu": 0.1}
        if path == "qemu":
            return [
                {
                    "vmid": t.vm_id,
                    "maxmem": 128 << 20,
                    "status": "running"
                    if self.state(t).status == ProxmoxStatus.RUNNING
                    else "stopped",
                }
                for t in self.config.targets
            ]
        if path == "lxc":
            return []
        if path == "storage":
            return [{"storage": "test", "total": 100, "used": self.pool_use, "active": 1}]
        if path == f"qemu/{target.vm_id}/config":
            return {"scsi0": "test:volume", "smbios1": f"uuid={target.vm_uuid}"}
        raise AssertionError(path)

    def state(self, t):
        return ProxmoxVmSnapshot(
            t.node,
            t.vm_id,
            "test",
            ProxmoxStatus.RUNNING if self.running else ProxmoxStatus.STOPPED,
            1,
            0,
            1,
            128 * 1024**2,
            utcnow(),
        )

    def check_capability(self, target):
        assert target in self.config.targets

    def can_start(self, target, snapshot):
        return self.capacity

    def verify_task_history(self, target, parked_upid):
        if parked_upid:
            assert self.submissions[-1] == "SHUTDOWN" and parked_upid == self.upid

    def submit(self, target, action):
        kind = "qmstart" if action == "START" else "qmshutdown"
        clock = int(utcnow().replace(tzinfo=timezone.utc).timestamp())
        self.upid = (
            f"UPID:{target.node}:00000010:00000011:{clock:08X}:"
            f"{kind}:{target.vm_id}:{self.identity}:"
        )
        self.submissions.append(action)
        if self.lose_reply:
            raise PowerError("POWER_RESPONSE_UNCONFIRMED")
        return self.upid

    def task_state(self, target, action, upid):
        assert check_upid(upid, target, action, self.identity)
        return self.task_result

    def rdp_ready(self, target):
        return self.ready


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_DATABASE_URL", "sqlite://")
    from app.core.config import get_settings

    get_settings.cache_clear()
    engine = create_engine("sqlite+pysqlite:///" + str(tmp_path / "pilot.db"))
    Base.metadata.create_all(engine)
    db = sessionmaker(engine)
    ids = SimpleNamespace(user=uuid4(), admin=uuid4(), hospital=uuid4(), env=uuid4(), asset=uuid4())
    with db.begin() as s:
        s.add(CapacityNode(node="qa", revision=1))
        s.add_all(
            [
                User(id=ids.user, name="test", role=UserRole.OPERATOR),
                User(id=ids.admin, name="admin", role=UserRole.ADMIN),
                Hospital(
                    id=ids.hospital, external_hospital_id="qa", name="Test", feishu_record_id="qa"
                ),
            ]
        )
        s.flush()
        s.add(
            RemoteEnvironment(
                id=ids.env,
                hospital_id=ids.hospital,
                name="test",
                environment_type=EnvironmentType.TEST,
                status=RemoteEnvironmentStatus.ENABLED,
                workspace_policy=WorkspacePolicy.DEDICATED,
            )
        )
        s.flush()
        s.add(
            WorkspaceInstance(
                id=ids.asset,
                dedicated_environment_id=ids.env,
                proxmox_vm_id=101,
                proxmox_node="qa",
                vm_name="test",
                guacamole_connection_id="synthetic-1",
                status=WorkspaceInstanceStatus.AVAILABLE,
                proxmox_status=ProxmoxStatus.RUNNING,
                proxmox_last_synced_at=utcnow(),
            )
        )
    target = Target(
        instance_id=ids.asset,
        node="qa",
        vm_id=101,
        vm_uuid=uuid4(),
        connection_id="synthetic-1",
        rdp_host="192.0.2.2",
    )
    config = PowerConfig(
        base_url="https://pve.invalid/api2/json",
        token_file=tmp_path / "token",
        ca_file=tmp_path / "ca",
        targets=[target],
    )
    peer = Peer(config)
    worker = PowerWorker(db, peer)
    worker.tick(target)
    with db() as s:
        result = power_settings(ids.asset, s, s.get(User, ids.admin))
        assert result.enabled and result.worker_available and result.effective_status == "ACTIVE"
    yield db, ids, target, worker, peer
    engine.dispose()
    get_settings.cache_clear()


def idle(db, ids):
    with db.begin() as s:
        mark_released(s, s.get(WorkspaceInstance, ids.asset), utcnow() - timedelta(minutes=31))


def wake(db, ids):
    rid = uuid4()
    with db.begin() as s:
        record = WorkspaceLeaseAcquisition(
            id=rid,
            user_id=ids.user,
            idempotency_key_hash=str(rid),
            request_fingerprint="f" * 64,
            result_error_code="WORKSPACE_STARTING",
            result_status_code=202,
        )
        s.add(record)
        s.flush()
        s.add(
            WorkspaceWakeRequest(
                id=rid,
                instance_id=ids.asset,
                environment_id=ids.env,
                duration_minutes=240,
                reason="pilot use",
                deadline_at=utcnow() + timedelta(minutes=15),
            )
        )
        reserve_wake(s, s.get(WorkspaceInstance, ids.asset), rid, utcnow())
    return rid


def test_release_and_competing_application_during_shutdown(lab):
    db, ids, t, w, peer = lab
    idle(db, ids)
    w.tick(t)
    assert peer.submissions == ["SHUTDOWN"]
    rid = wake(db, ids)
    w.tick(t)
    assert peer.submissions == ["SHUTDOWN"]
    peer.task_result = "ok"
    peer.running = False
    w.tick(t)
    with db() as s:
        ctl = s.get(VmPowerControl, ids.asset)
        assert ctl.phase == "STARTING" and ctl.wake_request_id == rid
        assert s.get(WorkspaceInstance, ids.asset).proxmox_status == ProxmoxStatus.STOPPED
    w.tick(t)
    assert peer.submissions == ["SHUTDOWN", "START"]
    peer.running = True
    w.tick(t)
    with db() as s:
        assert s.get(VmPowerControl, ids.asset).phase == "STARTING"
    peer.ready = True
    w.tick(t)
    # A worker restart after observing RDP readiness cannot consume API-only
    # registration or file policy and must leave the original request pending.
    PowerWorker(db, peer).tick(t)
    with db() as s:
        ctl = s.get(VmPowerControl, ids.asset)
        asset = s.get(WorkspaceInstance, ids.asset)
        assert ctl.phase == "READY" and asset.proxmox_status == ProxmoxStatus.RUNNING
        assert power_admission(ctl, asset) == "BLOCKED"
        assert power_admission(ctl, asset, rid) == "WARM"
        assert s.get(WorkspaceLeaseAcquisition, rid).lease_id is None
        assert ctl.wake_request_id == rid


def test_cancel_idle_and_unknown_outcome_recover_only_original(lab):
    db, ids, t, w, peer = lab
    idle(db, ids)
    with db.begin() as s:
        cancel_idle(s, s.get(WorkspaceInstance, ids.asset))
    w.tick(t)
    assert not peer.submissions
    idle(db, ids)
    peer.lose_reply = True
    w.tick(t)
    peer.running = False
    w.tick(t)
    w.tick(t)
    with db() as s:
        ctl = s.get(VmPowerControl, ids.asset)
        op = s.get(VmPowerOperation, ctl.operation_id)
        assert ctl.phase == "REVIEW" and op.state == "UNKNOWN" and op.task_upid is None
        opid = op.id
    assert peer.submissions == ["SHUTDOWN"]
    with pytest.raises(PowerError):
        w.recover_task(opid, peer.upid.replace(":101:", ":199:"))
    w.recover_task(opid, peer.upid)
    peer.task_result = "ok"
    w.tick(t)
    with db() as s:
        assert s.get(VmPowerControl, ids.asset).phase == "PARKED"
    assert peer.submissions == ["SHUTDOWN"]


def test_stopped_manually_is_not_parked_and_policy_version_guards(lab):
    db, ids, t, w, peer = lab
    idle(db, ids)
    peer.running = False
    w.tick(t)
    with db() as s:
        ctl = s.get(VmPowerControl, ids.asset)
        assert ctl.phase == "REVIEW" and not peer.submissions
        admin = s.get(User, ids.admin)
        assert edit_vm_power_policy(Policy(idle_minutes=15, revision=0), s, admin).revision == 1
        with pytest.raises(AppError, match=".*") as e:
            edit_vm_power_policy(Policy(idle_minutes=12, revision=0), s, admin)
        assert e.value.code == "POWER_POLICY_CONFLICT"


def test_pve_task_guard_fences_shutdown_or_external_repark_without_a_second_post(lab, monkeypatch):
    db, ids, target, w, peer = lab
    idle(db, ids)
    w.tick(target)
    original = peer.upid
    peer.running = False
    peer.task_result = "ok"
    w.tick(target)
    with db() as s:
        ctl = s.get(VmPowerControl, ids.asset)
        previous = ctl.operation_id
        assert ctl.phase == "PARKED"
    wake(db, ids)
    with db() as s:
        assert s.get(VmPowerControl, ids.asset).operation_id == previous

    def changed(_t, parked_upid):
        assert parked_upid == original
        raise PowerError("POWER_PARK_PROVENANCE_LOST")

    monkeypatch.setattr(peer, "verify_task_history", changed)
    w.tick(target)
    w.tick(target)
    assert peer.submissions == ["SHUTDOWN"]
    with db() as s:
        assert s.get(VmPowerControl, ids.asset).phase == "REVIEW"


def test_external_task_prohibits_shutdown_post(lab, monkeypatch):
    db, ids, target, w, peer = lab

    def external(_t, parked_upid):
        assert parked_upid is None
        raise PowerError("POWER_EXTERNAL_TASK_ACTIVE")

    monkeypatch.setattr(peer, "verify_task_history", external)
    idle(db, ids)
    w.tick(target)
    assert peer.submissions == []
    with db() as s:
        ctl = s.get(VmPowerControl, ids.asset)
        assert ctl.phase == "REVIEW" and ctl.last_error == "POWER_EXTERNAL_TASK_ACTIVE"


def test_binding_changed_during_preflight_never_dispatches(lab, monkeypatch):
    db, ids, t, w, peer = lab
    original = peer.state

    def change_scope(target):
        with db.begin() as s:
            s.get(RemoteEnvironment, ids.env).status = RemoteEnvironmentStatus.MAINTENANCE
        return original(target)

    monkeypatch.setattr(peer, "state", change_scope)
    idle(db, ids)
    w.tick(t)
    assert peer.submissions == []
    with db() as s:
        assert s.get(VmPowerControl, ids.asset).phase == "REVIEW"


def test_idle_deadline_and_inflight_node_limit_are_durable(lab):
    db, ids, target, w, peer = lab
    with db.begin() as s:
        mark_released(s, s.get(WorkspaceInstance, ids.asset), utcnow())
    w.tick(target)
    assert not peer.submissions
    idle_cutoff = utcnow() - timedelta(seconds=1)
    with db.begin() as s:
        s.get(VmPowerControl, ids.asset).idle_due_at = idle_cutoff
    w.tick(target)
    peer.running, peer.task_result = False, "ok"
    w.tick(target)
    wake(db, ids)
    previous = uuid4()
    with db.begin() as s:
        s.add(
            VmPowerOperation(
                id=previous,
                instance_id=ids.asset,
                node=target.node,
                vm_id=target.vm_id,
                target_digest=peer.config.target_digest(target),
                state="UNKNOWN",
                action="START",
                issued_at=utcnow(),
            )
        )
    w.tick(target)
    assert peer.submissions == ["SHUTDOWN"]

    with db.begin() as s:
        s.get(VmPowerOperation, previous).state = "FAILED"
    peer.capacity = False
    w.tick(target)
    with db() as s:
        ctl = s.get(VmPowerControl, ids.asset)
        assert ctl.phase == "STARTING" and not ctl.last_error
        assert queue_progress(s, ctl.wake_request_id)["reason"] == "MEMORY"
    assert peer.submissions == ["SHUTDOWN"]
    peer.capacity = True
    PowerWorker(db, peer).tick(target)
    assert peer.submissions == ["SHUTDOWN", "START"]


def test_administrative_boundary_and_unregistered_worker(admin_context):
    factory, admin, operator = admin_context
    with factory() as s:
        instance_id = s.scalar(select(WorkspaceInstance.id))
    route = f"/api/v1/admin/workspace-instances/{instance_id}/vm-power"
    with _client(factory, admin=admin) as client:
        view = client.get(route)
        assert view.status_code == 200 and view.headers["Cache-Control"] == "no-store"
        assert view.json()["enabled"] and not view.json()["target_allowed"]
        assert view.json()["effective_status"] == "PENDING"
        off = client.put(route, json={"enabled": False, "revision": 0})
        assert off.status_code == 200 and off.json()["effective_status"] == "DISABLED"
        assert client.get(route).json()["enabled"] is False
        assert client.put(route, json={"enabled": True, "revision": 0}).status_code == 409
        assert client.put(route, json={"enabled": True, "revision": 1}).json()["enabled"] is True
        policy = client.get("/api/v1/admin/settings/vm-power").json()
        assert policy == {"idle_minutes": 30, "revision": 0}
    with _client(factory, admin=None, operator=operator) as client:
        assert client.get(route).status_code == 403
        assert client.put(route, json={"enabled": True, "revision": 0}).status_code == 403


def test_two_assets_default_on_and_preconfigured_off_survive_worker_restart(lab):
    db, ids, target, worker, peer = lab
    second = target.model_copy(
        update={
            "instance_id": uuid4(),
            "vm_id": 102,
            "vm_uuid": uuid4(),
            "connection_id": "synthetic-2",
        }
    )
    with db.begin() as s:
        env = RemoteEnvironment(
            id=uuid4(),
            hospital_id=ids.hospital,
            name="second",
            environment_type=EnvironmentType.TEST,
            status=RemoteEnvironmentStatus.ENABLED,
            workspace_policy=WorkspacePolicy.DEDICATED,
        )
        s.add(env)
        s.flush()
        s.add(
            WorkspaceInstance(
                id=second.instance_id,
                dedicated_environment_id=env.id,
                vm_name="second",
                proxmox_node=second.node,
                proxmox_vm_id=second.vm_id,
                guacamole_connection_id=second.connection_id,
                status=WorkspaceInstanceStatus.AVAILABLE,
                proxmox_status=ProxmoxStatus.RUNNING,
                proxmox_last_synced_at=utcnow(),
            )
        )
    with db() as s:
        off = set_power_settings(
            second.instance_id,
            Admission(enabled=False, revision=0),
            s,
            s.get(User, ids.admin),
        )
        assert off.effective_status == "DISABLED" and not off.worker_available
    peer.config = peer.config.model_copy(update={"targets": [target, second]})
    worker = PowerWorker(db, peer)
    worker.tick(target)
    worker.tick(second)
    assert peer.submissions == []
    with db.begin() as s:
        for asset_id in (target.instance_id, second.instance_id):
            mark_released(s, s.get(WorkspaceInstance, asset_id), utcnow() - timedelta(minutes=31))
    worker = PowerWorker(db, peer)
    worker.tick(second)
    worker.tick(target)
    with db() as s:
        assert s.get(VmPowerControl, second.instance_id).phase == "ONLINE"
        assert not s.get(WorkspaceInstance, second.instance_id).vm_power_enabled
        assert s.get(VmPowerControl, target.instance_id).phase == "STOPPING"
    assert peer.submissions == ["SHUTDOWN"]


@pytest.mark.parametrize("submitted", [False, True])
def test_disable_cancels_countdown_or_finishes_only_original_shutdown(lab, submitted):
    db, ids, t, worker, peer = lab
    idle(db, ids)
    if submitted:
        worker.tick(t)
        rid = wake(db, ids)
    with db() as s:
        view = set_power_settings(
            ids.asset,
            Admission(enabled=False, revision=0),
            s,
            s.get(User, ids.admin),
        )
        assert view.effective_status == "DISABLED" and not view.idle_due_at
    peer.running, peer.task_result = False, "ok"
    for _ in range(3):
        PowerWorker(db, peer).tick(t)
    with db() as s:
        ctl = s.get(VmPowerControl, ids.asset)
        if submitted:
            assert ctl.phase == "PARKED" and ctl.wake_request_id is None
            assert s.get(VmPowerOperation, ctl.operation_id).state == "SUCCEEDED"
            assert (
                s.get(WorkspaceLeaseAcquisition, rid).result_error_code == "WORKSPACE_START_FAILED"
            )
            assert peer.submissions == ["SHUTDOWN"]
        else:
            assert ctl.phase == "ONLINE" and not peer.submissions


def test_unmanaged_shared_asset_stays_warm_and_never_enters_idle(lab):
    db, ids, t, worker, peer = lab
    with db.begin() as s:
        other = RemoteEnvironment(
            id=uuid4(),
            hospital_id=ids.hospital,
            name="other",
            environment_type=EnvironmentType.TEST,
            status=RemoteEnvironmentStatus.ENABLED,
            workspace_policy=WorkspacePolicy.DEDICATED,
            asset_list_enabled=True,
        )
        s.add(other)
        s.flush()
        s.add(
            RemoteEnvironmentAsset(remote_environment_id=other.id, workspace_instance_id=ids.asset)
        )
    worker.tick(t)
    idle(db, ids)
    worker.tick(t)
    with db() as s:
        view = power_settings(ids.asset, s, s.get(User, ids.admin))
        assert view.enabled and view.effective_reason == "DEDICATED_SCOPE_REQUIRED"
        assert (
            power_admission(s.get(VmPowerControl, ids.asset), s.get(WorkspaceInstance, ids.asset))
            == "WARM"
        )
        assert not view.idle_due_at
    assert not peer.submissions


def test_disarming_known_review_allows_normal_use_but_preserves_unknown(lab, monkeypatch):
    db, ids, t, worker, peer = lab
    idle(db, ids)
    monkeypatch.setattr(peer, "running", False)
    worker.tick(t)
    with db() as s:
        assert s.get(VmPowerControl, ids.asset).phase == "REVIEW"
        view = set_power_settings(
            ids.asset, Admission(enabled=False, revision=0), s, s.get(User, ids.admin)
        )
        assert view.phase == "ONLINE" and view.operation_id is None
        set_power_settings(
            ids.asset, Admission(enabled=True, revision=1), s, s.get(User, ids.admin)
        )
    peer.running, peer.lose_reply = True, True
    worker.tick(t)
    idle(db, ids)
    worker.tick(t)
    with db() as s:
        ctl = s.get(VmPowerControl, ids.asset)
        assert ctl.phase == "REVIEW"
        original = ctl.operation_id
        view = set_power_settings(
            ids.asset, Admission(enabled=False, revision=2), s, s.get(User, ids.admin)
        )
        assert view.phase == "REVIEW" and view.operation_id == original
        assert power_admission(ctl, s.get(WorkspaceInstance, ids.asset)) == "BLOCKED"
    assert peer.submissions == ["SHUTDOWN"]


def test_removed_target_permissions_cancel_deadline_and_do_not_arm_existing_idle(lab, monkeypatch):
    db, ids, target, _, peer = lab
    idle(db, ids)
    with monkeypatch.context() as m:

        def denied(_):
            raise PowerError("POWER_TARGET_NOT_AUTHORIZED")

        m.setattr(peer, "check_capability", denied)
        PowerWorker(db, peer).tick(target)
        with db() as s:
            view = power_settings(ids.asset, s, s.get(User, ids.admin))
            assert view.enabled and view.effective_status == "PENDING" and not view.idle_due_at
    PowerWorker(db, peer).tick(target)
    with db() as s:
        view = power_settings(ids.asset, s, s.get(User, ids.admin))
        assert view.effective_status == "ACTIVE" and not view.idle_due_at
    assert not peer.submissions
