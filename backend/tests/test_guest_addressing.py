from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from test_workspace_leases import _client, _seed
from test_workspace_leases import workspace_db as workspace_db
from test_workspace_wake import request, seed_managed

from app.api.errors import AppError
from app.db.models import (
    AuditLog,
    ProxmoxStatus,
    User,
    UserStatus,
    WorkspaceInstance,
    WorkspaceLease,
    WorkspaceLeaseAcquisition,
    WorkspaceLeaseSlot,
    utcnow,
)
from app.proxmox.guest_network import AddressError, GuestAddress, observe, select_ipv4
from app.workspaces import network, network_wait
from app.workspaces.network import AssetNetwork, NetworkWait, Observation, resolve_for_open
from app.workspaces.resource_evaluator import evaluate_remote_environment
from app.workspaces.service import finalize_wake_acquisition
from app.workspaces.vm_power import VmPowerControl, VmPowerOperation

MAC = "02:00:00:00:00:11"
HOST = "192.168.233.24"
OTHER = "192.168.233.27"
VM = uuid4()


def nic(mac=MAC, *ips):
    return {
        "hardware-address": mac,
        "ip-addresses": [{"ip-address": ip, "prefix": 24, "ip-address-type": "ipv4"} for ip in ips],
    }


def test_nic_selection_handles_vpn_and_rejects_late_config_change():
    config = {"smbios1": f"uuid={VM}", "net0": f"virtio={MAC},bridge=fixture", "agent": "enabled=1"}
    fetch = {
        "config?current=1": config,
        "status/current": {"vmid": 980, "status": "running"},
        "agent/network-get-interfaces": {
            "result": [
                nic("02:00:00:00:01:11", OTHER),
                nic(MAC, "169.254.1.5", HOST),
            ]
        },
    }
    assert observe(fetch.__getitem__, 980, (VM, MAC)).ipv4 == HOST
    with pytest.raises(AddressError, match="IDENTITY_CHANGED"):
        observe(fetch.__getitem__, 980, (uuid4(), MAC))

    def drift(path):
        if path == "agent/network-get-interfaces":
            fetch["config?current=1"] = {**config, "smbios1": f"uuid={uuid4()}"}
        return fetch[path]

    with pytest.raises(AddressError, match="IDENTITY_CHANGED"):
        observe(drift, 980)


@pytest.mark.parametrize(
    ("entries", "reason"),
    [
        ([], "DHCP_PENDING"),
        ([nic(MAC, "169.254.2.3")], "DHCP_PENDING"),
        ([nic(MAC, HOST, OTHER)], "ADDRESS_CONFLICT"),
        ([nic(MAC, HOST), nic(MAC, HOST)], "ADDRESS_CONFLICT"),
        ([nic(MAC, "192.168.233.255")], "ADDRESS_INVALID"),
        ([nic(MAC, "203.0.113.1")], "ADDRESS_INVALID"),
    ],
)
def test_missing_or_conflicting_addresses_never_choose_first(entries, reason):
    with pytest.raises(AddressError, match=reason):
        select_ipv4(entries, MAC)


def auto(db, item, *, fails=0):
    db.add(
        AssetNetwork(
            instance_id=item.id,
            node=item.proxmox_node,
            vm_id=item.proxmox_vm_id,
            connection_id=item.guacamole_connection_id,
            mode="AUTO",
            revision=1,
            vm_uuid=VM,
            mac=MAC,
            subnet="192.168.233.0/24",
            ipv4=HOST,
            observed_at=utcnow(),
            agent_enabled=True,
            failures=fails,
        )
    )


def observation(reason=None):
    return Observation(utcnow(), None if reason else GuestAddress(VM, MAC, OTHER), reason)


