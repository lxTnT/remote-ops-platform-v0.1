"""Strict receipt consumers; actual Docker producer evidence is isolated separately."""

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
from runtime_release.core import ReleaseError, atomic_write, canonical_bytes, sha256
from runtime_release.operations import OperationPlan
from runtime_release.schema_native import (
    LEGACY_API_IMAGE, LEGACY_COMMANDS, LEGACY_SOURCE, WRITERS,
    NativeSchemaTransition, _stop_stdout_matches,
)

pytestmark = pytest.mark.skipif(os.name != "posix", reason="root private native receipts")


@pytest.fixture
def stopped(tmp_path, monkeypatch):
    n = object.__new__(NativeSchemaTransition)
    n.directory = tmp_path / "registry/journal" / str(uuid4()) / "schema-transition"
    n.directory.mkdir(parents=True)
    n.spec = {
        "source": {"root": str(tmp_path / "old"), "source_commit": LEGACY_SOURCE,
                   "image_id": LEGACY_API_IMAGE},
        "database": {"id": "d" * 64, "networks": {"db": "n"}},
    }
    n.plan = OperationPlan(str(uuid4()), "deploy", "synthetic", "test-project", "target",
                           metadata={"schema_transition": n.spec})
    n.docker = "docker"
    n.values = {"APP_MYSQL_USER": "synthetic", "APP_MYSQL_DATABASE": "synthetic"}
    rows = {}
    for i, role in enumerate(WRITERS):
        rows[role] = {
            "Id": str(i + 1) * 64, "Image": LEGACY_API_IMAGE,
            "Mounts": [], "NetworkSettings": {"Networks": {}}, "RestartCount": 0,
            "Config": {"Cmd": LEGACY_COMMANDS.get(role, ["python"]),
                       "Entrypoint": ["/usr/local/bin/remote-ops-app-entrypoint"]},
            "State": {"Running": False, "Pid": 0, "Status": "exited",
                      "StartedAt": "fixed-start", "OOMKilled": False,
                      "ExitCode": 137 if role in LEGACY_COMMANDS else 0},
        }
    policy = {"version": 1, "approved_by": "PM",
              "contract": "A60_CONTROLLED_NON_GRACEFUL_QUIESCENCE_V1",
              "source_commit": LEGACY_SOURCE, "source_root": n.spec["source"]["root"],
              "environment": "synthetic", "project": n.plan.project,
              "api_image_id": LEGACY_API_IMAGE,
              "roles": {role: {"cmd": cmd, "entrypoint": rows[role]["Config"]["Entrypoint"],
                               "stop_signal": None,
                               "python_executable": "/usr/local/bin/python3.12"}
                        for role, cmd in LEGACY_COMMANDS.items()}}
    atomic_write(n.directory.parents[2] / "legacy-worker-stop-approval.json",
                 canonical_bytes(policy))
    n.service = lambda role: rows[role]
    n.assert_writer_inventory = lambda: None
    n.assert_objects = lambda baseline: None
    n.assert_no_activity = lambda: None
    n.sql = lambda query: b"0"
    n.data_digest = lambda: {"synthetic": "unchanged"}
    n._assert_disable_proof = lambda: "disable-proof"
    scope = {"fixture": "explicit trusted-source boundary; covered separately"}
    monkeypatch.setattr("runtime_release.source_material.verify_source_workers", lambda *a: scope)
    n._daemon_force_proof = lambda *args: {"time_ns": 61 * 10**9, "message_sha256": "f" * 64}
    n.stop_parent_lock = SimpleNamespace(path=tmp_path / "high.lock", assert_valid=lambda: None)
    path = n.directory / ("stop-events-" + str(uuid4()) + ".jsonl")
    ready = {"event_path": str(path), "operation_id": n.plan.operation_id,
             "project": n.plan.project, "http_status": 200, "ready_at_ns": 1}
    atomic_write(path.with_suffix(".ready.json"), canonical_bytes(ready))
    n.stop_events = SimpleNamespace(ready=ready, snapshot=lambda: [])
    n._start_stop_recorder = lambda: n.stop_events
    initial = {role: n._stop_state(row) for role, row in rows.items()}
    for role in WRITERS[:-1]:
        initial[role].update(running=True, pid=123)
    intent = {"operation_id": n.plan.operation_id,
              "source_scope": scope,
              "plan_sha256": sha256(canonical_bytes(n.plan.as_dict())),
              "database": n.spec["database"], "disable_proof_sha256": "disable-proof",
              "legacy_policy": n._legacy_stop_policy(),
              "high_lock_path": str(n.stop_parent_lock.path),
              "writer_states": initial, "event_ready": ready}
    atomic_write(n.directory / "writer-stop-intent.json", canonical_bytes(intent))
    all_events = []
    for role in WRITERS[:-1]:
        row = rows[role]
        events = [{"id": row["Id"], "role": role, "action": "kill", "signal": "15",
                   "time_ns": 2 * 10**9, "exit_code": None}]
        if role in LEGACY_COMMANDS:
            events.append({**events[0], "signal": "9", "time_ns": 62 * 10**9})
        events += [{**events[0], "action": "die", "signal": None,
                    "time_ns": 63 * 10**9, "exit_code": str(row["State"]["ExitCode"])},
                   {**events[0], "action": "stop", "signal": None,
                    "time_ns": 63 * 10**9, "exit_code": None}]
        all_events += events
        invocation = {"operation_id": n.plan.operation_id, "role": role,
                      "intent_sha256": sha256(canonical_bytes(intent)),
                      "issued_at_ns": 10**9,
                      "argv": ["docker", "stop", "--time", "60", row["Id"]]}
        stdout = (row["Id"] + "\n").encode()
        result = {"invocation": invocation, "native_exit": 0,
                  "stdout_sha256": sha256(stdout), "post_state": n._stop_state(row),
                  "exit_code": row["State"]["ExitCode"], "events": events,
                  "event_path": str(path), "ended_at_ns": 64 * 10**9,
                  "elapsed_ns": 63 * 10**9,
                  "kind": "A60_CONTROLLED_NON_GRACEFUL_TERMINATED",
                  "force_proof": n._daemon_force_proof()}
        atomic_write(n.directory / ("stop-" + role + "-issued.json"), canonical_bytes(invocation))
        atomic_write(n.directory / ("stop-" + role + "-result.json"), canonical_bytes(result))
        atomic_write(n.directory / ("stop-" + role + "-stdout.private"), stdout)
    atomic_write(path, b"".join(canonical_bytes(e) for e in all_events))
    baseline = {"writers": {role: n.identity(row) for role, row in rows.items()}}
    return n, baseline, rows


