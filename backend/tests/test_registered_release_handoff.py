"""Registered asset reuse is decided in the API with its actual admission projection."""

import json
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from test_workspace_leases import _seed
from test_workspace_leases import workspace_db as workspace_db

from app.api.errors import AppError
from app.core.config import get_settings
from app.db.models import (
    AuditLog,
    GuacamoleRevokeOutbox,
    RemoteEnvironmentAsset,
    RemoteSession,
    WorkspaceCollaboration,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
    WorkspaceReuseStatus,
    utcnow,
)
from app.guacamole import FakeGuacamoleProvider
from app.tasks.guacamole_revoke import _finalize_releasing_leases, run_worker_iteration
from app.workspaces.service import (
    acquire_lease,
    finalize_registered_release,
    release_lease,
)


@pytest.fixture(params=["STRICT", "COMPANY_TEST_VM_EXCEPTION"])
def registered(workspace_db, monkeypatch, request):
    owner, admin, env, asset, _ = _seed(workspace_db)
    marker = str(uuid4())
    with workspace_db.begin() as db:
        db.add_all([env, asset])
        env.asset_list_enabled = True
        asset.registration_source_marker = marker
        db.add(RemoteEnvironmentAsset(remote_environment_id=env.id, workspace_instance_id=asset.id))
    source = {
        "version": 1,
        "state": "ACTIVE",
        "source_version_marker": marker,
        "declarations": [
            {
                "provider": "primary",
                "connection_id": asset.guacamole_connection_id,
                "proxmox_node": asset.proxmox_node,
                "proxmox_vm_id": asset.proxmox_vm_id,
                "certificate_policy": request.param,
            }
        ],
    }

    def use_api_source(enabled=True):
        monkeypatch.setenv("APP_REGISTRATION_ENABLED", str(enabled).lower())
        monkeypatch.setenv(
            "APP_COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_ENABLED", str(enabled).lower()
        )
        monkeypatch.setenv("APP_REGISTRATION_SOURCE_JSON", json.dumps(source) if enabled else "")
        get_settings.cache_clear()
        return get_settings()

    try:
        use_api_source()
        with workspace_db() as db:
            lease = acquire_lease(
                db,
                environment_id=env.id,
                user_id=owner.id,
                idempotency_key=str(uuid4()),
                reason="fixture",
            )
        yield owner, admin, env, asset, lease.id, use_api_source
    finally:
        get_settings.cache_clear()


@pytest.mark.parametrize("mode", ["collaboration", "expiry", "forced", "withdrawn"])
def test_registered_release_handoff_is_durable_and_rechecks_authority(
    registered, workspace_db, mode
):
    owner, admin, env, asset, lease_id, use_api = registered
    worker_settings = use_api(False)
    with workspace_db() as db:
        if mode == "expiry":
            lease = db.get(WorkspaceLease, lease_id)
            lease.started_at -= timedelta(hours=3)
            lease.expected_end_at = utcnow() - timedelta(minutes=2)
            db.commit()
            for _ in range(2):
                run_worker_iteration(db, FakeGuacamoleProvider(), settings=worker_settings)
            assert (
                db.scalar(
                    select(func.count())
                    .select_from(AuditLog)
                    .where(
                        AuditLog.action == "LEASE_EXPIRY_RELEASE_REQUESTED",
                        AuditLog.object_id == lease_id,
                    )
                )
                == 1
            )
        elif mode == "collaboration":
            from app.collaboration.service import reconcile_workspaces

            db.get(WorkspaceLease, lease_id).status = WorkspaceLeaseStatus.DISCONNECTED
            remote = RemoteSession(
                lease_id=lease_id,
                guacamole_session_id="synthetic-parent",
                connection_id=asset.guacamole_connection_id,
                launch_reference="remote-launch:parent",
                connect_event_id=uuid4(),
                ticket_digest="a" * 64,
                browser_session_digest="b" * 64,
                connected_at=utcnow() - timedelta(seconds=10),
                disconnected_at=utcnow(),
            )
            db.add(remote)
            db.flush()
            row = WorkspaceCollaboration(
                lease_id=lease_id,
                instance_id=asset.id,
                remote_session_id=remote.id,
                launch_reference=remote.launch_reference,
                original_tunnel_id="synthetic-parent",
                owner_user_id=owner.id,
                owner_auth_session_id=uuid4(),
                guest_user_id=admin.id,
                state="closed",
                invitation_expires_at=utcnow(),
                release_after_close=True,
            )
            db.add(row)
            db.commit()
            reconcile_workspaces(db, limit=5)
            assert not row.release_after_close
        else:
            force = mode == "forced"
            release_lease(
                db,
                lease_id=lease_id,
                user_id=admin.id if force else owner.id,
                force=force,
                release_reason="fixture" if force else None,
                defer_registered_completion=True,
            )
        assert _finalize_releasing_leases(db, now=utcnow(), settings=worker_settings) == 0
        assert db.get(WorkspaceLease, lease_id).status == WorkspaceLeaseStatus.RELEASING
        assert db.get(WorkspaceLeaseSlot, asset.id) is not None

    settings = use_api(mode != "withdrawn")
    with workspace_db() as db:
        assert finalize_registered_release(db, lease_id, settings=settings)
        assert not finalize_registered_release(db, lease_id, settings=settings)
        assert db.get(WorkspaceLeaseSlot, asset.id) is None
        status = db.get(WorkspaceLease, lease_id).status
        assert status == {
            "expiry": WorkspaceLeaseStatus.EXPIRED,
            "forced": WorkspaceLeaseStatus.FORCE_RELEASED,
        }.get(mode, WorkspaceLeaseStatus.RELEASED)
        stored = db.get(WorkspaceInstance, asset.id)
        if mode == "withdrawn":
            assert stored.status == WorkspaceInstanceStatus.MAINTENANCE
            assert stored.reuse_status == WorkspaceReuseStatus.CLEANUP_REQUIRED
        else:
            assert stored.reuse_status == WorkspaceReuseStatus.READY
            next_lease = acquire_lease(
                db,
                environment_id=env.id,
                user_id=owner.id,
                idempotency_key=str(uuid4()),
                reason="fixture",
            )
            assert next_lease.workspace_instance_id == asset.id and next_lease.id != lease_id


