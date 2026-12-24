"""FE-010's paired native scope and non-destructive rollback guards."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))

from runtime_release.core import ReleaseError
from runtime_release.core import canonical_bytes, sha256
from runtime_release.operations import OperationPlan
from runtime_release.schema_native import (
    FE010_BACKEND_HEAD,
    FE010_GATEWAY_HEAD,
    FE010_GATEWAY_SOURCE,
    FE010_WRITERS,
    WRITERS,
    NativeSchemaTransition,
    PAIRED_INTERRUPT_WORKERS,
)
from runtime_release.schema_versions import BACKEND_0027, BACKEND_0040


@pytest.fixture
def pair(tmp_path):
    app = object.__new__(NativeSchemaTransition)
    app.directory = tmp_path
    app.docker = "docker"
    app.values = {
        "APP_MYSQL_DATABASE": "app_db",
        "APP_MYSQL_USER": "app_user",
        "GATEWAY_MYSQL_DATABASE": "gateway_db",
        "GATEWAY_MYSQL_USER": "gateway_user",
    }
    app.source_head = BACKEND_0027
    app.target_head = FE010_BACKEND_HEAD
    operation_id = str(uuid4())
    app.spec = {
        "version": 2,
        "source": {"head": app.source_head, "image_id": "sha256:" + "a" * 64},
        "target": {"head": app.target_head, "image_id": "sha256:" + "b" * 64},
        "migration_container": "remoteops-c2-migrate-" + operation_id,
        "database": {"id": "c" * 64, "networks": {"app-network": "1"}},
        "gateway": {
            "source": {"head": FE010_GATEWAY_SOURCE, "image_id": "sha256:" + "d" * 64},
            "target": {"head": FE010_GATEWAY_HEAD, "image_id": "sha256:" + "e" * 64},
            "migration_container": "remoteops-fe010-gateway-migrate-" + operation_id,
            "database": {"id": "f" * 64, "networks": {"gateway-network": "2"}},
        },
    }
    app.plan = OperationPlan(
        operation_id, "deploy", "synthetic", "pair-qa", str(tmp_path),
        metadata={"schema_transition": app.spec},
    )
    app.runner = lambda *args, **kw: pytest.fail("unexpected Docker call")
    return app


def test_gateway_mysql_scope_is_independent_of_backend(pair, monkeypatch):
    gateway = pair.gateway()
    row = {
        "Id": gateway.spec["database"]["id"],
        "Config": {"Labels": {
            "com.docker.compose.project": pair.plan.project,
            "com.docker.compose.service": "gateway-db",
        }},
        "State": {"Running": True},
    }
    monkeypatch.setattr(gateway, "inspect", lambda _: row)
    monkeypatch.setattr(gateway, "identity", lambda _: gateway.spec["database"])
    args = gateway.mysql_argv("SELECT 1")
    assert args[:2] == ["exec", gateway.spec["database"]["id"]]
    assert "/run/secrets/gateway_db_root_password" in args[5]
    assert "--database=gateway_db" in args
    assert gateway.directory == pair.directory / "gateway"
    assert gateway.quiescence_directory == pair.directory
    row["Config"]["Labels"]["com.docker.compose.service"] = "app-mysql"
    with pytest.raises(ReleaseError, match="SCHEMA_DATABASE_IDENTITY_CHANGED"):
        gateway.mysql_argv("SELECT 1")


def test_no_data_store_digest_may_be_omitted(pair, monkeypatch):
    monkeypatch.setattr(pair, "assert_objects", lambda _: None)
    monkeypatch.setattr(pair, "data_digest", lambda: {"existing_app": "same"})
    gateway = SimpleNamespace(data_digest=lambda: {"existing_gateway": "same"})
    monkeypatch.setattr(pair, "gateway", lambda: gateway)
    source = {"data": {"existing_app": "same"}, "gateway_data": {"existing_gateway": "same"}}
    pair.assert_data(source)
    gateway.data_digest = lambda: {"existing_gateway": "changed"}
    with pytest.raises(ReleaseError, match="SCHEMA_GATEWAY_EXISTING_DATA_CHANGED"):
        pair.assert_data(source)
    with pytest.raises(ReleaseError, match="SCHEMA_GATEWAY_EXISTING_DATA_CHANGED"):
        pair.assert_data({"data": source["data"]})


def test_every_writer_and_database_is_in_paired_inventory(pair, monkeypatch):
    assert pair.writers == FE010_WRITERS
    active = {"app-network": pair.spec["database"]["id"],
              "gateway-network": pair.spec["gateway"]["database"]["id"]}
    monkeypatch.setattr(pair, "service", lambda role: {"Id": role})
    monkeypatch.setattr(pair, "run", lambda args: active[args[-1].split("=")[1]].encode())
    pair.assert_writer_inventory()
    active["gateway-network"] = "foreign-container"
    with pytest.raises(ReleaseError, match="SCHEMA_UNPLANNED_DATABASE_WRITER"):
        pair.assert_writer_inventory()
    pair.spec["version"] = 1
    assert pair.writers == WRITERS


@pytest.mark.parametrize("role", list(PAIRED_INTERRUPT_WORKERS))
def test_only_exact_paired_workers_use_explicit_sigint(pair, role):
    entrypoint, command = PAIRED_INTERRUPT_WORKERS[role]
    source = pair.spec["gateway"]["source"] if role == "gateway-worker" else pair.spec["source"]
    state = {"entrypoint": entrypoint, "cmd": command, "stop_signal": "",
             "identity": {"image_id": source["image_id"]}}
    signal = pair._writer_stop_signal(role, state)
    assert signal == 2
    assert pair._writer_stop_argv("cid", signal) == ["docker", "stop", "--signal", "SIGINT", "--time", "60", "cid"]
    assert pair._writer_stop_signal("api", state) == 15
    for changed in (
        {"cmd": ["python", "-m", "other"]}, {"entrypoint": ["sh"]},
        {"stop_signal": "SIGQUIT"}, {"identity": {"image_id": "sha256:" + "f"*64}},
    ):
        with pytest.raises(ReleaseError, match="SCHEMA_PAIRED_STOP_SOURCE_MISMATCH"):
            pair._writer_stop_signal(role, {**state, **changed})
    pair.spec["version"] = 1
    assert pair._writer_stop_signal(role, {}) == 15
    assert pair._writer_stop_argv("cid", 15) == ["docker", "stop", "--time", "60", "cid"]


@pytest.mark.parametrize(("signals", "exit_code", "expected"), [
    ([2], 130, None),
    ([2], 0, None),
    ([15], 0, "SCHEMA_WRITER_STOP_NATIVE_EVENTS_INVALID"),
    ([2, 9], 137, "SCHEMA_LEGACY_STOP_PROOF_INVALID"),
    ([2], 143, "SCHEMA_WRITER_STOP_UNCONFIRMED"),
])
def test_paired_interrupt_event_readback_checks_signal_and_exit(pair, monkeypatch, signals, exit_code, expected):
    role = "gateway-worker"
    entrypoint, command = PAIRED_INTERRUPT_WORKERS[role]
    row = {
        "Id": "a" * 64, "Image": pair.spec["gateway"]["source"]["image_id"],
        "Mounts": [], "NetworkSettings": {"Networks": {}}, "RestartCount": 0,
        "Config": {"Entrypoint": entrypoint, "Cmd": command, "StopSignal": ""},
        "State": {"Running": False, "Pid": 0, "Status": "exited", "StartedAt": "fixed-epoch",
                  "OOMKilled": False, "ExitCode": exit_code},
    }
    monkeypatch.setattr(NativeSchemaTransition, "writers", property(lambda _: (role,)))
    monkeypatch.setattr(pair, "service", lambda requested: row if requested == role else {"State": {"ExitCode": 0}})
    monkeypatch.setattr(pair, "assert_writer_inventory", lambda: None)
    monkeypatch.setattr(pair, "assert_objects", lambda _: None)
    monkeypatch.setattr(pair, "assert_no_activity", lambda: None)
    monkeypatch.setattr(pair, "assert_no_writer_connections", lambda: None)
    gateway = SimpleNamespace(migration_role="gateway-migrate", assert_no_writer_connections=lambda: None)
    monkeypatch.setattr(pair, "gateway", lambda: gateway)
    monkeypatch.setattr(pair, "_assert_disable_proof", lambda: "disable-checked")
    monkeypatch.setattr(pair, "_legacy_stop_policy", lambda: None)
    monkeypatch.setattr("runtime_release.schema_native.read_private_json", lambda p: json.loads(p.read_bytes()))
    monkeypatch.setattr("runtime_release.schema_native.read_ordinary", lambda p, **_: p.read_bytes())
    monkeypatch.setattr("runtime_release.schema_native.atomic_write", lambda p, b, **_: p.write_bytes(b))
    pair.stop_parent_lock = SimpleNamespace(path=pair.directory / "high.lock", assert_valid=lambda: None)
    event_path = pair.directory / ("stop-events-" + str(uuid4()) + ".jsonl")
    ready = {"event_path": str(event_path), "operation_id": pair.plan.operation_id,
             "project": pair.plan.project, "http_status": 200, "ready_at_ns": 1}
    recorder = SimpleNamespace(ready=ready, snapshot=lambda: [])
    pair.stop_events = recorder
    monkeypatch.setattr(pair, "_start_stop_recorder", lambda: recorder)
    event_path.with_suffix(".ready.json").write_bytes(canonical_bytes(ready))
    intent = {
        "operation_id": pair.plan.operation_id, "plan_sha256": sha256(canonical_bytes(pair.plan.as_dict())),
        "database": pair.spec["database"], "disable_proof_sha256": "disable-checked",
        "high_lock_path": str(pair.stop_parent_lock.path), "legacy_policy": None, "event_ready": ready,
        "paired_stop_signals": {role: 2},
        "writer_states": {role: {**pair._stop_state(row), "running": True, "pid": 18}},
    }
    args = pair._writer_stop_argv(row["Id"], 2)
    invocation = {"operation_id": pair.plan.operation_id, "role": role, "argv": args,
                  "intent_sha256": sha256(canonical_bytes(intent)), "issued_at_ns": 2}
    prefix = {"id": row["Id"], "role": role, "time_ns": 3}
    events = [
        *[{**prefix, "action": "kill", "signal": str(s)} for s in signals],
        {**prefix, "action": "die", "exit_code": str(exit_code)}, {**prefix, "action": "stop"},
    ]
    stdout = (row["Id"] + "\n").encode()
    result = {
        "invocation": invocation, "native_exit": 0, "stdout_sha256": sha256(stdout),
        "post_state": pair._stop_state(row), "exit_code": exit_code,
        "events": events, "event_path": str(event_path), "ended_at_ns": 4,
        "kind": "NATIVE_SIGINT_STOP",
    }
    event_path.write_bytes(b"".join(canonical_bytes(event) for event in events))
    for filename, value in (
        ("writer-stop-intent.json", canonical_bytes(intent)),
        (f"stop-{role}-issued.json", canonical_bytes(invocation)),
        (f"stop-{role}-result.json", canonical_bytes(result)),
        (f"stop-{role}-stdout.private", stdout),
    ):
        (pair.directory / filename).write_bytes(value)
    baseline = {"writers": {role: pair.identity(row)}}
    if expected:
        with pytest.raises(ReleaseError, match=expected):
            pair.confirm_stopped(baseline)
    else:
        assert pair.confirm_stopped(baseline)["writers_stopped"] is True


def test_gateway_readback_distinguishes_missing_container_from_transport_failure(pair, monkeypatch):
    gateway = pair.gateway()
    name = gateway.spec["migration_container"]
    response = SimpleNamespace(returncode=1, stdout=b"", stderr=f"Error: No such object: {name}\n".encode())
    monkeypatch.setattr(gateway, "runner", lambda *_args, **_kwargs: response)
    assert gateway.migration_object() is None
    response.stderr = f"error: no such object: {name}\n".encode()
    response.stdout = b"[]\n"
    assert gateway.migration_object() is None
    response.returncode = 2
    with pytest.raises(ReleaseError, match="SCHEMA_MIGRATION_OBSERVATION_UNKNOWN"):
        gateway.migration_object()
    response.returncode = 1
    response.stderr = b"Cannot connect to the Docker daemon"
    with pytest.raises(ReleaseError, match="SCHEMA_MIGRATION_OBSERVATION_UNKNOWN"):
        gateway.migration_object()
    response.returncode = 0
    response.stdout = json.dumps([{
        "Id": "f" * 64,
        "Image": gateway.spec["target"]["image_id"],
        "Config": {"Labels": {
            "com.docker.compose.project": pair.plan.project,
            "com.docker.compose.project.working_dir": pair.plan.version_root,
            "com.docker.compose.service": "app-migrate",
            "remoteops.c2.operation": pair.plan.operation_id,
        }},
    }]).encode()
    with pytest.raises(ReleaseError, match="SCHEMA_MIGRATION_IDENTITY_INVALID"):
        gateway.migration_object()


def test_native_does_not_reissue_when_reply_and_container_are_missing(pair):
    for database in (pair, pair.gateway()):
        (database.directory / "migration-issued.json").touch()
        with pytest.raises(ReleaseError, match="SCHEMA_MIGRATION_ALREADY_ISSUED"):
            database.issue_migration()


def test_confirm_gateway_after_lost_reply_binds_original_container_epoch(pair, monkeypatch):
    gateway = pair.gateway()
    row = {
        "Id": "f" * 64,
        "Image": gateway.spec["target"]["image_id"],
        "RestartCount": 0,
        "State": {"Running": False, "Status": "exited", "ExitCode": 0, "Pid": 0,
                  "OOMKilled": False, "StartedAt": "planned", "FinishedAt": "verified"},
    }
    monkeypatch.setattr(gateway, "_read_migration_intent", lambda: {"issued_once": True})
    monkeypatch.setattr(gateway, "migration_object", lambda: row)
    monkeypatch.setattr(gateway, "_verify_migration_execution", lambda actual: actual is row)
    monkeypatch.setattr(gateway, "schema", lambda: {"head": FE010_GATEWAY_HEAD})

    def run(args):
        assert args == ["logs", row["Id"]]
        return b"FE012_21_PREFLIGHT=PASS MODE=FORWARD_MIGRATION\n"

    def write(path, value, **_):
        path.write_bytes(value)

    monkeypatch.setattr(gateway, "run", run)
    monkeypatch.setattr("runtime_release.schema_native.atomic_write", write)
    monkeypatch.setattr("runtime_release.schema_native.read_ordinary", lambda p, **_: p.read_bytes())
    monkeypatch.setattr("runtime_release.schema_native.read_private_json", lambda p: json.loads(p.read_bytes()))
    confirmed = gateway.confirm_migration()
    assert gateway.confirm_migration() == confirmed
    assert confirmed["schema"] == {"head": FE010_GATEWAY_HEAD}
    row["State"]["StartedAt"] = "unexpected-restart"
    with pytest.raises(ReleaseError, match="SCHEMA_MIGRATION_PROOF_CHANGED"):
        gateway.confirm_migration()


@pytest.mark.parametrize("head", [FE010_BACKEND_HEAD, BACKEND_0040])
def test_retained_rollback_preserves_fe010_fields_and_never_issues_ddl(pair, head):
    assert "workspace_collaborations" in pair.data_projection_exclusions()
    assert "gateway_collaborations" in pair.gateway().data_projection_exclusions()
    pair.spec["mode"] = "retained_rollback"
    pair.source_head = pair.target_head = head
    pair.spec["source"]["head"] = pair.spec["target"]["head"] = head
    pair.spec["gateway"]["source"]["head"] = FE010_GATEWAY_HEAD
    gateway = pair.gateway()
    assert pair.data_projection_exclusions() == gateway.data_projection_exclusions() == ""
    for database in (pair, gateway):
        with pytest.raises(ReleaseError, match="SCHEMA_ROLLBACK_DDL_FORBIDDEN"):
            database.issue_migration()


def test_retained_rollback_requires_application_and_gateway_closure(pair, monkeypatch):
    pair.spec["mode"] = "retained_rollback"
    pair.source_head = FE010_BACKEND_HEAD
    pair.spec["gateway"]["source"]["head"] = FE010_GATEWAY_HEAD
    gateway = pair.gateway()
    state = {"application": "0", "gateway": "0"}

    def application_sql(query):
        assert "active_parent_id IS NOT NULL" in query
        assert "close_runtime_generation IS NULL" in query
        return "\n".join(["0"] * 12 + [state["application"]]).encode()

    def gateway_sql(query):
        assert "desktop_retired<>1" in query
        assert "witness_delivered<>1" in query
        assert "'closed','never_opened'" in query
        return "\n".join(["0"] * 7 + [state["gateway"]]).encode()

    monkeypatch.setattr(pair, "gateway", lambda: gateway)
    monkeypatch.setattr(pair, "sql", application_sql)
    monkeypatch.setattr(gateway, "schema", lambda: {"head": FE010_GATEWAY_HEAD})
    monkeypatch.setattr(gateway, "sql", gateway_sql)
    pair.assert_no_activity()
    state["application"] = "1"
    with pytest.raises(ReleaseError, match="^SCHEMA_WRITER_ACTIVITY_PRESENT$"):
        pair.assert_no_activity()
    state["application"], state["gateway"] = "0", "1"
    with pytest.raises(ReleaseError, match="SCHEMA_GATEWAY_WRITER_ACTIVITY_PRESENT"):
        pair.assert_no_activity()