def test_exact_receipt_is_explicitly_non_graceful(stopped):
    n, baseline, _ = stopped
    receipt = n.confirm_stopped(baseline)
    assert receipt["legacy_non_graceful_roles"] == list(LEGACY_COMMANDS)
    assert receipt["contract"] == "POST_TERMINATION_QUIESCENCE_NOT_CONTINUOUS_IDLE"


def _migration_events(cid):
    return [{"id": cid, "role": "app-migrate", "action": "start", "time_ns": 70 * 10**9,
             "signal": None, "exit_code": None},
            {"id": cid, "role": "app-migrate", "action": "die", "time_ns": 71 * 10**9,
             "signal": None, "exit_code": "0"}]


def test_foreign_migration_before_backup_cannot_become_new_baseline(stopped):
    n, baseline, _ = stopped
    n.stop_events.snapshot = lambda: _migration_events("e" * 64)
    n.data_digest = lambda: pytest.fail("must reject before sampling a new digest")
    with pytest.raises(ReleaseError, match="SCHEMA_MIGRATION_EVENT_UNISSUED"):
        n.confirm_stopped(baseline)
    assert not (n.directory / "writer-quiescence-result.json").exists()


@pytest.fixture
def owned_migration(stopped):
    n, baseline, _ = stopped
    n.confirm_stopped(baseline)
    n.spec["target"] = {"image_id": "sha256:" + "b" * 64}
    n.spec["migration_container"] = "remoteops-c2-migrate-" + n.plan.operation_id
    # Plan identity changes are bound before constructing the explicit native fixture.
    import json
    intent_path = n.directory / "writer-stop-intent.json"
    intent = json.loads(intent_path.read_text())
    intent["plan_sha256"] = sha256(canonical_bytes(n.plan.as_dict()))
    atomic_write(intent_path, canonical_bytes(intent))
    for role in WRITERS[:-1]:
        p = n.directory / ("stop-" + role + "-issued.json")
        invocation = json.loads(p.read_text()); invocation["intent_sha256"] = sha256(canonical_bytes(intent))
        atomic_write(p, canonical_bytes(invocation))
        p = n.directory / ("stop-" + role + "-result.json")
        result = json.loads(p.read_text()); result["invocation"] = invocation
        atomic_write(p, canonical_bytes(result))
    (n.directory / "writer-quiescence-result.json").unlink()
    n.confirm_stopped(baseline)
    n.read_backup = lambda: {"sha256": "c" * 64}
    row = {"Id": "9" * 64, "Image": n.spec["target"]["image_id"], "RestartCount": 0,
           "State": {"Running": False, "Status": "exited", "Pid": 0, "OOMKilled": False,
                     "ExitCode": 0, "StartedAt": "migration-start", "FinishedAt": "migration-end"}}
    n.migration_object = lambda: row
    n._verify_migration_execution = lambda row: None  # Real execution projection covered separately.
    atomic_write(n.directory / "migration-output.private", b"native H proof\n")
    atomic_write(n.directory / "migration-issued.json", canonical_bytes({
        "operation_id": n.plan.operation_id, "phase": "MIGRATION_ISSUED",
        "plan_sha256": sha256(canonical_bytes(n.plan.as_dict())), "database": n.spec["database"],
        "image_id": row["Image"], "container_name": n.spec["migration_container"],
        "stop_intent_sha256": sha256(intent_path.read_bytes()),
        "quiescence_sha256": sha256((n.directory / "writer-quiescence-result.json").read_bytes()),
        "backup_sha256": "c" * 64, "issued_at_ns": 69 * 10**9,
    }))
    atomic_write(n.directory / "migration-result.json", canonical_bytes({
        "container_id": row["Id"], "image_id": row["Image"], "native_exit": 0,
        "database": n.spec["database"], "started_at": "migration-start", "finished_at": "migration-end",
        "output_sha256": sha256(b"native H proof\n"), "confirmed_at_ns": 72 * 10**9,
    }))
    n.stop_events.snapshot = lambda: _migration_events(row["Id"])
    return n, baseline


