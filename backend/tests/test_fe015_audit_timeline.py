from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

from sqlalchemy import delete, select
from test_p2_004_admin import (
    _client,
)
from test_p2_004_admin import (
    admin_context as admin_context,
)

from app.db.models import (
    AuditLog,
    FileTransferRecord,
    GuacamoleLaunchIntent,
    RemoteSession,
    TransferDirection,
    TransferStatus,
    User,
    UserRole,
    WorkspaceCollaboration,
    WorkspaceInstance,
    WorkspaceLease,
    WorkspaceLeaseRenewal,
    WorkspaceLeaseStatus,
)


def test_timeline_separates_two_leases_and_orders_sanitized_events(admin_context) -> None:
    factory, admin, operator = admin_context
    with factory() as session:
        lease = session.scalars(select(WorkspaceLease)).one()
        lease_id = lease.id
        now = lease.started_at + timedelta(minutes=10)
        lease.status = WorkspaceLeaseStatus.FORCE_RELEASED
        lease.released_at = now + timedelta(minutes=5)
        lease.release_reason = "INTERNAL_RELEASE_TEXT"
        lease.ticket_no = "INTERNAL_TICKET_TEXT"
        earlier = WorkspaceLease(
            id=uuid4(),
            workspace_instance_id=lease.workspace_instance_id,
            remote_environment_id=lease.remote_environment_id,
            user_id=lease.user_id,
            started_at=lease.started_at - timedelta(hours=3),
            expected_end_at=lease.started_at - timedelta(hours=2),
            released_at=lease.started_at - timedelta(hours=2),
            status=WorkspaceLeaseStatus.RELEASED,
        )
        session.add(earlier)
        guest = User(name="受邀运维", role=UserRole.OPERATOR)
        session.add(guest)
        session.flush()
        other_rdp = RemoteSession(
            lease_id=earlier.id,
            guacamole_session_id="PRIVATE_OTHER_TUNNEL",
            connected_at=earlier.started_at,
            disconnected_at=earlier.released_at,
        )
        first_rdp = RemoteSession(
            lease_id=lease.id,
            guacamole_session_id="PRIVATE_FIRST_TUNNEL",
            connected_at=now - timedelta(minutes=4),
            disconnected_at=now - timedelta(minutes=1),
            disconnect_reason="USER_DISCONNECT",
        )
        second_rdp = RemoteSession(
            lease_id=lease.id,
            guacamole_session_id="PRIVATE_SECOND_TUNNEL",
            ticket_digest="8" * 64,
            connected_at=now,
            disconnected_at=now + timedelta(minutes=4),
            disconnect_reason="PRIVATE_RAW_REASON",
        )
        session.add_all((other_rdp, first_rdp, second_rdp))
        session.flush()
        collaboration = WorkspaceCollaboration(
            lease_id=lease.id,
            instance_id=lease.workspace_instance_id,
            remote_session_id=second_rdp.id,
            launch_reference="PRIVATE_COLLAB_LAUNCH",
            original_tunnel_id="PRIVATE_COLLAB_TUNNEL",
            owner_user_id=operator.id,
            owner_auth_session_id=uuid4(),
            guest_user_id=guest.id,
            state="closed",
            invitation_expires_at=now + timedelta(minutes=3),
            created_at=now + timedelta(minutes=1),
            activated_at=now + timedelta(minutes=2),
            guest_left_at=now + timedelta(minutes=3),
        )
        unrelated_collaboration = WorkspaceCollaboration(
            lease_id=lease.id,
            instance_id=lease.workspace_instance_id,
            remote_session_id=other_rdp.id,
            launch_reference="PRIVATE_OTHER_LAUNCH",
            original_tunnel_id="PRIVATE_OTHER_TUNNEL",
            owner_user_id=operator.id,
            owner_auth_session_id=uuid4(),
            guest_user_id=guest.id,
            state="closed",
            invitation_expires_at=now + timedelta(minutes=3),
            created_at=now,
        )
        intent = GuacamoleLaunchIntent(
            lease_id=lease.id,
            idempotency_key_hash="4" * 64,
            request_fingerprint="5" * 64,
            connection_id="PRIVATE_CONNECTION",
            launch_reference="PRIVATE_WITNESS",
            expires_at=now + timedelta(minutes=1),
        )
        session.add_all((collaboration, unrelated_collaboration, intent))
        session.flush()
        session.add_all(
            (
                WorkspaceLeaseRenewal(
                    lease_id=lease.id,
                    idempotency_key_hash="6" * 64,
                    result_expected_end_at=lease.expected_end_at,
                    result_version=2,
                    created_at=now,
                ),
                FileTransferRecord(
                    lease_id=lease.id,
                    transfer_id="PRIVATE_COMPLETED_TRANSFER",
                    operator_id=guest.id,
                    direction=TransferDirection.UPLOAD,
                    status=TransferStatus.COMPLETED,
                    extension="txt",
                    file_name_digest="7" * 64,
                    byte_count=1024,
                    reason_code="TRANSFER_COMPLETED",
                    started_at=now,
                    finished_at=now + timedelta(minutes=1),
                ),
                FileTransferRecord(
                    lease_id=lease.id,
                    transfer_id="PRIVATE_CANCELLED_TRANSFER",
                    operator_id=operator.id,
                    direction=TransferDirection.DOWNLOAD,
                    status=TransferStatus.CANCELLED,
                    extension="txt",
                    file_name_digest="9" * 64,
                    byte_count=128,
                    reason_code="TRANSFER_FORCE_CANCELLED",
                    started_at=now,
                    finished_at=now + timedelta(minutes=2),
                ),
                FileTransferRecord(
                    lease_id=earlier.id,
                    transfer_id="PRIVATE_OTHER_TRANSFER",
                    operator_id=operator.id,
                    direction=TransferDirection.DOWNLOAD,
                    status=TransferStatus.COMPLETED,
                    extension="txt",
                    file_name_digest="a" * 64,
                    byte_count=1999,
                    reason_code="TRANSFER_COMPLETED",
                    started_at=earlier.started_at,
                    finished_at=earlier.released_at,
                ),
                AuditLog(
                    object_type="WORKSPACE_LEASE",
                    object_id=lease.id,
                    action="LEASE_RENEWED",
                    result="SUCCESS",
                    change_summary={"idempotency_key_hash": "6" * 64},
                    occurred_at=now + timedelta(seconds=1),
                ),
                AuditLog(
                    actor_user_id=admin.id,
                    object_type="WORKSPACE_LEASE",
                    object_id=lease.id,
                    action="LEASE_FORCE_RELEASE_REQUESTED",
                    result="SUCCESS",
                    source_ip="192.0.2.5",
                    change_summary={"error_code": "PRIVATE_AUDIT_TEXT"},
                    occurred_at=now + timedelta(minutes=4),
                ),
                AuditLog(
                    actor_user_id=admin.id,
                    object_type="WORKSPACE_LEASE",
                    object_id=lease.id,
                    action="LEASE_FORCE_RELEASED",
                    result="SUCCESS",
                    occurred_at=lease.released_at,
                ),
                AuditLog(
                    object_type="WORKSPACE_COLLABORATION",
                    object_id=collaboration.id,
                    action="COLLABORATION_PREPARE_REJECTED",
                    result="SUCCESS",
                    occurred_at=now + timedelta(minutes=1),
                ),
                AuditLog(
                    object_type="GUACAMOLE_LAUNCH_INTENT",
                    object_id=intent.id,
                    action="GUACAMOLE_LAUNCH_CREATED",
                    result="SUCCESS",
                    occurred_at=now - timedelta(seconds=1),
                ),
            )
        )
        session.commit()

    path = f"/api/v1/admin/workspace-leases/{lease_id}/audit-timeline"
    with _client(factory, admin=admin) as client:
        response = client.get(path)
        assert response.status_code == 200, response.text
        assert response.headers["Cache-Control"] == "no-store"
        body = response.json()
        items = body["items"]
        assert body["total"] == len(items) == 17
        assert body["lease"]["vm_name"] is None
        assert body["lease"]["binding_history_state"] == "UNKNOWN"
        assert body["lease"]["current_business_name"] == "脱敏工作空间"
        assert [item["occurred_at"] for item in items] == sorted(
            (item["occurred_at"] for item in items), reverse=True
        )
        assert all(item["occurred_at"].endswith("Z") for item in items)
        events_by_action = {item["action"]: item for item in items}
        assert [item["action"] for item in items].count("LEASE_ACQUIRED") == 1
        assert [item["action"] for item in items].count("LEASE_RENEWED") == 1
        assert [item["action"] for item in items].count("GUACAMOLE_SESSION_CONNECTED") == 2
        assert [item["action"] for item in items].count("COLLABORATION_INVITED") == 1
        assert events_by_action["COLLABORATION_ACTIVATED"]["subject_name"] == "受邀运维"
        assert events_by_action["COLLABORATION_PREPARE_REJECTED"]["outcome"] == "DENIED"
        assert events_by_action["GUACAMOLE_LAUNCH_CREATED"]["outcome"] == "PENDING"
        assert events_by_action["LEASE_FORCE_RELEASE_REQUESTED"]["outcome"] == "PENDING"
        assert events_by_action["LEASE_FORCE_RELEASED"]["actor_name"] == admin.name
        assert events_by_action["FILE_TRANSFER_START"]["outcome"] == "RECORDED"
        assert events_by_action["FILE_TRANSFER_COMPLETED"]["byte_count"] == 1024
        assert events_by_action["FILE_TRANSFER_COMPLETED"]["actor_name"] == "受邀运维"
        assert events_by_action["FILE_TRANSFER_CANCELLED"]["outcome"] == "CANCELLED"
        assert events_by_action["FILE_TRANSFER_CANCELLED"]["direction"] == "DOWNLOAD"
        assert "PRIVATE_" not in response.text
        assert "INTERNAL_" not in response.text
        assert "192.0.2." not in response.text
        for field in (
            "file_name_digest",
            "guacamole_session_id",
            "connection_id",
            "change_summary",
        ):
            assert field not in response.text
        assert "8" * 64 not in response.text
        first_page = client.get(path, params={"limit": 8}).json()
        second_page = client.get(path, params={"limit": 9, "offset": 8}).json()
        assert first_page["items"] + second_page["items"] == items
        assert len({item["key"] for item in items}) == len(items)

        with factory() as session:
            session.execute(delete(AuditLog))
            session.commit()
        after_cleanup = client.get(path).json()["items"]
        assert {item["action"] for item in after_cleanup} == {
            "LEASE_ACQUIRED",
            "LEASE_RENEWED",
            "LEASE_FORCE_RELEASED",
            "GUACAMOLE_SESSION_CONNECTED",
            "GUACAMOLE_SESSION_DISCONNECTED",
            "COLLABORATION_INVITED",
            "COLLABORATION_ACTIVATED",
            "COLLABORATION_LEAVE",
            "FILE_TRANSFER_START",
            "FILE_TRANSFER_COMPLETED",
            "FILE_TRANSFER_CANCELLED",
        }


