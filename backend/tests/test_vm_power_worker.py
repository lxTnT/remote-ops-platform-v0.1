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
from app.api.vm_power import Admission, Policy, edit_vm_power_policy, set_power_settings
from app.db.base import Base
from app.db.models import (
    EnvironmentType,
    Hospital,
    ProxmoxStatus,
    RemoteEnvironment,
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
        result = set_power_settings(
            ids.asset, Admission(enabled=True, revision=0), s, s.get(User, ids.admin)
        )
        assert result.enabled and result.worker_available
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
    with db() as s:
        ctl = s.get(VmPowerControl, ids.asset)
        asset = s.get(WorkspaceInstance, ids.asset)
        assert ctl.phase == "READY" and asset.proxmox_status == ProxmoxStatus.RUNNING
        assert power_admission(ctl, asset) == "BLOCKED"
        assert power_admission(ctl, asset, rid) == "WARM"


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
        assert s.get(VmPowerControl, ids.asset).last_error == "POWER_CAPACITY_INSUFFICIENT"
    assert peer.submissions == ["SHUTDOWN"]


def test_administrative_boundary_and_unregistered_worker(admin_context):
    factory, admin, operator = admin_context
    with factory() as s:
        instance_id = s.scalar(select(WorkspaceInstance.id))
    route = f"/api/v1/admin/workspace-instances/{instance_id}/vm-power"
    with _client(factory, admin=admin) as client:
        view = client.get(route)
        assert view.status_code == 200 and view.headers["Cache-Control"] == "no-store"
        assert not view.json()["enabled"] and not view.json()["target_allowed"]
        assert client.put(route, json={"enabled": True, "revision": 0}).status_code == 503
        policy = client.get("/api/v1/admin/settings/vm-power").json()
        assert policy == {"idle_minutes": 30, "revision": 0}
    with _client(factory, admin=None, operator=operator) as client:
        assert client.get(route).status_code == 403
        assert client.put(route, json={"enabled": True, "revision": 0}).status_code == 403
