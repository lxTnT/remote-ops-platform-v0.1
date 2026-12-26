"""Power inventory expansion, DHCP waits and recovery use isolated fixture peers."""

import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from test_dynamic_power_endpoint import _exchange
from test_dynamic_power_endpoint import host as host
from test_dynamic_power_endpoint import scope as scope
from test_dynamic_power_endpoint import worker as worker
from test_vm_power_provider import transport as transport
from test_vm_power_worker import idle, wake
from test_vm_power_worker import lab as lab
from test_vm_snapshots import request, state
from test_vm_snapshots import snapshot_lab as snapshot_lab

from app.db.models import (
    WorkspaceInstance,
    WorkspaceLease,
    WorkspaceLeaseAcquisition,
    WorkspaceLeaseStatus,
    utcnow,
)
from app.proxmox import power
from app.proxmox.power import PowerError, PowerRejected, RegisteredTarget
from app.tasks.vm_power import PowerWorker
from app.workspaces.capacity import PowerEnrollment
from app.workspaces.network import AssetNetwork
from app.workspaces.vm_power import VmPowerControl, VmPowerOperation

MAC = "02:01:02:03:04:05"


def _network(t):
    return AssetNetwork(
        instance_id=t.instance_id, node=t.node, vm_id=t.vm_id, connection_id=t.connection_id,
        mode="AUTO", mac=MAC, vm_uuid=t.vm_uuid, revision=1, subnet="10.1.1.0/24",
    )


def _candidate(t):
    return RegisteredTarget(
        instance_id=t.instance_id, node=t.node, vm_id=t.vm_id, connection_id=t.connection_id,
        vm_uuid=t.vm_uuid, mac=MAC,
    )


def test_new_host_scope_is_distinct_from_pinned_and_snapshot_authority(host, scope):
    config = scope.config
    first = config.targets[0]
    extra = _candidate(first).model_copy(update={
        "instance_id": uuid4(), "vm_id": 903, "vm_uuid": uuid4(), "connection_id": "third",
    })
    scope.projection["declarations"].append({
        "provider": "primary", "proxmox_node": extra.node, "proxmox_vm_id": 903,
        "connection_id": extra.connection_id, "certificate_policy": "STRICT",
    })
    scope.values["APP_REGISTRATION_SOURCE_JSON"] = json.dumps(scope.projection)
    assert host.supplemental_declarations(scope.values, scope.api, scope.raw) == {}
    scope.api["Config"]["Env"] = [f"{k}={v}" for k, v in scope.values.items()]
    keys = host.supplemental_declarations(scope.values, scope.api, scope.raw)
    lookup = config.endpoint_digest(extra)
    assert set(keys) == {lookup}
    assert config.target_digest(extra) != lookup
    assert config.endpoint_digest(first) == config.target_digest(first)
    allowed = host.registered_snapshot_targets(scope.values, scope.api, scope.raw)
    assert allowed == {config.target_digest(first)}
    server = host.SnapshotAdmissionServer(
        None, lambda query: query in allowed,
        endpoint=lambda query: ["test.invalid", 3390] if query in keys else None,
    )
    assert _exchange(server, lookup.encode() + b"\n") == b"0"
    assert _exchange(server, lookup.encode() + b"+") == b"1"
    assert _exchange(server, b"0" * 64 + b"+") == b"0"
    assert json.loads(_exchange(server, lookup.encode() + b"?")) == ["test.invalid", 3390]


def test_newly_registered_target_gets_heartbeat_but_no_unapproved_power(
    lab, transport, monkeypatch
):
    db, ids, t, _, _ = lab
    provider, pinned, _, _ = transport
    cfg = provider.config
    dynamic = _candidate(t)
    provider.config = cfg.model_copy(update={
        "dynamic_rdp": True, "registration_digests": [cfg.endpoint_digest(dynamic)],
    })
    w = PowerWorker(db, provider)
    assert w.refresh_targets() == (pinned,)
    with db.begin() as s:
        s.get(WorkspaceInstance, ids.asset).registration_source_marker = str(uuid4())
        s.add(_network(t))
        s.delete(s.get(VmPowerControl, ids.asset))
    assert w.refresh_targets() == (pinned, dynamic)
    monkeypatch.setattr("app.tasks.vm_power._current_rdp_endpoint", lambda *a: ("ok.invalid", 3389))
    monkeypatch.setattr(provider, "check_capability", lambda *_: None)
    w.tick(dynamic)
    w.tick(dynamic)
    with db.begin() as s:
        ctl = s.get(VmPowerControl, t.instance_id)
        assert ctl and not ctl.enabled and ctl.target_digest == cfg.target_digest(dynamic)
        assert not s.get(PowerEnrollment, t.instance_id)
        s.get(AssetNetwork, t.instance_id).ipv4 = "10.1.1.2"
    assert w.refresh_targets() == (pinned, dynamic)
    for attr in ("vm_id", "instance_id", "vm_uuid", "connection_id"):
        conflict = dynamic.model_copy(update={attr: getattr(pinned, attr)})
        provider.refresh_registrations([conflict])
        assert provider.live_targets() == (pinned,)
    with db.begin() as s:
        s.get(AssetNetwork, t.instance_id).connection_id = "different"
    assert w.refresh_targets() == (pinned,)
    with pytest.raises(PowerError, match="POWER_TARGET_NOT_ALLOWED"):
        provider.state(dynamic)


