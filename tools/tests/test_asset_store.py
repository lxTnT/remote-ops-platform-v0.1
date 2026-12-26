"""Host publication, recovery and independent consumers with synthetic assets."""

from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import json
import sys
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
from runtime_release.asset_store import AssetStore, identity, merged_catalog, record_bytes, seal_catalog
from runtime_release.core import ReleaseError, sha256
from runtime_release.onboarding import OnboardingEffectUnknown
from test_onboarding_connection_edit import fixture


def inventory(tmp_path, *, protect=False):
    case = fixture(tmp_path)
    store = AssetStore("isolated", parent=tmp_path / "assets")
    store.initialize()
    case.adapter.asset_store = case.host.store.asset_store = store
    case.assets = store
    original = record_bytes(case.raw, "imported")
    case.raw = original + original.replace(b"connection.imported.", b"connection.other.")
    if protect:
        case.raw = seal_catalog(store, case.raw)
    case.catalog.write_bytes(case.raw)
    case.state.loaded = sha256(case.raw)
    case.state.bindings.append({
        "proxmox_node": "fixture", "proxmox_vm_id": 76, "guacamole_connection_id": "other",
    })
    source = json.loads(case.values["APP_REGISTRATION_SOURCE_JSON"])
    source["declarations"].append(case.target | {"proxmox_vm_id": 76, "connection_id": "other"})
    case.values["APP_REGISTRATION_SOURCE_JSON"] = json.dumps(source)
    case.other = case.request | {
        "operation_id": str(uuid4()), "connection_id": "other", "proxmox_vm_id": 76,
    }
    case.other_before = case.host._dispatch(case.other)
    case.before = case.host._dispatch(case.request)
    case.checks = []
    case.actions = []
    case.fail = None
    case.proof = None
    case.status = "QUEUED"
    case.adapter.cli.argv = lambda action, identifier: [action, identifier]
    case.adapter.config_workflow.current_declarations = lambda: source["declarations"]

    def invoke(action, identifier, payload):
        assert identifier == case.operation
        case.actions.append(action)
        operation = dict(case.preflight["operation"])
        if action == "authorize" and payload.get("preflight"):
            return case.preflight
        if action == "authorize":
            operation["declarations"] = source["declarations"]
            return {"operation": operation, "authorization": payload["acceptance"]}
        operation.pop("connection_id")
        if action == "begin-asset-update":
            assert payload == {"connection_revision": case.before["revision"]}
            case.proof = {**payload, "outcome": "PENDING", "applied_revision": None}
            case.status = "APPLYING"
        elif action == "finish-asset-update":
            assert case.status == "APPLYING"
            case.proof = {"applied_revision": None, **payload}
            case.status = "COMPLETED" if payload["outcome"] == "APPLIED" else "FAILED"
            if case.fail == "ack":
                raise OnboardingEffectUnknown("CONFIG_EFFECT_UNKNOWN")
        else:
            assert action == "inspect"
        if case.status == "COMPLETED":
            operation["result_instance_id"] = case.instance
        return {"operation": operation | {"status": case.status}, "asset_update": case.proof}

    def verify(assets, connection, operation, base, *, candidate):
        assert base == case.state.loaded
        assert b"changed-secret" in assets.load(connection, operation)
        assert (assets.index().get(identity(connection)) == operation) is not candidate
        assert case.host._dispatch(case.other) == case.other_before
        case.checks.append(candidate)
        if case.fail == ("before" if candidate else "after"):
            raise ReleaseError("ASSET_READBACK_UNVERIFIED")

    case.adapter.cli.invoke = invoke
    case.adapter.reader.verify_asset = verify
    case.input = {
        "version": 1, "action": "submit", "operation_id": case.operation,
        "credentials": {
            "revision": case.before["revision"], "username_action": "KEEP", "domain_action": "CLEAR",
            "hostname": "new.example.invalid", "port": 3392, "password": "changed-secret",
        },
    }
    assert case.host._dispatch(case.input)["accepted"]
    return case