def test_registered_release_waits_for_original_disconnect_and_revoke(registered, workspace_db):
    owner, _, _, asset, lease_id, use_api = registered
    with workspace_db() as db:
        lease = db.get(WorkspaceLease, lease_id)
        release_lease(db, lease_id=lease.id, user_id=owner.id, defer_registered_completion=True)
        remote = RemoteSession(
            lease_id=lease.id,
            guacamole_session_id="synthetic",
            connection_id=asset.guacamole_connection_id,
            launch_reference="remote-launch:synthetic",
            connect_event_id=uuid4(),
            ticket_digest="a" * 64,
            browser_session_digest="b" * 64,
        )
        revoke = GuacamoleRevokeOutbox(
            lease_id=lease.id,
            launch_reference=remote.launch_reference,
            reason="LEASE_RELEASED",
            status="RETRYABLE",
            required_for_release=True,
            release_generation=lease.release_generation,
        )
        db.add_all([remote, revoke])
        db.commit()
        settings = use_api()
        assert not finalize_registered_release(db, lease.id, settings=settings)
        remote.disconnected_at = utcnow()
        db.commit()
        with pytest.raises(AppError, match="pending"):
            finalize_registered_release(db, lease.id, settings=settings)
        db.rollback()
        assert db.get(WorkspaceLeaseSlot, asset.id) is not None
        revoke.status, revoke.delivered_at = "SUCCEEDED", utcnow()
        db.commit()
        assert finalize_registered_release(db, lease.id, settings=settings)
        assert db.get(WorkspaceInstance, asset.id).reuse_status == WorkspaceReuseStatus.READY


def test_lost_hospital_access_is_fenced_by_worker_and_finalized_in_api(
    registered, workspace_db, monkeypatch
):
    owner, _, env, asset, lease_id, use_api = registered
    monkeypatch.setenv("APP_HOSPITAL_ACCESS_ENFORCED", "true")
    worker = use_api(False)
    with workspace_db() as db:
        run_worker_iteration(db, FakeGuacamoleProvider(), settings=worker)
        lease = db.get(WorkspaceLease, lease_id)
        assert lease.release_reason == "hospital_access_revoked" and lease.force_release_requested
        assert lease.status == WorkspaceLeaseStatus.RELEASING
    with workspace_db() as db:
        assert finalize_registered_release(db, lease_id, settings=use_api())
        assert db.get(WorkspaceLease, lease_id).status == WorkspaceLeaseStatus.FORCE_RELEASED
        assert db.get(WorkspaceInstance, asset.id).reuse_status == WorkspaceReuseStatus.READY
        with pytest.raises(AppError) as denied:
            acquire_lease(db, environment_id=env.id, user_id=owner.id,
                          idempotency_key=str(uuid4()), reason="fixture")
        assert denied.value.code == "HOSPITAL_ACCESS_DENIED"
