"""Local host RPC and edit guards with an isolated catalog and synthetic binding."""

from __future__ import annotations

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))

from runtime_release.core import ReleaseError, sha256
from runtime_release.onboarding import (
    ExecutionContext,
    OnboardingEffectUnknown,
    OnboardingHostService,
    ProductionOnboardingAdapter,
    _connection_values,
    validate_credentials,
)


def fixture(tmp_path, connection_id="imported", policy="STRICT"):
    marker = str(uuid4())
    instance = str(uuid4())
    operation = str(uuid4())
    catalog = tmp_path / "private.properties"
    target = {
        "proxmox_node": "fixture", "proxmox_vm_id": 75, "connection_id": connection_id,
        "provider": "primary", "certificate_policy": policy,
    }
    generator = ProductionOnboardingAdapter._official_generator()
    record = generator.CatalogRecord(
        connection_id, "rdp.example.invalid", "3389", " 测试\\:账号😀", "old-secret:=\\",
        "DOMAIN", policy != "STRICT",
    )
    raw = (
        b"# untouched\r\nconnection.other.parameter.hostname=other.example.invalid\r\n"
        + ("\r\n".join(generator._record_rows(record)) + "\r\n").encode("ascii")
    )
    catalog.write_bytes(raw)
    catalog.chmod(0o600)
    values = {
        "APP_REGISTRATION_ENABLED": "true",
        "APP_COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_ENABLED": "true",
        "GUACAMOLE_CONNECTION_CATALOG_HOST_PATH": str(catalog),
        "APP_REGISTRATION_SOURCE_JSON": json.dumps({
            "version": 1, "state": "ACTIVE", "source_version_marker": marker,
            "declarations": [target],
        }),
    }
    state = SimpleNamespace(revision="config-v1", loaded=sha256(raw), bindings=[{
        "proxmox_node": "fixture", "proxmox_vm_id": 75, "guacamole_connection_id": connection_id,
    }])
    storage = SimpleNamespace(
        current=lambda: state, read_revision=lambda revision: SimpleNamespace(values=values)
    )
    request = {
        "version": 1, "action": "connection", "operation_id": instance,
        "proxmox_node": "fixture", "proxmox_vm_id": 75, "connection_id": connection_id,
    }
    mode = "CREDENTIAL_UPDATE"
    preflight = {
        "operation": {
            "id": operation, "instance_id": instance, "mode": mode,
            "connection_id": connection_id,
            "proxmox_node": "fixture", "proxmox_vm_id": 75, "status": "AWAITING_INPUT",
        },
        "preflight": {
            "operation_id": operation, "mode": mode, "actor_active": True,
            "reservation": True, "fresh_target": True,
        },
    }
    adapter = ProductionOnboardingAdapter(
        runtime_root=tmp_path, environment="test", source_commit="a" * 40, catalog_path=catalog,
        cli=SimpleNamespace(invoke=lambda *args: preflight),
        reader=SimpleNamespace(
            loaded_catalog=lambda: (state.loaded, {"id": "synthetic"}),
            bindings=lambda: (state.bindings, {}),
        ),
        application=SimpleNamespace(store=storage),
    )
    adapter._current_revision_values = lambda: values
    adapter._actual_api_environment = lambda expected: values
    host = OnboardingHostService(
        socket_path=tmp_path / "unused", job_root=tmp_path / "jobs", adapter=adapter,
        peer_verifier=None, require_root=False,
    )
    return SimpleNamespace(
        host=host, adapter=adapter, state=state, operation=operation, instance=instance,
        request=request, catalog=catalog, raw=raw, values=values, target=target, preflight=preflight,
    )


