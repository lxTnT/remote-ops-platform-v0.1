from datetime import timedelta
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import select
from test_fe013_c3_bindings import add_old_lease, command
from test_fe013_c3_bindings import c3 as c3
from test_p2_004_admin import _client
from test_p2_004_admin import admin_context as admin_context
from test_workspace_leases import _client as workspace_client
from test_workspace_leases import workspace_db as workspace_db

from app.core.config import get_settings
from app.db.models import (
    AuditLog,
    RemoteSession,
    User,
    WorkspaceCollaboration,
    WorkspaceInstance,
    WorkspaceLease,
    WorkspaceLeaseStatus,
    utcnow,
)

PATH = "/api/v1/admin/collaboration-audit"


@pytest.fixture
def records(admin_context):
    factory, admin, owner = admin_context
    with factory() as session:
        lease = session.scalars(select(WorkspaceLease)).one()
        lease.allocated_proxmox_vm_id = 1234
        lease.allocated_vm_name = "Initial-Asset"
        session.get(WorkspaceInstance, lease.workspace_instance_id).vm_name = "Latest-Asset"
        guest = User(name="开发甲")
        parent = RemoteSession(
            lease_id=lease.id,
            guacamole_session_id="PRIVATE_SESSION",
            launch_reference="PRIVATE_LAUNCH",
        )
        session.add_all([guest, parent])
        session.flush()
        invited = utcnow() - timedelta(minutes=10)

        def record(state, at):
            return WorkspaceCollaboration(
                lease_id=lease.id,
                owner_user_id=owner.id,
                guest_user_id=guest.id,
                original_tunnel_id=parent.guacamole_session_id,
                launch_reference=parent.launch_reference,
                instance_id=lease.workspace_instance_id,
                remote_session_id=parent.id,
                owner_auth_session_id=uuid4(),
                state=state,
                created_at=at,
                invitation_expires_at=at + timedelta(minutes=3),
            )

        first = record("closed", invited)
        first.activated_at = invited + timedelta(seconds=5)
        missing = record("closed", invited + timedelta(minutes=1))
        missing.activated_at = invited + timedelta(minutes=2)
        pending = record("invited", utcnow())
        expired = record("invited", invited + timedelta(minutes=4))
        declined = record("closed", invited + timedelta(minutes=5))
        invalid = record("closed", utcnow())
        invalid.remote_session_id = uuid4()
        session.add_all([first, missing, pending, expired, declined, invalid])
        session.flush()

        def audit(target, action, delay):
            session.add(AuditLog(
                object_id=target.id,
                object_type="WORKSPACE_COLLABORATION",
                action=f"COLLABORATION_{action}",
                occurred_at=target.created_at + timedelta(seconds=delay),
                result="SUCCESS",
                change_summary={"reason": "PRIVATE_REASON"},
            ))

        audit(first, "ACCEPT", 3)
        audit(first, "GUEST_JOINED", 6)
        audit(first, "GUEST_JOINED", 9)
        audit(first, "OWNER_ABSENT", 25)
        audit(first, "CLOSED", 30)
        audit(missing, "GRANT", 10)
        audit(declined, "DECLINED", 12)
        session.commit()
    return factory, admin, owner, lease, invited


def test_collaboration_audit_permissions_literal_filters_and_timing(records):
    factory, admin, owner, lease, invited = records
    with _client(factory, admin=None) as client:
        assert client.get(PATH).status_code == 401
    with _client(factory, admin=None, operator=owner) as client:
        assert client.get(PATH).status_code == 403
    query = {
        "owner": "operator",
        "guest": "开发",
        "hospital_name": "脱敏",
        "environment_name": "生产",
        "asset": "VM 1234",
        "status": "closed",
        "invited_from": invited.isoformat() + "Z",
        "invited_to": (invited + timedelta(minutes=1)).isoformat() + "Z",
    }
    with _client(factory, admin=admin) as client:
        response = client.get(PATH, params=query)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        assert "PRIVATE_" not in response.text and "Latest-Asset" not in response.text
        assert response.json()["total"] == 1
        item = response.json()["items"][0]
        assert item["lease_id"] == str(lease.id)
        assert item["vm_id"] == 1234 and item["vm_name"] == "Initial-Asset"
        assert item["reason"] == "owner_absent"
        assert item["accepted_at"] == (invited + timedelta(seconds=3)).isoformat() + "Z"
        assert item["joined_at"] == (invited + timedelta(seconds=6)).isoformat() + "Z"
        assert item["ended_at"] == (invited + timedelta(seconds=30)).isoformat() + "Z"
        for field, text in (
            ("guest", "operator"), ("owner", "开发"), ("hospital_name", "%"),
            ("environment_name", "_"), ("asset", "Latest-Asset"), ("asset", "VM100"),
        ):
            assert client.get(PATH, params={field: text}).json()["total"] == 0
        assert client.get(PATH, params={"status": "invalid"}).status_code == 422
        query["invited_from"] = query["invited_to"]
        assert client.get(PATH, params=query).status_code == 422