def test_encrypted_import_create_and_edit_across_restart(tmp_path):
    case = inventory(tmp_path, protect=True)
    before = case.before
    assert before["username"].endswith("账号😀")
    assert b"old-secret" not in case.raw
    operation_id = str(uuid4())
    credentials = dict(hostname="demo.invalid", port=3389, username="sample-user",
                       password="sensitive-test", domain="EXAMPLE")
    case.host.store.create_or_replay(operation_id, credentials)
    persisted = case.host.store.load_job(operation_id)
    assert not persisted.get("asset_edit")
    assert case.host.store.load_credentials(operation_id) == credentials
    assert case.host.store.create_or_replay(operation_id, credentials)[1] is True
    candidate, name = case.adapter._write_candidate(
        persisted, credentials, {"mode": "CREATE", "connection_id": "new"}
    )
    fresh = AssetStore("isolated", parent=tmp_path / "assets")
    assert b"sensitive-test" in fresh.base_record(candidate.read_bytes(), name, sealed=True)
    assert record_bytes(candidate.read_bytes(), "other") == record_bytes(case.raw, "other")
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert b"sensitive-test" not in path.read_bytes()
            assert b"sample-user" not in path.read_bytes()
    case.host._process(case.operation)
    assert case.status == "COMPLETED"
    assert b"changed-secret" in fresh.effective(case.raw, "imported", sealed=True)[0]
    assert b"old-secret" in fresh.effective(case.raw, "other", sealed=True)[0]
    with pytest.raises(ReleaseError):
        fresh.effective(case.raw.replace(b"example.invalid", b"broken.invalid"), "imported", sealed=True)


def test_asset_update_isolated_from_other_connections_and_exportable(tmp_path):
    case = inventory(tmp_path)
    queued = tmp_path / "jobs" / case.operation / "credentials.json"
    assert b"changed-secret" not in queued.read_bytes()
    case.host._process(case.operation)
    assert case.status == "COMPLETED"
    assert not queued.exists()
    assert case.actions == ["authorize", "authorize", "begin-asset-update", "finish-asset-update"]
    assert case.checks == [True, False]
    profile = case.host._dispatch(case.request)
    assert profile["port"] == 3392 and profile["domain"] is None
    assert profile["username"] == case.before["username"]
    assert profile["revision"] == case.proof["applied_revision"] != case.before["revision"]
    assert case.host._dispatch(case.other) == case.other_before
    assert case.catalog.read_bytes() == case.raw
    exported = merged_catalog(case.assets, case.raw)
    assert b"changed-secret" in record_bytes(exported, "imported")
    assert record_bytes(exported, "other") == record_bytes(case.raw, "other")
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert b"changed-secret" not in path.read_bytes()
    assert case.host._dispatch(case.input)["replayed"]
    case.operation = str(uuid4())
    case.preflight["operation"]["id"] = case.operation
    case.preflight["preflight"]["operation_id"] = case.operation
    stale = case.host._dispatch(case.input | {"operation_id": case.operation})
    assert not stale["accepted"] and stale["reason_code"] == "SOURCE_CHANGED"


@pytest.mark.parametrize("failure", ["before", "after", "ack", "index"])
def test_recover_original_operation_without_republishing(tmp_path, failure, monkeypatch):
    case = inventory(tmp_path)
    case.fail = failure
    if failure == "index":
        def fail_write(*args):
            raise OSError("interrupted before index replacement")
        monkeypatch.setattr(case.assets, "publish", fail_write)
    if failure == "before":
        case.host._process(case.operation)
    else:
        with pytest.raises((ReleaseError, OSError)):
            case.host._process(case.operation)
        index = case.assets.index_file.read_bytes()
        case.fail = None
        if failure == "after":
            case.status = "NEEDS_ATTENTION"
        case.host._process(case.operation, confirm=True)
        assert case.assets.index_file.read_bytes() == index
    assert case.actions.count("finish-asset-update") == 1
    assert case.checks.count(True) == 1
    if failure in {"before", "index"}:
        assert case.status == "FAILED"
        assert case.host._dispatch(case.request) == case.before
    else:
        assert case.status == "COMPLETED"
        assert case.host._dispatch(case.request)["hostname"] == "new.example.invalid"


def test_lost_or_misbound_asset_must_not_expose_old_credentials(tmp_path):
    case = inventory(tmp_path)
    case.host._process(case.operation)
    store = case.assets
    with pytest.raises(ReleaseError):
        store.load("other", case.operation)
    with pytest.raises(ReleaseError):
        store.publish("imported", None, case.operation)
    (store.records / (case.operation + ".bin")).unlink()
    with pytest.raises(ReleaseError):
        case.host._dispatch(case.request)
    assert case.host._dispatch(case.other) == case.other_before
    store.index_file.unlink()
    with pytest.raises(OSError):
        store.initialize()