@pytest.mark.parametrize("policy", ["STRICT", "TEST_DEDICATED_EXCEPTION", "COMPANY_TEST_VM_EXCEPTION"])
def test_profile_and_versioned_edit_keep_password_and_other_bytes(tmp_path, policy):
    case = fixture(tmp_path, "imported" if policy == "STRICT" else f"onboarding-{uuid4()}", policy)
    profile = case.host._dispatch(case.request)
    assert set(profile) == {
        "version", "ok", "action", "operation_id", "hostname", "port", "username", "domain", "revision"
    }
    assert "old-secret" not in str(profile)
    assert profile["username"] == " 测试\\:账号😀"
    assert profile["domain"] == "DOMAIN" and profile["port"] == 3389
    assert profile["hostname"] == "rdp.example.invalid"
    assert len(profile["revision"]) == 64 and profile["revision"] != sha256(case.raw)
    assert case.host.store.existing_jobs() == []
    fields = {
        "username_action": "KEEP", "domain_action": "CLEAR", "password": "",
        "revision": profile["revision"], "hostname": "2001:db8::77", "port": 3390,
    }
    submit = {"version": 1, "action": "submit", "operation_id": case.operation, "credentials": fields}
    assert case.host._dispatch(submit)["accepted"]
    job = case.host.store.load_job(case.operation)
    assert job["certificate_policy"] == policy
    assert all(key not in job for key in ["hostname", "username", "password", "domain", "revision", "port"])
    assert not any(
        sensitive in str(case.host.store.journal(case.operation))
        for sensitive in ["old-secret", "2001:db8", "DOMAIN", profile["revision"]]
    )
    normalized = validate_credentials(fields)
    assert "password" not in normalized
    candidate, connection_id = case.adapter._write_candidate(
        job, normalized, {"mode": "CREDENTIAL_UPDATE", "target": case.target}
    )
    expected = case.raw.replace(b"rdp.example.invalid", b"2001\\:db8\\:\\:77")
    expected = expected.replace(b"port=3389", b"port=3390")
    expected = expected.replace(f"connection.{connection_id}.parameter.domain=DOMAIN\r\n".encode(), b"")
    assert candidate.read_bytes() == expected
    assert case.catalog.read_bytes() == case.raw
    assert _connection_values(expected, connection_id, policy)["domain"] is None
    case.state.revision = "config-v2"
    assert case.host._dispatch(submit)["replayed"]
    with pytest.raises(ReleaseError, match="CREDENTIAL_INPUT_CONFLICT"):
        case.host._dispatch(submit | {"credentials": fields | {"port": 3391}})


@pytest.mark.parametrize("drift", ["instance", "revision", "contents", "mapping"])
def test_version_is_scoped_and_drift_is_refused_before_job_acceptance(tmp_path, drift):
    case = fixture(tmp_path)
    profile = case.host._dispatch(case.request)
    fields = {
        "username_action": "SET", "username": "demo", "domain_action": "KEEP",
        "revision": profile["revision"], "password": "private-rejected-test",
    }
    submit = {"version": 1, "action": "submit", "operation_id": case.operation, "credentials": fields}
    if drift == "instance":
        case.preflight["operation"]["instance_id"] = str(uuid4())
    elif drift == "revision":
        case.state.revision = "config-v2"
    elif drift == "mapping":
        case.state.bindings *= 2
    else:
        case.catalog.write_bytes(case.raw.replace(b"old-secret", b"rotated"))
        with pytest.raises(ReleaseError, match="SOURCE_CHANGED"):
            case.host._dispatch(case.request)
        case.state.loaded = sha256(case.catalog.read_bytes())
    reason = "TARGET_CHANGED" if drift == "mapping" else "SOURCE_CHANGED"
    rejected = case.host._dispatch(submit)
    assert rejected == {
        "version": 1, "ok": True, "action": "submit", "operation_id": case.operation,
        "accepted": False, "credentials_received": False, "sequence": 1,
        "status": "FAILED", "stage": "FAILED", "reason_code": reason,
    }
    directory = tmp_path / "jobs" / case.operation
    assert not (directory / "credentials.json").exists()
    assert not case.host._queued
    case.adapter.authorize_submission = lambda *args, **kwargs: pytest.fail("preflight repeated")
    case.host = OnboardingHostService(
        socket_path=tmp_path / "unused", job_root=tmp_path / "jobs", adapter=case.adapter,
        peer_verifier=None, require_root=False,
    )
    assert case.host._dispatch(submit) == rejected
    with pytest.raises(ReleaseError, match="CREDENTIAL_INPUT_CONFLICT"):
        case.host._dispatch(submit | {"credentials": fields | {"password": "changed"}})
    for action in ("status", "confirm"):
        result = case.host._dispatch({"action": action, "version": 1, "operation_id": case.operation})
        assert result["status"] == result["stage"] == "FAILED"
        assert result["reason_code"] == reason and result["sequence"] == 1
        assert "credential_hmac" not in result
        if action == "status":
            assert result["credentials_received"] is False
    case.host._process(case.operation, confirm=True)
    assert not case.host._queued
    assert [row["event"] for row in case.host.store.journal(case.operation)] == ["EDIT_REJECTED"]
    for path in directory.iterdir():
        content = path.read_bytes()
        assert b"private-rejected-test" not in content and profile["revision"].encode() not in content