def test_warm_reservation_restart_late_dhcp_and_one_lease(workspace_db, monkeypatch):
    user, _, env, item, _ = _seed(workspace_db)
    with workspace_db.begin() as db:
        auto(db, item)
    monkeypatch.setattr(network_wait, "inspect_address", lambda *_: observation("DHCP_PENDING"))
    with _client(workspace_db, user=user) as client:
        start = request(client, env, "first")
        assert start.status_code == 202
        key = UUID(start.json()["request_id"])
        assert request(client, env, "another").status_code == 409
        with workspace_db() as db:
            finalize_wake_acquisition(db, key)
            assert not db.scalar(select(WorkspaceLease))
            assert not db.scalar(select(WorkspaceLeaseSlot))
            assert db.get(AssetNetwork, item.id).reservation == key
            assert not evaluate_remote_environment(db, env.id).requestable
        page = client.get("/api/v1/leases/mine?scope=current")
        assert page.json()["wake_requests"][0]["stage"] == "WAIT_DHCP"
        assert HOST not in page.text and OTHER not in page.text
        with workspace_db.begin() as db:
            db.get(NetworkWait, key).due_at = utcnow()
        monkeypatch.setattr(network_wait, "inspect_address", lambda *_: observation())
        with workspace_db() as db:
            ready = utcnow()
            finalize_wake_acquisition(db, key)
            finalize_wake_acquisition(db, key)
            lease = db.scalars(select(WorkspaceLease)).one()
            assert (
                lease.started_at >= ready
                and lease.expected_end_at - lease.started_at == timedelta(hours=1)
            )
            assert db.get(AssetNetwork, item.id).ipv4 == OTHER
            assert not db.get(AssetNetwork, item.id).reservation
            assert db.scalar(
                select(AuditLog).where(AuditLog.action == "VM_NETWORK_ADDRESS_CHANGED")
            )
        assert request(client, env, "first").json()["id"] == str(lease.id)


def test_timeout_switches_once_to_eligible_peer_in_same_environment(workspace_db, monkeypatch):
    user, _, env, a, b = _seed(workspace_db, pooled=True)
    first, second = sorted([a, b], key=lambda x: x.id)
    with workspace_db.begin() as db:
        auto(db, first)
        auto(db, second)
    monkeypatch.setattr(network_wait, "inspect_address", lambda *_: observation("DHCP_PENDING"))
    with _client(workspace_db, user=user) as client:
        key = UUID(request(client, env, "pool").json()["request_id"])
        for item in (first, second):
            with workspace_db.begin() as db:
                wait = db.get(NetworkWait, key)
                assert wait.instance_id == item.id
                wait.started_at = utcnow() - timedelta(seconds=181)
            with workspace_db() as db:
                finalize_wake_acquisition(db, key)
                assert db.get(AssetNetwork, item.id).reservation is None
                assert db.get(AssetNetwork, item.id).failures == 1
                assert not db.scalar(select(WorkspaceLease))
        with workspace_db() as db:
            assert (
                db.get(WorkspaceLeaseAcquisition, key).result_error_code == "WORKSPACE_START_FAILED"
            )
            assert db.get(NetworkWait, key).finished
            assert (
                len(
                    db.scalars(
                        select(AuditLog).where(AuditLog.action == "VM_NETWORK_ALTERNATE_SELECTED")
                    ).all()
                )
                == 1
            )
        assert request(client, env, "pool").status_code == 409


@pytest.mark.parametrize("action", ["cancel", "disable"])
def test_cancel_or_authorization_loss_while_lookup_in_flight(workspace_db, monkeypatch, action):
    user, _, env, item, _ = _seed(workspace_db)
    with workspace_db.begin() as db:
        auto(db, item)
    with _client(workspace_db, user=user) as client:
        key = UUID(request(client, env, "cancel").json()["request_id"])

        def interrupt(*_):
            if action == "cancel":
                assert (
                    client.post(f"/api/v1/workspace-wake-requests/{key}/cancel").status_code == 200
                )
            else:
                with workspace_db.begin() as other:
                    other.get(User, user.id).status = UserStatus.DISABLED
            return observation()

        monkeypatch.setattr(network_wait, "inspect_address", interrupt)
        with workspace_db() as db:
            finalize_wake_acquisition(db, key)
            assert not db.get(AssetNetwork, item.id).reservation
            assert not db.scalar(select(WorkspaceLease))


