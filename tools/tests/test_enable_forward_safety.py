"""Current no-commit predicates are distinct from a reconstructed old return."""

import copy
import json
import os
import sys
from pathlib import Path
from uuid import uuid4

import pytest

sys.path[:0] = [str(Path(__file__).parents[1]), str(Path(__file__).parent)]
from runtime_release.core import ReleaseError, atomic_write, canonical_bytes, sha256
from runtime_release.operations import OperationPlan
from runtime_release.schema_native import NativeSchemaTransition
from test_schema_transition import data_rows

pytestmark = pytest.mark.skipif(os.name != "posix", reason="root private/process facts")


@pytest.mark.parametrize("failure", [None, "DB_ON", "PENDING", "TRANSACTION", "AUDIT", "WORKER", "ENV", "FOREIGN_ORPHAN", "RUNNING_ADMIN", "NATIVE_PROOF", "GATE", "PROCESS", "MISSING_ORIGINAL"])
def test_actual_forward_no_commit_predicates_reject_unknowns(tmp_path, monkeypatch, failure):
    n = NativeSchemaTransition.__new__(NativeSchemaTransition)
    n.directory = tmp_path / "schema-transition"
    n.directory.mkdir()
    root = tmp_path / "material"
    root.mkdir()
    atomic_write(root / ".env", b"synthetic=unchanged\n")
    op = str(uuid4())
    n.plan = OperationPlan(op, "deploy", "synthetic", "synthetic", "target", version_root=str(root))
    rows = data_rows()
    worker = copy.deepcopy(rows["guacd"])
    worker["Config"]["Labels"] = {"com.docker.compose.service": "proxmox-refresh-worker"}
    rows["proxmox-refresh-worker"] = worker
    migration = copy.deepcopy(rows["guac-db"])
    migration["Config"]["Labels"] = {"com.docker.compose.service": "app-migrate"}
    n.service = lambda role: rows[role]
    n.migration_object = lambda: migration
    inv = tmp_path / "original-invocation.private.json"
    output = tmp_path / "original-output.private.json"
    atomic_write(inv, canonical_bytes({"operation_id": op, "pid": 99999999}))
    atomic_write(output, canonical_bytes({"status": "UNKNOWN", "operation_id": op}))
    baseline = {"data_objects": {k:n.identity(v) for k,v in rows.items() if k != "proxmox-refresh-worker"},
                "data_lifetimes": {k:n._stop_state(v) for k,v in rows.items() if k != "proxmox-refresh-worker"}}
    a = {"original_invocation_path": str(inv), "original_invocation_sha256": sha256(inv.read_bytes()),
         "original_invocation_mtime_ns": inv.stat().st_mtime_ns,
         "original_controller_output": str(output), "original_controller_output_sha256": sha256(output.read_bytes()),
         "expected_worker": n._stop_state(worker), "environment_sha256": sha256((root / ".env").read_bytes()),
         "migration_container_id": migration["Id"], "data_baseline": baseline}
    counts = ["0\t1", "0", "0"]
    if failure == "DB_ON": counts[0] = "1\t1"
    if failure == "PENDING": counts[0] = "0\t0"
    if failure == "TRANSACTION": counts[1] = "1"
    if failure == "AUDIT": counts[2] = "1"
    if failure == "WORKER": worker["RestartCount"] = 1
    if failure == "ENV": atomic_write(root / ".env", b"synthetic=changed\n")
    if failure == "NATIVE_PROOF": atomic_write(n.directory / "control-native-enable.json", b"existing native proof")
    if failure == "PROCESS":
        atomic_write(inv, canonical_bytes({"operation_id": op, "pid": os.getpid()}))
        a["original_invocation_sha256"] = sha256(inv.read_bytes())
        a["original_invocation_mtime_ns"] = inv.stat().st_mtime_ns
    if failure == "MISSING_ORIGINAL": inv.unlink()
    if failure == "GATE":
        exists = Path.exists
        monkeypatch.setattr(Path, "exists", lambda path: True if str(path) == "/var/lib/remote-ops/proxmox-refresh-control/inflight.json" else exists(path))
    own = migration["Id"]
    listed = [own]
    views = {own: migration}
    if failure in {"FOREIGN_ORPHAN", "RUNNING_ADMIN"}:
        extra = copy.deepcopy(migration)
        extra["Id"] = "f" * 64
        extra["Config"]["Labels"]["com.docker.compose.service"] = "app-migrate" if failure == "FOREIGN_ORPHAN" else "admin-cli"
        extra["State"]["Running"] = True
        listed.append(extra["Id"])
        views[extra["Id"]] = extra
    n.sql = lambda query: ("\n".join(counts) + "\n").encode()
    n.run = lambda args: ("\n".join(listed) + "\n").encode()
    n.inspect = lambda cid: views[cid]
    n._target_rendered = lambda: (root, {"services": {"admin-cli": {}, "proxmox-refresh-worker": {}}})
    n.confirm_target_roles = lambda before: {"inherited_target_reader_seam": True}
    if failure is None:
        assert n.forward_enable_no_commit(a) == {"current_no_committed_enable": True, "original_return_reconstructed": False}
    else:
        with pytest.raises((ReleaseError, OSError)): n.forward_enable_no_commit(a)
