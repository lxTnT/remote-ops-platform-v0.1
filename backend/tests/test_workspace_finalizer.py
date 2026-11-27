"""Exercise the deployed API's lifespan against a file-backed, independent SQLite fixture."""

import json
import os
import threading
import time
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from test_workspace_leases import _client, _seed
from test_workspace_leases import workspace_db as workspace_db
from test_workspace_wake import request, seed_managed

from app.core.config import get_settings
from app.db.models import (
    GuacamoleMaintenanceFence,
    ProxmoxStatus,
    RemoteEnvironment,
    RemoteEnvironmentAsset,
    WorkspaceInstance,
    WorkspaceLease,
    WorkspaceLeaseAcquisition,
    WorkspaceLeaseStatus,
    WorkspaceReuseStatus,
    utcnow,
)
from app.main import create_app
from app.proxmox.provider import FakeProxmoxProvider
from app.tasks import workspace_finalizer
from app.workspaces.service import release_lease
from app.workspaces.vm_power import VmPowerControl
from app.workspaces.wake_request import FAILED, STARTING, WorkspaceWakeRequest


@pytest.mark.parametrize("outcome", ["ready", "withdrawn", "expired", "maintenance"])
def test_api_restart_finishes_original_registered_wake_with_current_policy(
    workspace_db, tmp_path, monkeypatch, outcome
):
    user, _, env, asset = seed_managed(workspace_db, "PARKED")
    transfer = tmp_path / "transfer"
    transfer.mkdir()
    marker = str(uuid4())
    entry = {
        "provider": "primary",
        "proxmox_node": asset.proxmox_node,
        "proxmox_vm_id": asset.proxmox_vm_id,
        "connection_id": asset.guacamole_connection_id,
        "certificate_policy": "COMPANY_TEST_VM_EXCEPTION",
    }
    source = {
        "version": 1,
        "state": "ACTIVE",
        "source_version_marker": marker,
        "declarations": [entry],
    }
    monkeypatch.setenv("APP_REGISTRATION_SOURCE_JSON", json.dumps(source))
    monkeypatch.setenv("APP_REGISTRATION_ENABLED", "true")
    monkeypatch.setenv("APP_COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_ENABLED", "true")
    monkeypatch.setenv("APP_FILE_TRANSFER_ENABLED", "true")
    monkeypatch.setenv("APP_FILE_TRANSFER_DIRECTORY_ROOT", str(transfer))
    monkeypatch.setenv(
        "APP_FILE_TRANSFER_DIRECTORY_GID", str(os.getgid() if hasattr(os, "getgid") else 1000)
    )
    get_settings.cache_clear()
    try:
        with workspace_db.begin() as db:
            environment = db.get(RemoteEnvironment, env.id)
            environment.asset_list_enabled = True
            environment.file_upload_enabled = environment.file_download_enabled = True
            db.get(WorkspaceInstance, asset.id).registration_source_marker = marker
            db.add(
                RemoteEnvironmentAsset(remote_environment_id=env.id, workspace_instance_id=asset.id)
            )
        with _client(workspace_db, user=user) as client:
            response = request(client, env, "original")
            assert response.status_code == 202, response.text
            rid = UUID(response.json()["request_id"])
        with workspace_db.begin() as db:
            db.get(VmPowerControl, asset.id).phase = "READY"
            instance = db.get(WorkspaceInstance, asset.id)
            instance.proxmox_status = ProxmoxStatus.RUNNING
            instance.proxmox_last_synced_at = utcnow()
            if outcome == "expired":
                db.get(WorkspaceWakeRequest, rid).deadline_at = utcnow() - timedelta(seconds=1)
            elif outcome == "maintenance":
                db.get(GuacamoleMaintenanceFence, "GLOBAL").phase = "APPLYING"
        if outcome == "withdrawn":
            entry["connection_id"] = "newly-approved-different-connection"
            monkeypatch.setenv("APP_REGISTRATION_SOURCE_JSON", json.dumps(source))
            get_settings.cache_clear()
        # A new API process can recover the request without an operator poll or another application.
        with TestClient(create_app(finalizer_sessions=workspace_db)):
            deadline = time.monotonic() + 8
            while True:
                with workspace_db() as db:
                    result = db.get(WorkspaceLeaseAcquisition, rid)
                    if result.lease_id or result.result_error_code == FAILED:
                        break
                assert time.monotonic() < deadline, "API did not finish the queued wake"
                time.sleep(0.025)
        with workspace_db() as db:
            assert db.get(VmPowerControl, asset.id).wake_request_id is None
            if outcome == "ready":
                lease = db.scalars(select(WorkspaceLease)).one()
                assert result.lease_id == lease.id and lease.user_id == user.id
                assert lease.file_upload_enabled and lease.file_download_enabled
                assert (transfer / lease.transfer_directory_name / "Download").is_dir()
            else:
                assert result.result_error_code == FAILED
                assert db.scalar(select(func.count()).select_from(WorkspaceLease)) == 0
                assert not list(transfer.iterdir())
        if outcome == "ready":
            with workspace_db() as db:
                lease = release_lease(
                    db, lease_id=result.lease_id, user_id=user.id, defer_registered_completion=True
                )
                assert lease.status == WorkspaceLeaseStatus.RELEASING
            with TestClient(create_app(finalizer_sessions=workspace_db)):
                deadline = time.monotonic() + 8
                while True:
                    with workspace_db() as db:
                        if (
                            db.get(WorkspaceLease, result.lease_id).status
                            == WorkspaceLeaseStatus.RELEASED
                        ):
                            assert (
                                db.get(WorkspaceInstance, asset.id).reuse_status
                                == WorkspaceReuseStatus.READY
                            )
                            assert db.get(VmPowerControl, asset.id).phase == "IDLE"
                            break
                    assert time.monotonic() < deadline, "API did not finish the handed-off release"
                    time.sleep(0.025)
            assert not list(transfer.iterdir())
            with _client(workspace_db, user=user) as client:
                assert request(client, env, "reapply").status_code == 201
    finally:
        get_settings.cache_clear()


def test_a_blocked_first_wake_does_not_starve_the_next(workspace_db, monkeypatch):
    user, _, _, first, second = _seed(workspace_db, pooled=True)
    ids = sorted((uuid4(), uuid4()))
    with workspace_db.begin() as db:
        for request_id, instance in zip(ids, (first, second), strict=True):
            db.add(
                WorkspaceLeaseAcquisition(
                    id=request_id,
                    user_id=user.id,
                    idempotency_key_hash=request_id.hex,
                    request_fingerprint=request_id.hex,
                    result_error_code=STARTING,
                    result_status_code=202,
                )
            )
            db.add(
                VmPowerControl(
                    instance_id=instance.id,
                    node=instance.proxmox_node,
                    vm_id=instance.proxmox_vm_id,
                    connection_id=instance.guacamole_connection_id,
                    capability_observed_at=utcnow(),
                    phase="READY",
                    wake_request_id=request_id,
                    target_digest="0" * 64,
                )
            )
    visited = []

    def busy(session, request_id):
        visited.append(request_id)
        raise RuntimeError("temporary")

    monkeypatch.setattr(workspace_finalizer, "finalize_wake_acquisition", busy)
    settings = get_settings().model_copy(update={"workspace_release_finalize_batch_size": 1})
    runner = workspace_finalizer.WorkspaceFinalizer(workspace_db, settings, FakeProxmoxProvider({}))
    for _ in range(4):
        runner.finish_wakes(threading.Event())
    assert visited == [*ids, ids[0]]