def test_cold_timeout_only_schedules_reclaim_for_verified_platform_start(workspace_db, monkeypatch):
    user, _, env, item = seed_managed(workspace_db, "PARKED")
    with workspace_db.begin() as db:
        auto(db, item)
    with _client(workspace_db, user=user) as client:
        key = UUID(request(client, env, "cold").json()["request_id"])
    with workspace_db.begin() as db:
        ctl = db.get(VmPowerControl, item.id)
        ctl.phase, ctl.operation_id = "READY", uuid4()
        start = utcnow() - timedelta(seconds=181)
        db.get(WorkspaceLeaseAcquisition, key).created_at = start - timedelta(seconds=1)
        db.get(WorkspaceInstance, item.id).proxmox_status = ProxmoxStatus.RUNNING
        db.add(
            VmPowerOperation(
                id=ctl.operation_id,
                instance_id=item.id,
                node=ctl.node,
                vm_id=ctl.vm_id,
                target_digest=ctl.target_digest,
                action="START",
                state="SUCCEEDED",
                task_upid="test-upid",
                issued_at=start,
                completed_at=start + timedelta(seconds=1),
            )
        )
    monkeypatch.setattr(
        network_wait, "inspect_address", lambda *_: observation("AGENT_UNAVAILABLE")
    )
    with workspace_db() as db:
        finalize_wake_acquisition(db, key)
        policy = db.get(AssetNetwork, item.id)
        ctl = db.get(VmPowerControl, item.id)
        assert policy.reservation is None and ctl.wake_request_id is None
        assert policy.recovery_start == ctl.operation_id and ctl.phase == "IDLE"
        assert ctl.idle_due_at == policy.cooldown_until
        assert policy.retry_at < ctl.idle_due_at
        policy.retry_at = utcnow()
        db.commit()
        monkeypatch.setattr(network_wait, "inspect_address", lambda *_: observation())
        network_wait.recover_one(db)
        db.expire_all()
        policy = db.get(AssetNetwork, item.id)
        assert not policy.failures and not policy.retry_at and not policy.recovery_start
        assert evaluate_remote_environment(db, env.id).requestable


def test_address_failure_never_returns_historical_address_and_third_failure_pauses(
    workspace_db, monkeypatch
):
    user, _, env, item, _ = _seed(workspace_db)
    with workspace_db.begin() as db:
        auto(db, item, fails=2)
    monkeypatch.setattr(network, "inspect_address", lambda *_: observation("AGENT_UNAVAILABLE"))
    with workspace_db() as db, pytest.raises(AppError):
        resolve_for_open(db, item.id)
    with _client(workspace_db, user=user) as client:
        key = UUID(request(client, env, "last").json()["request_id"])
    with workspace_db.begin() as db:
        db.get(NetworkWait, key).started_at = utcnow() - timedelta(seconds=182)
    monkeypatch.setattr(network_wait, "inspect_address", lambda *_: observation("DHCP_PENDING"))
    with workspace_db() as db:
        finalize_wake_acquisition(db, key)
        state = db.get(AssetNetwork, item.id)
        assert state.failures == 3 and state.retry_at is None and not state.recovery_start
        assert not evaluate_remote_environment(db, env.id).requestable


def test_mode_admin_only_and_change_detected(workspace_db, monkeypatch):
    user, admin, _, item, _ = _seed(workspace_db)
    path = f"/api/v1/admin/workspace-instances/{item.id}/network"
    body = {"mode": "AUTO", "revision": 0}
    with _client(workspace_db, user=user) as client:
        assert client.put(path, json=body).status_code == 403
        assert client.post(path + "/check").status_code == 403
    monkeypatch.setattr("app.api.asset_network.inspect_address", lambda *_: observation())
    with _client(workspace_db, user=admin, admin=admin) as client:
        assert client.put(path, json={**body, "ipv4": HOST}).status_code == 422
        result = client.put(path, json=body)
        assert result.status_code == 200, result.text
        assert result.json()["ipv4"] == OTHER
        assert client.put(path, json=body).status_code == 409
        assert client.put(path, json={"mode": "MANUAL", "revision": 1}).json()["mode"] == "MANUAL"


def test_management_subnet_change_rejected_before_host_probe(monkeypatch):
    monkeypatch.setattr(
        network, "active_source", lambda *_: SimpleNamespace(permits=lambda *_: True)
    )
    monkeypatch.setattr(network, "lookup", lambda *_: GuestAddress(VM, MAC, OTHER))
    binding = network.Binding(uuid4(), "fixture", "fixture", 990)
    policy = AssetNetwork(
        instance_id=binding.instance_id,
        connection_id="fixture",
        node="fixture",
        vm_id=990,
        vm_uuid=VM,
        mac=MAC,
        subnet="192.168.234.0/24",
        mode="AUTO",
    )
    settings = SimpleNamespace(registration_source_json="fixture", registration_enabled=True)
    assert network.inspect_address(binding, policy, settings).reason == "ADDRESS_INVALID"