def test_only_bound_migration_cid_is_consumed(owned_migration):
    n, baseline = owned_migration
    assert n.confirm_stopped(baseline)["writers_stopped"] is True


def test_foreign_cid_after_own_migration_is_rejected(owned_migration):
    n, baseline = owned_migration
    n.stop_events.snapshot = lambda: _migration_events("9" * 64) + _migration_events("e" * 64)
    with pytest.raises(ReleaseError, match="SCHEMA_MIGRATION_FOREIGN_OR_REPLAYED_EVENT"):
        n.confirm_stopped(baseline)


@pytest.mark.parametrize("change", ["cid", "image", "cmd", "oom", "restart", "started", "pid"])
def test_changed_native_identity_or_state_is_rejected(stopped, change):
    n, baseline, rows = stopped
    row = rows["sync-worker"]
    if change == "cid": row["Id"] = "f" * 64
    if change == "image": row["Image"] = "sha256:" + "f" * 64
    if change == "cmd": row["Config"]["Cmd"] = ["unknown"]
    if change == "oom": row["State"]["OOMKilled"] = True
    if change == "restart": row["RestartCount"] = 1
    if change == "started": row["State"]["StartedAt"] = "other"
    if change == "pid": row["State"]["Pid"] = 123
    with pytest.raises(ReleaseError): n.confirm_stopped(baseline)