def test_collaboration_audit_missing_history_and_stable_pages(records):
    factory, admin, _, lease, _ = records
    with factory() as session:
        current = session.get(WorkspaceLease, lease.id)
        current.allocated_proxmox_vm_id = current.allocated_vm_name = None
        current.status = WorkspaceLeaseStatus.RELEASED
        current.released_at = utcnow()
        session.commit()
    with _client(factory, admin=admin) as client:
        all_records = client.get(PATH).json()
        assert all_records["total"] == 5
        first = client.get(PATH, params={"limit": 2}).json()
        rest = client.get(PATH, params={"offset": 2}).json()
        assert first["items"] + rest["items"] == all_records["items"]
        for status in ("declined", "expired", "invited"):
            filtered = client.get(PATH, params={"status": status}).json()
            assert filtered["total"] == 1
            assert filtered["items"][0]["status"] == status
        missing = client.get(PATH, params={"status": "closed"}).json()["items"][0]
        assert missing["vm_id"] is missing["vm_name"] is None
        assert missing["activated_at"] is not None
        assert missing["joined_at"] is missing["ended_at"] is missing["reason"] is None
        assert client.get(PATH, params={"asset": "VM 100"}).json()["total"] == 0


def test_join_observation_requires_control_and_is_idempotent(records, monkeypatch):
    factory, admin, _, lease, _ = records
    monkeypatch.setattr(get_settings(), "guacamole_control_key", SecretStr("synthetic-control"))
    endpoint = "/api/v1/guacamole/collaboration/guest-joined"
    with factory() as session:
        record = session.scalars(
            select(WorkspaceCollaboration).where(WorkspaceCollaboration.state == "invited")
        ).first()
        record.active_parent_id = record.remote_session_id
        record.state = "active"
        record.epoch = 1
        record.original_tunnel_id = str(uuid4())
        session.get(RemoteSession, record.remote_session_id).guacamole_session_id = (
            record.original_tunnel_id
        )
        record.guest_auth_session_id = uuid4()
        session.commit()
    payload = {
        "collaboration_id": str(record.id),
        "lease_id": str(lease.id),
        "launch_reference": record.launch_reference,
        "original_tunnel_id": record.original_tunnel_id,
        "epoch": 1,
    }
    with _client(factory, admin=admin) as client:
        assert client.post(endpoint, json=payload).status_code == 401
        headers = {"X-Guacamole-Control-Key": "synthetic-control"}
        for key in payload:
            wrong = payload | {key: 2 if key == "epoch" else str(uuid4())}
            assert client.post(endpoint, json=wrong, headers=headers).status_code == 409
        for _ in range(2):
            response = client.post(endpoint, json=payload, headers=headers)
            assert response.json() == {"acknowledged": True}
        listing = client.get(PATH, params={"status": "active"}).json()
        assert listing["items"][0]["joined_at"] is not None
        with factory() as session:
            joined = session.scalars(select(AuditLog).where(
                AuditLog.action == "COLLABORATION_GUEST_JOINED",
                AuditLog.object_id == record.id,
            )).one()
            assert joined.actor_user_id == record.guest_user_id
            session.get(WorkspaceCollaboration, record.id).guest_left_at = utcnow()
            session.commit()
        assert client.post(endpoint, json=payload, headers=headers).status_code == 409


def test_legacy_collaboration_search_uses_verified_rebind_and_never_current_vm(c3):
    lease = add_old_lease(c3)
    with c3.factory() as session:
        parent = RemoteSession(
            lease_id=lease.id,
            guacamole_session_id="synthetic-desktop",
            connected_at=lease.started_at,
            disconnected_at=lease.released_at,
        )
        session.add(parent)
        session.flush()
        session.add(WorkspaceCollaboration(
            lease_id=lease.id,
            remote_session_id=parent.id,
            instance_id=lease.workspace_instance_id,
            original_tunnel_id=parent.guacamole_session_id,
            launch_reference="synthetic-reference",
            owner_user_id=lease.user_id,
            guest_user_id=uuid4(),
            owner_auth_session_id=uuid4(),
            state="closed",
            created_at=lease.started_at,
            invitation_expires_at=lease.started_at + timedelta(minutes=3),
        ))
        session.commit()
    with workspace_client(
        c3.factory, user=c3.user, admin=c3.admin, proxmox_provider=c3.provider
    ) as client:
        assert client.get(PATH).json()["items"][0]["vm_id"] is None
        assert client.post(c3.path + "/rebindings", json=command(c3)).status_code == 200
        page = client.get(PATH, params={"asset": str(c3.instance.proxmox_vm_id)}).json()
        assert page["total"] == 1
        assert page["items"][0]["vm_id"] == c3.instance.proxmox_vm_id
        assert page["items"][0]["vm_name"] is None
        assert client.get(PATH, params={"asset": str(c3.target.vm_id)}).json()["total"] == 0