def test_timeline_redacts_historical_snapshot(admin_context, monkeypatch) -> None:
    factory, admin, _operator = admin_context
    with factory() as session:
        lease = session.scalars(select(WorkspaceLease)).one()
        lease.status = WorkspaceLeaseStatus.RELEASED
        lease.released_at = lease.started_at + timedelta(minutes=1)
        lease_id = lease.id
        session.commit()
    monkeypatch.setattr(
        "app.api.audit_timeline.lease_binding_snapshots",
        lambda _session, leases: {
            leases[0].id: {
                "proxmox_node": "private-original-node",
                "proxmox_vm_id": 111,
                "guacamole_connection_id": "private-original-connection",
            }
        },
    )
    with _client(factory, admin=admin) as client:
        response = client.get(f"/api/v1/admin/workspace-leases/{lease_id}/audit-timeline")
        assert response.status_code == 200, response.text
        lease = response.json()["lease"]
        assert lease["vm_name"] == "VM 111"
        assert lease["historical_binding"] == {"proxmox_vm_id": 111}
        assert lease["allocated_asset"] is None
        assert "private-original" not in response.text


def test_audit_uses_saved_allocation_after_current_asset_changes(admin_context) -> None:
    factory, admin, _operator = admin_context
    with factory() as session:
        lease = session.scalars(select(WorkspaceLease)).one()
        lease.status = WorkspaceLeaseStatus.RELEASED
        lease.released_at = lease.started_at + timedelta(minutes=1)
        lease.allocated_proxmox_vm_id = 111
        lease.allocated_vm_name = "asset at allocation"
        instance = session.get(WorkspaceInstance, lease.workspace_instance_id)
        instance.proxmox_vm_id = 112
        instance.vm_name = "current asset name"
        lease_id = lease.id
        session.commit()
    with _client(factory, admin=admin) as client:
        listing = client.get("/api/v1/admin/workspace-leases?scope=history")
        detail = client.get(f"/api/v1/admin/workspace-leases/{lease_id}/audit-timeline")
        assert listing.status_code == 200, listing.text
        assert detail.status_code == 200, detail.text
        expected = {"proxmox_vm_id": 111, "vm_name": "asset at allocation"}
        assert listing.json()["items"][0]["allocated_asset"] == expected
        assert detail.json()["lease"]["allocated_asset"] == expected