@pytest.mark.parametrize("change", ["missing_force", "foreign_force", "foreign_events", "timeout", "cli_exit"])
def test_unattributable_137_is_rejected(stopped, change):
    import json

    n, baseline, _ = stopped
    path = n.directory / "stop-sync-worker-result.json"
    result = json.loads(path.read_text())
    if change == "missing_force": result.pop("force_proof")
    if change == "foreign_force": result["force_proof"]["message_sha256"] = "0" * 64
    if change == "foreign_events": result["events"][0]["id"] = "f" * 64
    if change == "timeout": result["elapsed_ns"] = 10**9
    if change == "cli_exit": result["native_exit"] = 1
    atomic_write(path, canonical_bytes(result))
    with pytest.raises(ReleaseError): n.confirm_stopped(baseline)


def test_lost_return_never_reissues_stop(stopped):
    n, baseline, _ = stopped
    (n.directory / "stop-sync-worker-result.json").unlink()
    n.runner = lambda *a, **kw: pytest.fail("must not reissue stop")
    with pytest.raises(FileNotFoundError):
        n.stop_writers(baseline, parent_lock=n.stop_parent_lock)


def test_new_observer_cannot_cover_gap(stopped):
    n, baseline, _ = stopped
    n.stop_events.ready = {**n.stop_events.ready, "ready_at_ns": 100}
    with pytest.raises(ReleaseError, match="SCHEMA_STOP_EVENT_COVERAGE_GAP"):
        n.confirm_stopped(baseline)


def test_post_termination_data_change_invalidates_epoch(stopped):
    n, baseline, _ = stopped
    n.confirm_stopped(baseline)
    n.data_digest = lambda: {"synthetic": "changed"}
    with pytest.raises(ReleaseError, match="SCHEMA_QUIESCENCE_EPOCH_CHANGED"):
        n.confirm_stopped(baseline)


@pytest.mark.parametrize("position", range(10))
def test_any_open_durable_or_transaction_gate_rejects(stopped, position):
    n, _, _ = stopped
    counts = ["0"] * 10
    counts[position] = "1"
    n.sql = lambda query: "\n".join(counts).encode()
    with pytest.raises(ReleaseError, match="SCHEMA_WRITER_ACTIVITY_PRESENT"):
        NativeSchemaTransition.assert_no_activity(n)


def test_unknown_backend_writer_on_actual_network_inventory_is_rejected(stopped):
    n, _, rows = stopped
    rows["app-mysql"] = {"Id": n.spec["database"]["id"]}
    n.run = lambda args: ("e" * 64 + "\n").encode()
    n.inspect = lambda cid: {"Config": {"Env": ["APP_DATABASE_NAME=synthetic"]}}
    with pytest.raises(ReleaseError, match="SCHEMA_UNPLANNED_DATABASE_WRITER"):
        NativeSchemaTransition.assert_writer_inventory(n)


def test_unknown_137_outside_approved_two_roles_rejects(stopped):
    n, baseline, rows = stopped
    rows["api"]["State"]["ExitCode"] = 137
    with pytest.raises(ReleaseError):
        n.confirm_stopped(baseline)


def test_missing_explicit_scope_approval_rejects(stopped):
    n, baseline, _ = stopped
    (n.directory.parents[2] / "legacy-worker-stop-approval.json").unlink()
    with pytest.raises(ReleaseError, match="SCHEMA_LEGACY_STOP_APPROVAL_CHANGED"):
        n.confirm_stopped(baseline)


def test_cli_output_accepts_only_full_cid_and_fixed_deprecation_message():
    cid = "a" * 64
    assert _stop_stdout_matches((cid + "\n").encode(), cid)
    assert _stop_stdout_matches(
        ("Flag --time has been deprecated, use --timeout instead\n" + cid + "\n").encode(), cid)
    for raw in (b"", (cid[:12] + "\n").encode(), ("unknown\n" + cid + "\n").encode()):
        assert not _stop_stdout_matches(raw, cid)