@pytest.mark.parametrize("failure", ["HOST_UNAVAILABLE", "CONFIG_EFFECT_UNKNOWN", "TIMEOUT", "identity"])
def test_indeterminate_preflight_is_not_a_terminal_rejection(tmp_path, failure):
    case = fixture(tmp_path)
    revision = case.host._dispatch(case.request)["revision"]
    if failure == "TIMEOUT":
        def timeout():
            raise TimeoutError

        case.adapter.reader.loaded_catalog = timeout
    elif failure == "identity":
        case.preflight["operation"]["id"] = str(uuid4())
    else:
        def reject(*args):
            raise OnboardingEffectUnknown(failure)

        case.adapter.cli.invoke = reject
    with pytest.raises(ReleaseError) as rejected:
        case.host._dispatch({
            "version": 1, "action": "submit", "operation_id": case.operation,
            "credentials": {
                "username_action": "KEEP", "domain_action": "CLEAR", "revision": revision,
            },
        })
    assert rejected.value.code not in {"SOURCE_CHANGED", "TARGET_CHANGED"}
    assert not case.host.store.existing_jobs()


@pytest.mark.parametrize("first_rejected", [False, True])
def test_concurrent_preflight_keeps_whichever_decision_was_durable_first(tmp_path, first_rejected):
    case = fixture(tmp_path)
    revision = case.host._dispatch(case.request)["revision"]
    submit = {
        "version": 1, "action": "submit", "operation_id": case.operation,
        "credentials": {"username_action": "KEEP", "domain_action": "CLEAR", "revision": revision},
    }
    arrived = Barrier(2, timeout=5)
    resume = Barrier(2, timeout=5)
    calls = []

    def preflight(*args, **kwargs):
        first = not calls
        calls.append(1)
        if first:
            arrived.wait()
            resume.wait()
        if first == first_rejected:
            return {}
        raise OnboardingEffectUnknown("SOURCE_CHANGED")

    case.adapter.authorize_submission = preflight
    with ThreadPoolExecutor(max_workers=1) as pool:
        delayed = pool.submit(case.host._dispatch, submit)
        arrived.wait()
        winner = case.host._dispatch(submit)
        resume.wait()
        repeated = delayed.result(timeout=5)
    assert winner["accepted"] is not first_rejected
    assert repeated["accepted"] == winner["accepted"]
    assert repeated["status"] == winner["status"]
    assert repeated["sequence"] == winner["sequence"]
    assert (tmp_path / "jobs" / case.operation / "credentials.json").exists() is not first_rejected
    assert len(case.host.store.journal(case.operation)) == 1
    assert bool(case.host._queued) is not first_rejected


def test_never_project_ambiguous_private_catalog_or_mapping(tmp_path):
    case = fixture(tmp_path)
    for change in (
        case.raw + b"connection.imported.parameter.username=duplicate\n",
        case.raw + b"connection.imported.parameter.ignore-cert=true\n",
        case.raw.replace(b"security=nla", b"security=rdp"),
        case.raw.replace(b"DOMAIN", b"\\uFFFF\\uD800"),
        case.raw.replace(b"DOMAIN", b"DOMAIN\\"),
        case.raw.replace(b"hostname=", b"host\\u006eame="),
    ):
        case.catalog.write_bytes(change)
        case.state.loaded = sha256(change)
        with pytest.raises(ReleaseError, match="SOURCE_CHANGED"):
            case.host._dispatch(case.request)
    case.catalog.write_bytes(case.raw)
    case.state.loaded = sha256(case.raw)
    case.state.bindings *= 2
    with pytest.raises(ReleaseError, match="TARGET_CHANGED"):
        case.host._dispatch(case.request)
    with pytest.raises(ReleaseError, match="PROTOCOL_INVALID"):
        case.host._dispatch(case.request | {"password": "ignored"})


@pytest.mark.parametrize("changes", [
    {"port": True}, {"port": 0}, {"hostname": "user@host"}, {"hostname": "bad host"},
    {"port": 3389, "revision": None}, {"hostname": "test", "revision": "A" * 64},
    {"password": ""}, {"username_action": "SET", "username": "new", "revision": ""},
])
def test_edit_shape_rejects_invalid_fields(changes):
    with pytest.raises(ReleaseError, match="INVALID_INPUT"):
        validate_credentials({
            "username_action": "KEEP", "domain_action": "KEEP", "revision": "a" * 64, **changes
        })


