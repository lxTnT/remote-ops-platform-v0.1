from datetime import timedelta
from uuid import UUID

import pytest
from sqlalchemy import func, select
from test_workspace_leases import _client, _seed
from test_workspace_leases import workspace_db as workspace_db

from app.api.errors import AppError
from app.db.models import (
    ProxmoxStatus,
    User,
    UserStatus,
    WorkspaceInstance,
    WorkspaceLease,
    WorkspaceLeaseAcquisition,
    WorkspaceLeaseSlot,
    utcnow,
)
from app.workspaces.resource_evaluator import evaluate_remote_environment
from app.workspaces.service import finalize_wake_acquisition
from app.workspaces.vm_power import VmPowerControl
from app.workspaces.wake_request import FAILED, WorkspaceWakeRequest, assert_power_edit_allowed


def seed_managed(factory, phase):
    user, admin, env, instance, _ = _seed(factory)
    with factory.begin() as db:
        asset = db.get(WorkspaceInstance, instance.id)
        asset.proxmox_status = ProxmoxStatus.STOPPED
        db.add(
            VmPowerControl(
                instance_id=asset.id,
                enabled=True,
                phase=phase,
                capability_observed_at=utcnow(),
                node=asset.proxmox_node,
                vm_id=asset.proxmox_vm_id,
                connection_id=asset.guacamole_connection_id,
                target_digest="0" * 64,
                scope_environment_id=env.id,
            )
        )
    return user, admin, env, instance


def request(client, env, key):
    return client.post(
        f"/api/v1/remote-environments/{env.id}/leases",
        json={
            "duration_minutes": 60,
            "reason": "wake QA",
            "idempotency_key": key,
        },
    )


@pytest.mark.parametrize("phase", ["PARKED", "STOPPING"])
def test_single_wake_and_readiness_after_shutdown_or_already_parked(workspace_db, phase):
    user, admin, env, instance = seed_managed(workspace_db, phase)
    with workspace_db() as db:
        evaluation = evaluate_remote_environment(db, env.id)
        assert evaluation.requestable
        assert evaluation.safe_instance_ids == ()
        assert evaluation.availability_summary.capacity_wakeable == 1
        assert evaluation.availability_summary.capacity_confirmed_available == 0
    with _client(workspace_db, user=user) as client:
        first = request(client, env, "wake-same")
        assert first.status_code == 202, first.text
        request_id = UUID(first.json()["request_id"])
        assert request(client, env, "wake-same").json() == first.json()
        competitor = request(client, env, "wake-competitor")
        assert competitor.status_code == 409
        assert competitor.json()["error"]["code"] == "WORKSPACE_BUSY"
        page = client.get("/api/v1/leases/mine?scope=current").json()
        assert page["total"] == 0
        assert page["wake_requests"][0]["request_id"] == str(request_id)
        with _client(workspace_db, user=admin) as other:
            assert other.get("/api/v1/leases/mine?scope=current").json()["wake_requests"] == []
        with workspace_db.begin() as db:
            assert db.scalar(select(func.count()).select_from(WorkspaceLeaseSlot)) == 0
            assert not evaluate_remote_environment(db, env.id).requestable
            with pytest.raises(AppError, match="Managed power"):
                assert_power_edit_allowed(db, instance.id)
            # Only the power worker sets READY, after PVE and RDP return positive observations.
            control = db.get(VmPowerControl, instance.id)
            control.phase = "READY"
            control.capability_observed_at = utcnow()
            asset = db.get(WorkspaceInstance, instance.id)
            asset.proxmox_status = ProxmoxStatus.RUNNING
            asset.proxmox_last_synced_at = utcnow()
        with workspace_db() as db:
            assert not evaluate_remote_environment(db, env.id).requestable
            ready_at = utcnow()
            finalize_wake_acquisition(db, request_id)
            finalize_wake_acquisition(db, request_id)
            lease = db.scalars(select(WorkspaceLease)).one()
            assert lease.started_at >= ready_at
            assert lease.expected_end_at - lease.started_at == timedelta(hours=1)
            assert lease.allocated_proxmox_vm_id == instance.proxmox_vm_id
            assert lease.allocated_vm_name == instance.vm_name
            assert db.scalar(select(func.count()).select_from(WorkspaceLeaseSlot)) == 1
        replay = request(client, env, "wake-same")
        assert replay.status_code == 201, replay.text
        assert replay.json()["id"] == str(lease.id)
        assert client.get("/api/v1/leases/mine?scope=current").json()["wake_requests"] == []


def test_no_wake_for_manual_stop_or_revoked_pending_owner(workspace_db):
    user, _, env, instance = seed_managed(workspace_db, "ONLINE")
    with _client(workspace_db, user=user) as client:
        assert request(client, env, "manual").status_code == 409
        with workspace_db.begin() as db:
            db.get(VmPowerControl, instance.id).phase = "PARKED"
            asset = db.get(WorkspaceInstance, instance.id)
            asset.proxmox_status = ProxmoxStatus.STOPPED
            asset.proxmox_last_synced_at = utcnow()
            asset.proxmox_last_error_at = None
            asset.proxmox_status_reason = None
        response = request(client, env, "pending")
        assert response.status_code == 202, response.text
        request_id = UUID(response.json()["request_id"])
        with workspace_db.begin() as db:
            db.get(User, user.id).status = UserStatus.DISABLED
            db.get(VmPowerControl, instance.id).phase = "READY"
        with workspace_db() as db:
            finalize_wake_acquisition(db, request_id)
            assert db.get(WorkspaceWakeRequest, request_id)
            assert db.get(WorkspaceLeaseAcquisition, request_id).result_error_code == FAILED
            assert db.get(VmPowerControl, instance.id).wake_request_id is None
            assert db.scalar(select(func.count()).select_from(WorkspaceLease)) == 0


def test_successful_release_starts_grace_and_reacquiring_cancels_it(workspace_db):
    user, _, env, instance = seed_managed(workspace_db, "ONLINE")
    with workspace_db.begin() as db:
        asset = db.get(WorkspaceInstance, instance.id)
        asset.proxmox_status = ProxmoxStatus.RUNNING
        asset.proxmox_last_synced_at = utcnow()
    with _client(workspace_db, user=user) as client:
        acquired = request(client, env, "first")
        assert acquired.status_code == 201
        lease_id = acquired.json()["id"]
        released = client.post(f"/api/v1/leases/{lease_id}/release", json={})
        assert released.status_code == 200
        with workspace_db() as db:
            control = db.get(VmPowerControl, instance.id)
            lease = db.get(WorkspaceLease, UUID(lease_id))
            assert control.phase == "IDLE"
            assert control.idle_due_at == lease.released_at + timedelta(minutes=30)
        again = request(client, env, "second")
        assert again.status_code == 201
        with workspace_db() as db:
            control = db.get(VmPowerControl, instance.id)
            assert control.phase == "ONLINE" and control.idle_due_at is None
