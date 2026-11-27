import importlib.util
import json
import socket
from pathlib import Path

import pytest
from test_vm_power_worker import lab as lab
from test_vm_snapshots import finish_snapshot, request, state
from test_vm_snapshots import snapshot_lab as snapshot_lab

from app.core.config import get_settings
from app.proxmox import snapshots
from app.proxmox.power import PowerRejected
from app.tasks.vm_snapshots import SnapshotWorker


@pytest.fixture
def host(monkeypatch):
    repo = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(repo / "tools"))
    spec = importlib.util.spec_from_file_location(
        "vm_power_service", repo / "deploy/p2-003/scripts/vm-power-service.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("change", ["staged", "removed", "mismatch", "disabled"])
def test_host_returns_only_the_intersection_with_the_actual_api(host, snapshot_lab, change):
    lab = snapshot_lab
    values = {
        "APP_REGISTRATION_ENABLED": "true",
        "APP_REGISTRATION_SOURCE_JSON": get_settings().registration_source_json,
    }
    raw = lab.power.config.model_dump(mode="json")
    digest = lab.power.config.target_digest(lab.target)
    live = {"Config": {"Env": [f"{k}={v}" for k, v in values.items()]}}
    assert host.registered_snapshot_targets(values, live, raw) == {digest}
    projection = json.loads(values["APP_REGISTRATION_SOURCE_JSON"])
    if change == "removed":
        projection["declarations"] = []
    elif change in ("staged", "mismatch"):
        projection["state"] = "STAGED"
    if change == "disabled":
        values["APP_REGISTRATION_ENABLED"] = "false"
    values["APP_REGISTRATION_SOURCE_JSON"] = json.dumps(projection)
    if change != "mismatch":
        live["Config"]["Env"] = [f"{k}={v}" for k, v in values.items()]
    assert host.registered_snapshot_targets(values, live, raw) == set()


@pytest.mark.parametrize("phase", ["QUEUED", "TRACKING"])
def test_worker_rechecks_only_unissued_restore_on_restart(snapshot_lab, monkeypatch, phase):
    t = snapshot_lab
    snapshot_id, _ = request(t)
    finish_snapshot(t)
    t.provider.guest, t.provider.task_result = "B", "running"
    restore_id, _ = request(t, restore=snapshot_id)
    if phase == "TRACKING":
        t.worker.tick(t.target)
    monkeypatch.setenv("APP_REGISTRATION_ENABLED", "false")
    get_settings.cache_clear()
    restarted = SnapshotWorker(t.db, t.power, t.provider)
    t.provider.task_result = "ok"
    restarted.tick(t.target)
    if phase == "QUEUED":
        assert state(t, restore_id) == ("FAILED", "SNAPSHOT_ASSET_UNREGISTERED", None)
        assert len(t.provider.submissions) == 1 and t.provider.guest == "B"
    else:
        assert state(t, restore_id) == ("SUCCEEDED", None, None)
        assert len(t.provider.submissions) == 2 and t.provider.guest == "A"


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="Requires a Unix-domain socket")
def test_commissioned_host_grants_and_revokes_over_unix_socket(host, tmp_path, monkeypatch):
    path = tmp_path / "admit.sock"
    monkeypatch.setattr(snapshots, "_ADMISSION_SOCKET", str(path))
    digest = "a" * 64
    allowed = {digest}
    with host.SnapshotAdmissionServer(path, lambda value: value in allowed):
        with snapshots.registration_grant(digest):
            pass
        allowed.clear()
        with (
            pytest.raises(PowerRejected, match="SNAPSHOT_ASSET_UNREGISTERED"),
            snapshots.registration_grant(digest),
        ):
            pytest.fail("revoked grant")