def test_mixed_catalog_spacing_preserves_all_connections_and_values(tmp_path):
    from runtime_release.c2_shared import catalog
    from runtime_release.onboarding import _connection_values

    case = inventory(tmp_path)
    other = record_bytes(case.raw, "other")
    edited = record_bytes(case.raw, "imported")
    spaced = b"\r\n".join(b"  " + line.replace(b"=", b" \t=  ", 1)
                            for line in edited.splitlines()) + b"\r\n"
    raw = other + spaced
    assert record_bytes(raw, "imported") == edited
    before = catalog.parse_catalog_inventory(raw)
    assert merged_catalog(case.assets, raw) == other + edited
    updated = record_bytes(raw, "imported").replace(b"port=3389", b"port=3392")
    case.assets.stage("imported", case.operation, updated)
    case.assets.publish("imported", None, case.operation)
    rollback = tmp_path / "export.properties"
    rollback.write_bytes(merged_catalog(case.assets, raw))
    assert catalog.load_catalog_inventory(rollback).connection_ids == before.connection_ids
    assert _connection_values(rollback.read_bytes(), "imported", "STRICT")["port"] == 3392
    assert record_bytes(rollback.read_bytes(), "other") == other
    with pytest.raises((ValueError, ReleaseError)):
        merged_catalog(case.assets, raw.replace(b"protocol=rdp", b"protocol=invalid"))
    with pytest.raises((ValueError, ReleaseError)):
        merged_catalog(case.assets, raw + b"connection.extra.parameter.port=3389\n")


@pytest.mark.parametrize("submit_first", [False, True])
def test_unreceived_confirmation_serializes_with_late_submit(tmp_path, submit_first):
    case = fixture(tmp_path)
    store = AssetStore("isolated", parent=tmp_path / "assets")
    store.initialize()
    case.adapter.asset_store = case.host.store.asset_store = store
    submit = {"version": 1, "action": "submit", "operation_id": case.operation,
              "credentials": {"revision": case.host._dispatch(case.request)["revision"],
                              "username_action": "KEEP", "domain_action": "KEEP", "port": 3391}}
    confirm = {"version": 1, "action": "resolve-input", "operation_id": case.operation}
    arrived, resume = Event(), Event()

    def invoke(action, identifier, payload):
        if (action == "inspect") == submit_first:
            arrived.set()
            assert resume.wait(timeout=4)
        if action == "inspect":
            return {"operation": case.preflight["operation"] | {
                "credentials_received": False, "stage": "AWAITING_INPUT", "last_host_sequence": 0,
            }, "asset_update": None}
        return case.preflight

    case.adapter.cli.invoke = invoke
    with ThreadPoolExecutor(max_workers=1) as pool:
        delayed = pool.submit(case.host._dispatch, confirm if submit_first else submit)
        assert arrived.wait(timeout=4)
        result = case.host._dispatch(submit if submit_first else confirm)
        resume.set()
        if submit_first:
            assert result["accepted"] and delayed.result()["status"] == "QUEUED"
            assert case.host.store.load_credentials(case.operation)["port"] == 3391
        else:
            assert result["reason_code"] == "INPUT_NOT_RECEIVED"
            assert result["credentials_received"] is False
            with pytest.raises(ReleaseError, match="CREDENTIAL_INPUT_CONFLICT"):
                delayed.result()
            assert case.host._dispatch(confirm) == result
            assert not case.host._queued
            assert not case.host.store._credentials_json(case.operation).exists()


def test_stale_waiting_view_cannot_resume_accepted_task(tmp_path):
    case = inventory(tmp_path)
    case.host._next_job()
    case.host.store.update_job(case.operation, status="NEEDS_ATTENTION", stage="NEEDS_ATTENTION",
                               reason_code="CONFIG_EFFECT_UNKNOWN")
    lookup = {"version": 1, "action": "resolve-input", "operation_id": case.operation}
    result = case.host._dispatch(lookup)
    assert result["status"] == "NEEDS_ATTENTION" and result["credentials_received"]
    assert not case.host._queued and not case.host.store.load_job(case.operation).get("confirm_requested")
    assert case.host._dispatch(lookup | {"action": "confirm"})["status"] == "QUEUED"
    assert case.operation in case.host._queued
