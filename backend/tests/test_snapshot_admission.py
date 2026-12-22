import hashlib
import importlib.util
import json
import socket
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_vm_power_worker import lab as lab
from test_vm_snapshots import finish_snapshot, request, state
from test_vm_snapshots import snapshot_lab as snapshot_lab

from app.core.config import get_settings
from app.proxmox import snapshots
from app.proxmox.power import PowerConfig, PowerRejected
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


def test_current_catalog_updates_readiness_without_rebinding_snapshot(
    host, snapshot_lab, tmp_path, monkeypatch
):
    from runtime_release import core

    config, target = snapshot_lab.power.config, snapshot_lab.target
    raw = config.model_dump(mode="json")
    values = {
        "APP_REGISTRATION_ENABLED": "true",
        "APP_REGISTRATION_SOURCE_JSON": get_settings().registration_source_json,
        "GUACAMOLE_CONNECTION_CATALOG_HOST_PATH": "test.properties",
    }
    content = "".join(
        f"connection.{target.connection_id}.{key}={value}\n"
        for key, value in {
            "protocol": "rdp", "parameter.hostname": "changed.example.test",
            "parameter.port": "3395", "parameter.security": "nla",
            "parameter.username": "synthetic-user", "parameter.password": "synthetic-secret",
        }.items()
    ).encode()
    monkeypatch.setattr(core, "read_ordinary", lambda path, private: content)
    peer = SimpleNamespace(loaded_catalog=lambda: (hashlib.sha256(content).hexdigest(), {"id": 1}))
    endpoints = host.current_rdp_endpoints(values, raw, tmp_path, peer)
    assert endpoints == {str(target.instance_id): ["changed.example.test", 3395]}
    updated = PowerConfig.model_validate(raw | {"rdp_endpoints": endpoints})
    assert updated.target_digest(target) == config.target_digest(target)
    assert updated.targets == config.targets
    disabled = values | {"APP_REGISTRATION_ENABLED": "false"}
    assert host.current_rdp_endpoints(disabled, raw, tmp_path, None) == {}
    raw["targets"][0]["vm_id"] += 1
    assert host.current_rdp_endpoints(values, raw, tmp_path, peer) == {}
    peer.loaded_catalog = lambda: ("0" * 64, {"id": 1})
    with pytest.raises(ValueError, match="WORKER_CATALOG_MISMATCH"):
        host.current_rdp_endpoints(values, raw, tmp_path, peer)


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
