"""Network policy writes must reauthorize after I/O and reject atomically."""

from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from test_workspace_leases import _client, _seed
from test_workspace_leases import workspace_db as workspace_db
from test_workspace_wake import seed_managed

from app.api import asset_network
from app.db.models import (
    AuditLog,
    ProxmoxStatus,
    User,
    UserRole,
    UserStatus,
    WorkspaceInstance,
    utcnow,
)
from app.proxmox.guest_network import GuestAddress
from app.workspaces.network import AssetNetwork, Observation
from app.workspaces.vm_power import VmPowerControl

GUEST = GuestAddress(uuid4(), "02:00:00:00:00:03", "192.168.233.21")


def policy(item):
    return AssetNetwork(
        instance_id=item.id,
        mode="AUTO",
        revision=1,
        node=item.proxmox_node,
        vm_id=item.proxmox_vm_id,
        connection_id=item.guacamole_connection_id,
        vm_uuid=GUEST.uuid,
        mac=GUEST.mac,
        ipv4=GUEST.ipv4,
        subnet="192.168.233.0/24",
        observed_at=utcnow(),
    )


@pytest.mark.parametrize("post", [False, True], ids=["change-mode", "check"])
@pytest.mark.parametrize("disable", [False, True], ids=["revoke-role", "disable-user"])
def test_rechecks_admin_after_guest_lookup(workspace_db, monkeypatch, post, disable):
    _, admin, _, asset, _ = _seed(workspace_db)
    path = f"/api/v1/admin/workspace-instances/{asset.id}/network"

    def inspect(_binding, _policy, _settings, db):
        assert not db.in_transaction()
        with workspace_db.begin() as other:
            actor = other.get(User, admin.id)
            if disable:
                actor.status = UserStatus.DISABLED
            else:
                actor.role = UserRole.OPERATOR
        return Observation(utcnow(), GUEST, None)

    monkeypatch.setattr(asset_network, "inspect_address", inspect)
    with _client(workspace_db, user=admin, admin=admin) as client:
        result = (
            client.post(path + "/check")
            if post
            else client.put(path, json={"mode": "AUTO", "revision": 0})
        )
        assert result.status_code == 403
        assert GUEST.ipv4 not in result.text
    with workspace_db() as db:
        assert db.get(AssetNetwork, asset.id) is None
        assert not db.scalar(select(AuditLog).where(AuditLog.action.like("VM_NETWORK_%")))


@pytest.mark.parametrize("reason", ["AGENT_UNAVAILABLE", "ADDRESS_CONFLICT", "IDENTITY_CHANGED"])
def test_mode_rejection_has_only_one_failure_and_no_partial_changes(
    workspace_db, monkeypatch, reason
):
    _, admin, _, asset, other = _seed(workspace_db, pooled=True)
    observation = Observation(utcnow(), GUEST, None)
    if reason == "ADDRESS_CONFLICT":
        with workspace_db.begin() as db:
            existing = policy(other)
            # Different UUID and MAC, but another live asset already claims this address.
            existing.vm_uuid, existing.mac = uuid4(), "02:00:00:00:00:0b"
            db.add(existing)
    elif reason == "IDENTITY_CHANGED":
        with workspace_db.begin() as db:
            existing = policy(asset)
            existing.mode, existing.revision = "MANUAL", 0
            existing.observed_at = observation.at + timedelta(seconds=1)
            db.add(existing)
    else:
        observation = Observation(utcnow(), None, reason)
    monkeypatch.setattr(asset_network, "inspect_address", lambda *_: observation)
    with _client(workspace_db, user=admin, admin=admin) as client:
        response = client.put(
            f"/api/v1/admin/workspace-instances/{asset.id}/network",
            json={"mode": "AUTO", "revision": 0},
        )
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "VM_NETWORK_" + reason
    with workspace_db() as db:
        current = db.get(AssetNetwork, asset.id)
        if reason == "IDENTITY_CHANGED":
            assert current.mode == "MANUAL" and current.revision == 0
        else:
            assert current is None
        event = db.scalars(select(AuditLog).where(AuditLog.action.like("VM_NETWORK_%"))).one()
        assert event.action == "VM_NETWORK_MODE_CHANGED" and event.result == "FAILURE"
        assert event.actor_user_id == admin.id and event.object_id == asset.id
        assert event.change_summary == {"mode": "AUTO", "revision": 0, "reason": reason}


@pytest.mark.parametrize("mode", ["MANUAL", "CHECK"])
def test_manual_or_successful_recheck_clears_recovery_timer(workspace_db, monkeypatch, mode):
    _, admin, _, asset = seed_managed(workspace_db, "IDLE")
    with workspace_db.begin() as db:
        db.get(WorkspaceInstance, asset.id).proxmox_status = ProxmoxStatus.RUNNING
        ctl = db.get(VmPowerControl, asset.id)
        ctl.operation_id = uuid4()
        ctl.idle_due_at = utcnow() + timedelta(seconds=15)
        existing = policy(asset)
        existing.reason = "DHCP_PENDING"
        existing.failures = 2
        existing.cooldown_until = ctl.idle_due_at
        existing.recovery_start = ctl.operation_id
        db.add(existing)
    monkeypatch.setattr(
        asset_network, "inspect_address", lambda *_: Observation(utcnow(), GUEST, None)
    )
    with _client(workspace_db, user=admin, admin=admin) as client:
        path = f"/api/v1/admin/workspace-instances/{asset.id}/network"
        response = (
            client.post(path + "/check")
            if mode == "CHECK"
            else client.put(path, json={"mode": "MANUAL", "revision": 1})
        )
        assert response.status_code == 200
    with workspace_db() as db:
        row = db.get(AssetNetwork, asset.id)
        ctl = db.get(VmPowerControl, asset.id)
        assert row.recovery_start is None and row.failures == 0 and row.cooldown_until is None
        assert ctl.idle_due_at is None or ctl.idle_due_at > utcnow() + timedelta(minutes=20)