def test_timeline_does_not_report_a_closure_witness_as_a_connection(admin_context) -> None:
    factory, admin, _operator = admin_context
    with factory() as session:
        lease = session.scalars(select(WorkspaceLease)).one()
        lease_id = lease.id
        at = lease.started_at + timedelta(seconds=10)
        session.add_all(
            (
                RemoteSession(
                    lease_id=lease.id,
                    guacamole_session_id="closure-witness",
                    connected_at=at,
                    disconnected_at=at,
                    disconnect_event_id=uuid4(),
                ),
                RemoteSession(
                    lease_id=lease.id,
                    guacamole_session_id="receipt-with-equal-times",
                    connected_at=at,
                    disconnected_at=at,
                    connect_event_id=uuid4(),
                    disconnect_event_id=uuid4(),
                ),
            )
        )
        session.commit()
    with _client(factory, admin=admin) as client:
        response = client.get(f"/api/v1/admin/workspace-leases/{lease_id}/audit-timeline")
        assert response.status_code == 200, response.text
        actions = [item["action"] for item in response.json()["items"]]
        assert actions.count("GUACAMOLE_SESSION_CONNECTED") == 1
        assert actions.count("GUACAMOLE_SESSION_DISCONNECTED") == 2


def test_timeline_enforces_access_not_found_and_page_bounds(admin_context) -> None:
    factory, admin, operator = admin_context
    with factory() as session:
        lease_id = session.scalars(select(WorkspaceLease.id)).one()
    path = f"/api/v1/admin/workspace-leases/{lease_id}/audit-timeline"
    with _client(factory, admin=None) as anonymous:
        assert anonymous.get(path).status_code == 401
    with _client(factory, admin=None, operator=operator) as regular:
        assert regular.get(path).status_code == 403
    with _client(factory, admin=admin) as manager:
        response = manager.get(f"/api/v1/admin/workspace-leases/{uuid4()}/audit-timeline")
        assert response.status_code == 404
        assert response.headers["Cache-Control"] == "no-store"
        assert manager.get(path, params={"limit": 101}).status_code == 422
        assert manager.get(path, params={"offset": -1}).status_code == 422