def test_registered_power_requires_fresh_config_and_rejects_invalid_pins(transport, monkeypatch):
    provider, pinned, requests, responses = transport
    extra = RegisteredTarget(
        instance_id=uuid4(), node=pinned.node, vm_id=204, vm_uuid=uuid4(),
        connection_id="extra", mac=MAC,
    )
    digest = provider.config.endpoint_digest(extra)
    provider.config = provider.config.model_copy(update={
        "dynamic_rdp": True, "registration_digests": [digest],
    })
    provider.refresh_registrations([extra])
    assert not provider.rdp_ready(extra)
    responses["qemu/204/config"] = {
        "smbios1": "uuid=" + str(extra.vm_uuid),
        "net0": "virtio=02:00:00:00:00:03,bridge=br",
    }
    with pytest.raises(PowerError, match="POWER_TARGET_MISMATCH"):
        provider.state(extra)
    client = MagicMock()
    client.recv.return_value = b"0"
    monkeypatch.setattr(power, "socket", SimpleNamespace(
        AF_UNIX=0, SOCK_STREAM=1, socket=lambda *a: client,
    ))
    with pytest.raises(PowerRejected, match="POWER_REGISTRATION_UNAVAILABLE"):
        provider.submit(extra, "START")
    client.sendall.assert_called_once_with(digest.encode() + b"+")
    assert not any(method == "POST" for _, method, _ in requests)


def test_recovery_provenance_rejects_new_external_activity(transport, monkeypatch):
    provider, target, _, _ = transport
    upid = "UPID:qa-node:00000001:00000002:00000003:qmstart:200:synthetic@pve!power:"
    original = {
        "type": "qmstart", "status": "OK", "id": "200", "starttime": 3, "endtime": 4,
    }
    rows = {upid: original}
    monkeypatch.setattr(
        provider, "_task_window",
        lambda t, query, deadline: rows if query["source"] == "all" else {},
    )
    provider.verify_task_history(target, None, recovery_start=upid)
    rows["other"] = {"type": "qmreset", "id": "200", "starttime": 20, "endtime": 21}
    with pytest.raises(PowerError, match="POWER_PARK_PROVENANCE_LOST"):
        provider.verify_task_history(target, None, recovery_start=upid)


def test_network_wake_never_connects_to_configured_fallback(lab, monkeypatch):
    db, ids, t, w, peer = lab
    idle(db, ids)
    w.tick(t)
    peer.task_result, peer.running = "ok", False
    w.tick(t)
    rid = wake(db, ids)
    with db.begin() as s:
        s.get(WorkspaceInstance, t.instance_id).registration_source_marker = str(uuid4())
        network = _network(t)
        network.reservation = rid
        s.add(network)
    prior = peer._call
    monkeypatch.setattr(peer, "_call", lambda target, path: (
        {"smbios1": "uuid=" + str(t.vm_uuid), "net0": "virtio=" + MAC}
        if path.endswith("config?current=1") else prior(target, path)
    ))
    monkeypatch.setattr(peer, "rdp_ready", lambda *_: pytest.fail("static fallback"))
    w.tick(t)
    assert peer.submissions == ["SHUTDOWN", "START"]
    peer.running = True
    w.tick(t)
    with db() as s:
        ctl = s.get(VmPowerControl, t.instance_id)
        assert (ctl.phase, ctl.wake_request_id) == ("READY", rid)
        assert s.get(WorkspaceLeaseAcquisition, rid).lease_id is None