def test_waiting_edit_drift_reports_failure_before_maintenance(tmp_path):
    case = fixture(tmp_path)
    revision = case.host._dispatch(case.request)["revision"]
    credentials = {
        "revision": revision, "port": 3390, "username_action": "KEEP", "domain_action": "KEEP",
    }
    store = case.host.store
    store.create_or_replay(case.operation, credentials)
    waiting = store.update_job(
        case.operation, status="WAITING_FOR_IDLE", stage="WAITING_FOR_IDLE", generation=4
    )
    case.state.revision = "config-v2"
    reports = []
    case.adapter._authorized = lambda *args: case.preflight["operation"]

    def invoke(action, operation_id, payload):
        assert action == "report" and operation_id == case.operation
        reports.append(payload)
        assert payload["status"] == payload["stage"] == "FAILED"
        assert payload["reason_code"] == "SOURCE_CHANGED"
        return {"operation": {"id": operation_id, "status": "FAILED", "stage": "FAILED"}}

    case.adapter.cli = SimpleNamespace(argv=lambda *args: ["test", "report"], invoke=invoke)
    result = case.adapter.execute(waiting, credentials, ExecutionContext(store, case.operation))
    assert result.status == "FAILED" and result.clear_credentials
    assert len(reports) == 1 and reports[0]["sequence"] > waiting["sequence"]
    assert case.catalog.read_bytes() == case.raw
    assert not (Path(waiting["job_dir"]) / "candidate").exists()


def test_strict_target_mixed_policy_and_effect_guard(tmp_path, monkeypatch):
    case = fixture(tmp_path)
    source = json.loads(case.values["APP_REGISTRATION_SOURCE_JSON"])
    source["declarations"].append(case.target | {
        "connection_id": "other", "proxmox_vm_id": 76,
        "certificate_policy": "COMPANY_TEST_VM_EXCEPTION",
    })
    case.values["APP_REGISTRATION_SOURCE_JSON"] = json.dumps(source)
    case.adapter.config_workflow.application._config_plan_from_mapping = lambda plan: plan
    profile = case.host._dispatch(case.request)
    credentials = {
        "revision": profile["revision"], "username_action": "KEEP", "domain_action": "KEEP",
        "port": 3390,
    }
    case.host._dispatch({
        "version": 1, "action": "submit", "operation_id": case.operation, "credentials": credentials,
    })
    store = case.host.store
    original = source["declarations"]
    job = store.update_job(
        case.operation, mode="CREDENTIAL_UPDATE", connection_edit_instance_id=case.instance,
        connection_id=case.target["connection_id"], catalog_base_revision=case.state.revision,
        catalog_base_path=str(case.catalog), catalog_base_sha256=sha256(case.raw),
        old_declarations=original, new_declarations=original, shadow_declarations=original,
        active_declarations=original,
    )
    candidate, _ = case.adapter._write_candidate(
        job, credentials, {"mode": job["mode"], "target": case.target}
    )
    store.update_job(case.operation, candidate_catalog=str(candidate))
    monkeypatch.setattr(store, "load_credentials", lambda operation_id: credentials)
    config = {
        "base_revision": case.state.revision,
        "target_revision": f"onboarding-{case.operation}-staged-off",
    }
    payload = {
        "config_plan": config, "operation_plan": {
            **config, "kind": "config", "environment": "test", "metadata": {"config_plan": config},
            "source_commit": case.adapter.source_commit, "version_root": str(tmp_path),
        },
    }
    context = ExecutionContext(store, case.operation)
    case.adapter._authorize_config_effect(context, case.operation, "staged-off", payload)
    tampered = candidate.read_bytes().replace(b"port=3390", b"port=3391")
    candidate.write_bytes(tampered)
    with pytest.raises(ReleaseError, match="SOURCE_CHANGED"):
        case.adapter._authorize_config_effect(context, case.operation, "staged-off", payload)
    candidate.write_bytes(case.raw.replace(b"port=3389", b"port=3390"))
    store.update_job(case.operation, active_declarations=[case.target])
    with pytest.raises(ReleaseError, match="SOURCE_CHANGED"):
        case.adapter._authorize_config_effect(context, case.operation, "staged-off", payload)