@pytest.mark.parametrize("block", ["reservation", "lease", "external", "wrong_id", "early", None])
def test_network_timeout_shutdown_requires_original_unused_start(lab, monkeypatch, block):
    db, ids, t, w, peer = lab
    now = utcnow()
    operation_id = uuid4()
    digest = peer.config.target_digest(t)
    upid = f"UPID:qa:00000001:00000002:00000003:qmstart:{t.vm_id}:{peer.identity}:"
    with db.begin() as s:
        s.get(WorkspaceInstance, ids.asset).registration_source_marker = str(uuid4())
        ctl = s.get(VmPowerControl, t.instance_id)
        ctl.phase, ctl.operation_id = "IDLE", operation_id
        ctl.idle_due_at = now - timedelta(seconds=3)
        if block == "early":
            ctl.idle_due_at = now + timedelta(minutes=5)
        s.add(PowerEnrollment(
            instance_id=t.instance_id, target_digest=digest, mode="AUTO", exclusive=True,
            environment_id=ids.env, confirmed_at=now - timedelta(hours=2),
        ))
        s.add(VmPowerOperation(
            id=operation_id, action="START", state="SUCCEEDED", instance_id=t.instance_id,
            node=t.node, vm_id=t.vm_id, target_digest=digest, task_upid=upid,
            issued_at=now - timedelta(minutes=15), completed_at=now - timedelta(minutes=14),
        ))
        network = _network(t)
        network.recovery_start = operation_id if block != "wrong_id" else uuid4()
        network.reservation = uuid4() if block == "reservation" else None
        s.add(network)
        if block == "lease":
            s.add(WorkspaceLease(
                user_id=ids.user, workspace_instance_id=ids.asset, remote_environment_id=ids.env,
                status=WorkspaceLeaseStatus.RELEASED, started_at=now - timedelta(minutes=8),
                expected_end_at=now + timedelta(minutes=5), last_activity_at=now, released_at=now,
            ))
    prior = peer._call
    monkeypatch.setattr(peer, "_call", lambda target, path: (
        {"smbios1": "uuid=" + str(t.vm_uuid), "net0": "virtio=" + MAC}
        if path.endswith("config?current=1") else prior(target, path)
    ))

    def check(target, parked, *, recovery_start):
        assert target == t and parked is None and recovery_start == upid
        if block == "external":
            raise PowerError("POWER_EXTERNAL_TASK_ACTIVE")

    monkeypatch.setattr(peer, "verify_task_history", check)
    w.tick(t)
    assert peer.submissions == ([] if block else ["SHUTDOWN"])


def test_guest_address_overrides_host_only_and_rechecks_private_port(worker):
    target = worker.config.targets[0]
    worker.replies.extend([b'["stale.invalid",3391]\n'] * 2)
    assert worker.provider.rdp_ready(target, host_override="10.1.1.42")
    assert not worker.provider.rdp_ready(target, host_override="169.254.1.2")
    assert worker.calls == [("10.1.1.42", 3391)]


def test_new_warm_reservation_wins_during_shutdown_preflight(lab, monkeypatch):
    from app.workspaces.network_wait import reserve_network
    from app.workspaces.vm_power import release_wake

    db, ids, t, w, peer = lab
    idle(db, ids)
    key = uuid4()
    with db.begin() as s:
        s.get(WorkspaceInstance, ids.asset).registration_source_marker = str(uuid4())
        s.add(_network(t))
        due = s.get(VmPowerControl, ids.asset).idle_due_at

    def reserve_during_external_check(target, parked):
        with db.begin() as other:
            asset = other.get(WorkspaceInstance, ids.asset, with_for_update=True)
            reserve_network(other, asset, key, utcnow(), cold=False)

    prior = peer._call
    monkeypatch.setattr(peer, "_call", lambda target, path: (
        {"smbios1": "uuid=" + str(t.vm_uuid), "net0": "virtio=" + MAC}
        if path.endswith("config?current=1") else prior(target, path)
    ))
    monkeypatch.setattr(peer, "verify_task_history", reserve_during_external_check)
    w.tick(t)
    assert not peer.submissions
    with db.begin() as s:
        assert s.get(AssetNetwork, ids.asset).reservation == key
        control = s.get(VmPowerControl, ids.asset)
        assert (control.phase, control.idle_due_at) == ("IDLE", due)
        assert not control.last_error and not control.operation_id
        release_wake(s, ids.asset, key)
    with db() as s:
        control = s.get(VmPowerControl, ids.asset)
        assert (control.phase, control.idle_due_at) == ("IDLE", due)
    monkeypatch.setattr(peer, "verify_task_history", lambda *_: None)
    w.tick(t)
    assert peer.submissions == ["SHUTDOWN"]


def test_snapshot_check_uses_guest_address_or_keeps_recovery_pending(snapshot_lab, monkeypatch):
    t = snapshot_lab
    sid, _ = request(t)
    t.worker.tick(t.target)
    t.provider.task_result = "ok"

    def unresolved(*args):
        raise PowerError("POWER_DHCP_PENDING")

    monkeypatch.setattr("app.tasks.vm_snapshots.observe_power_address", unresolved)
    monkeypatch.setattr(t.power, "rdp_ready", lambda *_: pytest.fail("fallback"))
    t.worker.tick(t.target)
    assert state(t, sid)[0] == "VERIFYING"
    monkeypatch.setattr("app.tasks.vm_snapshots.observe_power_address", lambda *_: "10.1.1.9")
    monkeypatch.setattr(
        t.power, "rdp_ready", lambda _, *, host_override: host_override == "10.1.1.9"
    )
    t.worker.tick(t.target)
    assert state(t, sid)[0] == "SUCCEEDED"
