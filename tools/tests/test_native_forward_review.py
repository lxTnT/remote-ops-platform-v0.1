"""NF1/NF3 actual forward and formal after consumers; external facts are seams."""
import json
import os
import sys
import shutil
import subprocess
import importlib.util
import marshal
import struct
import ast
import hashlib
import uuid
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace as NS
from uuid import uuid4

import pytest

sys.path[:0] = [str(Path(__file__).parents[1]), str(Path(__file__).parent)]
from runtime_release.core import atomic_write, canonical_bytes, sha256, ReleaseError
from runtime_release.operations import OperationPlan, ControlObservation
from runtime_release.schema_native import NativeSchemaTransition
from runtime_release.schema_transition import SchemaTransition
from test_schema_transition import data_rows
from test_runtime_release_effective_health import default_validator, IMAGE_CHECK

pytestmark = pytest.mark.skipif(os.name != "posix", reason="root private native evidence")


def producer_admin_argv(root, project, attempt, image, phase, capture):
    """Run only the approved producer's argv construction, never run_external."""
    script = Path(__file__).parents[2] / "deploy/p2-003/scripts/proxmox-refresh-control.sh"
    body = script.read_text().split("<<'PY'\n")[-1].rsplit("\nPY", 1)[0]
    nodes = []
    for node in ast.parse(body).body:
        if isinstance(node, ast.FunctionDef) and node.name in {"compose_prefix", "request_hash", "admin_command"}:
            if node.name == "admin_command":
                stop = next(i for i, item in enumerate(node.body) if isinstance(item, ast.Assign)
                            and isinstance(item.value, ast.Call) and isinstance(item.value.func, ast.Name)
                            and item.value.func.id == "run_external")
                node.body = node.body[:stop] + [ast.Return(value=ast.Name(id="argv", ctx=ast.Load()))]
            nodes.append(node)
    scope = {"Path": Path, "uuid": uuid, "hashlib": hashlib, "json": json, "root": root,
             "compose_project": project, "action": "enable", "reason": "ACTIVATION_BEGIN", "operation_id": attempt,
             "source_commit": "a" * 40, "api_image_digest": image, "worker_id": ("1" if phase == "PREFLIGHT" else "2") * 64,
             "worker_env_state": "DISABLED" if phase == "PREFLIGHT" else "ENABLED", "input_fingerprint": "3" * 64,
             "lock_path": Path("/run/lock/remote-ops-p2-003-proxmox-refresh-control.lock"),
             "attestation_container_path": "/run/remote-ops/proxmox-refresh-control-attestation",
             "create_proof": lambda *args: capture / ("proof.1" if phase == "PREFLIGHT" else "proof.2")}
    exec(compile(ast.fix_missing_locations(ast.Module(body=nodes, type_ignores=[])), str(script), "exec"), scope)
    return scope["admin_command"]("inspect" if phase == "PREFLIGHT" else "apply", phase=phase,
                                  previous="1" * 64, preflight_ok=phase == "APPLY", mode="preflight" if phase == "PREFLIGHT" else "")


def forward_case(tmp_path, monkeypatch, *, existing=True, health="healthy", wrong_probe=False):
    v = default_validator(tmp_path / "material", monkeypatch, status=health,
                          actual_check={**IMAGE_CHECK, "Test": ["CMD", "/wrong"]} if wrong_probe else IMAGE_CHECK)
    op, attempt = str(uuid4()), str(uuid4())
    parent, bp, ap = (tmp_path / x for x in (op + ".json", "binding.json", "approval.json"))
    atomic_write(bp, b"{}")
    rows = data_rows()
    baseline = {"data_objects": {r:NativeSchemaTransition.identity(row) for r,row in rows.items()},
                "data_lifetimes": {r:NativeSchemaTransition._stop_state(row) for r,row in rows.items()}}
    spec = {"target": {"root": str(v.adapter.root), "image_id": "sha256:" + "c" * 64}}
    plan = OperationPlan(op, "deploy", "synthetic", "synthetic", "target", version_root=str(v.adapter.root),
                         source_commit="a" * 40, services=("api",), metadata={"schema_transition": spec})
    ei, ui = {"operation_id": op, "target": spec["target"]}, {"target": spec["target"], "services": ["api"]}
    ctx = {"status": "UNKNOWN", "schema_phase": "TARGET_VALIDATED", "detail": "SCHEMA_CONTROL_NATIVE_RECEIPT_INVALID",
           "plan": plan.as_dict(), "admission_before": True, "schema_data_baseline": baseline,
           "schema_backup": {}, "schema_migration_receipt": {}, "schema_effects": {
               "enable": {"state": "ISSUED", "intent": ei}, "target-up": {"state": "CONFIRMED", "intent": ui},
               "backup": {"state": "CONFIRMED", "receipt": {}}, "migration": {"state": "CONFIRMED", "receipt": {}},
               "stop-writers": {"state": "CONFIRMED"}}}
    atomic_write(parent, canonical_bytes(ctx))
    snapshot = tmp_path / "original.json"
    atomic_write(snapshot, parent.read_bytes())
    script = Path(__file__).parents[2] / "deploy/p2-003/scripts/proxmox-refresh-control.sh"
    bound = {"controller_root": str(Path(__file__).parents[2]), "native_script_sha256": sha256(script.read_bytes()),
             "native_invocation_id": attempt, "action": "enable", "controller_source": "b" * 40,
             "material_root": plan.version_root, "material_source": plan.source_commit,
             "operation_id": op, "plan_sha256": sha256(canonical_bytes(plan.as_dict()))}
    a = {"version": 1, "approved_by": "PM", "contract": "C2_ISSUED_ENABLE_FORWARD_ONCE_V1", "operation_id": op,
         "attempt_id": attempt, "controller_source": bound["controller_source"], "plan_sha256": bound["plan_sha256"],
         "enable_intent_sha256": sha256(canonical_bytes(ei)), "up_intent_sha256": sha256(canonical_bytes(ui)),
         "original_capture_missing": True, "data_baseline": baseline, "native_controller_binding": str(bp),
         "native_controller_binding_sha256": sha256(bp.read_bytes()), "original_unknown_journal": str(snapshot),
         "original_unknown_journal_sha256": sha256(snapshot.read_bytes())}
    atomic_write(ap, canonical_bytes(a))
    directory = tmp_path / op / "schema-transition/enable-forward" / attempt
    directory.mkdir(mode=0o700, parents=True)
    claim = {"approval_sha256": sha256(ap.read_bytes()), "operation_id": op, "attempt_id": attempt,
             "plan_sha256": a["plan_sha256"], "original_enable_intent": ei,
             "original_unknown_sha256": a["original_unknown_journal_sha256"], "original_capture_missing": True,
             "native_binding_sha256": a["native_controller_binding_sha256"]}
    if existing:
        for path, value in [(directory.parent / "single-attempt.json", claim), (directory / "intent.json", claim),
                            (directory / "approval-consumed.json", {"attempt_id": attempt, "approval_sha256": sha256(ap.read_bytes())})]:
            atomic_write(path, canonical_bytes(value))
    outer = tmp_path / op / "native-control-captures" / attempt
    outer.mkdir(mode=0o700, parents=True)
    stdout = b"RESULT: PASS\nCODE: ENABLE_CONFIRMED\n"
    atomic_write(outer / "stdout.private", stdout); atomic_write(outer / "stderr.private", b"")
    atomic_write(outer / "intent.json", canonical_bytes({"action": "enable", "parent_journal": str(parent),
        "parent_sha256": a["original_unknown_journal_sha256"], "actual_script": str(script),
        "actual_script_sha256": bound["native_script_sha256"], "native_controller_binding": str(bp)}))
    atomic_write(outer / "outcome.json", canonical_bytes({"status": "PASS", "code": "ENABLE_CONFIRMED", "exit": 0,
        "timeout": False, "parent_journal": str(parent), "stdout_sha256": sha256(stdout), "stderr_sha256": sha256(b"")}))
    native_root = tmp_path / "native"
    cap = native_root / attempt; cap.mkdir(mode=0o700, parents=True)
    result = {"contract": "C2_NATIVE_CAPTURE_CHAIN_V1", "actual_script_path": str(script),
        "actual_script_sha256": bound["native_script_sha256"], "binding_path": str(bp), "binding_sha256": sha256(bp.read_bytes()),
        "controller_source": bound["controller_source"], "operation_id": op, "plan_sha256": a["plan_sha256"],
        "parent_journal": str(parent), "parent_sha256": a["original_unknown_journal_sha256"], "material_root": plan.version_root,
        "source_commit": plan.source_commit, "native_invocation_id": attempt, "action": "enable", "result": "PASS",
        "code": "ENABLE_CONFIRMED", "fence_state": "CONFIRMED_TRUE", "control_code": "CONTROL_CHANGED", "children": []}
    for index, phase in enumerate(("PREFLIGHT", "APPLY"), 1):
        raw = b"RESULT: PASS\nCODE: " + (b"ACTIVATION_PREFLIGHT_OK" if phase == "PREFLIGHT" else b"CONTROL_CHANGED")
        raw += b"\nFENCE_STATE: " + (b"CONFIRMED_FALSE" if phase == "PREFLIGHT" else b"CONFIRMED_TRUE") + b"\nDRAIN_STATE: NOT_ATTEMPTED\n"
        intent = {"action": "enable", "native_invocation_id": attempt, "source_commit": plan.source_commit,
                  "material_root": plan.version_root, "parent_journal": str(parent), "plan_sha256": a["plan_sha256"],
                  "high_lock_path": "/run/lock/remote-ops-v2-operations.lock", "control_lock_path": "/run/lock/remote-ops-p2-003-proxmox-refresh-control.lock",
                  "control_fd": 9, "parent_fd": 7, "phase": phase, "protocol_kind": "inspect" if index == 1 else "apply",
                  "protocol_mode": "preflight" if index == 1 else "", "argv": producer_admin_argv(v.adapter.root,
                  plan.project, attempt, spec["target"]["image_id"], phase,
                  cap)}
        execution = {"exit": 0, "timeout": False, "stdout": str(cap / f"out.{index}"), "stderr": str(cap / f"out.{index}.stderr"),
                     "stdout_sha256": sha256(raw), "stderr_sha256": sha256(b"orphan warning\n")}
        files = {}
        for key, suffix, payload in [("stdout", "", raw), ("stderr", ".stderr", b"orphan warning\n"),
                ("intent", ".intent.json", canonical_bytes(intent)), ("result", ".result.json", canonical_bytes(execution))]:
            name = f"out.{index}" + suffix; atomic_write(cap / name, payload)
            files[key] = {"name": name, "bytes": len(payload), "sha256": sha256(payload)}
        result["children"].append({"sequence": index, "files": files})
    atomic_write(cap / "native-return.json", canonical_bytes(result))
    calls = []
    n = NS(directory=directory.parents[1], spec=spec, read_backup=lambda: {}, confirm_migration=lambda: {},
           forward_enable_no_commit=lambda a: {}, assert_objects=lambda b: None, confirm_target_roles=lambda before: {})
    v.adapter.observe = lambda: ControlObservation(True, True, "RUNNING", True, False)
    engine = NS(adapter=v.adapter, _journal_path=lambda op: parent, _write_journal=lambda ctx: None,
                _control_call=lambda *a: calls.append(a), control_lock_path=tmp_path / "low")
    high = NS(control=lambda path: nullcontext(), assert_valid=lambda: None)
    import runtime_release.source_material as sm
    import runtime_release.schema_transition as st
    redirect = lambda value: native_root if str(value) == "/var/lib/remote-ops/native-control-captures" else Path(value)
    monkeypatch.setattr(sm, "verify_native_controller_binding", lambda *a, **k: bound)
    monkeypatch.setattr(sm, "Path", redirect); monkeypatch.setattr(st, "Path", redirect)
    return NS(run=lambda: SchemaTransition(engine).forward_enable(ctx, high, n, plan, ap), ctx=ctx, cap=cap,
              result=result, link=directory / "linked-success.json", claim=directory.parent / "single-attempt.json", calls=calls)


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("bad", ["missing", "starting", "unhealthy", "probe"])
def test_nf1_real_after_rejects_before_claim_or_link(tmp_path, monkeypatch, existing, bad):
    c = forward_case(tmp_path, monkeypatch, existing=existing, health=None if bad == "missing" else bad if bad != "probe" else "healthy", wrong_probe=bad == "probe")
    with pytest.raises(ReleaseError, match="DEPLOY_HEALTHCHECK_UNVERIFIED"): c.run()
    assert c.calls == [] and not c.link.exists() and c.claim.exists() is existing
    assert c.ctx["schema_effects"]["enable"]["state"] == "ISSUED"


@pytest.mark.parametrize("bad", [None, "missing_child", "script", "script_sha", "binding", "raw", "phase", "timeout", "nonzero", "duplicate"])
def test_nf3_actual_linked_consumer_closes_native_chain(tmp_path, monkeypatch, bad):
    c = forward_case(tmp_path, monkeypatch)
    if bad == "missing_child": (c.cap / "out.1.intent.json").unlink()
    if bad in {"script", "script_sha", "binding"}:
        key = {"script": "actual_script_path", "script_sha": "actual_script_sha256", "binding": "binding_sha256"}[bad]
        c.result[key] = "unapproved"
    if bad == "raw": atomic_write(c.cap / "out.2", b"changed")
    if bad in {"phase", "timeout", "nonzero", "duplicate"}:
        kind, name = ("intent", "out.2.intent.json") if bad == "phase" else ("stdout", "out.2") if bad == "duplicate" else ("result", "out.2.result.json")
        path = c.cap / name
        if bad == "duplicate": payload = path.read_bytes() + b"RESULT: PASS\n"
        else:
            value = json.loads(path.read_bytes()); value.update({"phase": "PREFLIGHT"} if bad == "phase" else {"timeout": True} if bad == "timeout" else {"exit": 1}); payload = canonical_bytes(value)
        atomic_write(path, payload)
        c.result["children"][1]["files"][kind].update(bytes=len(payload), sha256=sha256(payload))
        if bad == "duplicate":
            path = c.cap / "out.2.result.json"; value=json.loads(path.read_bytes()); value["stdout_sha256"]=sha256(payload); data=canonical_bytes(value); atomic_write(path,data)
            c.result["children"][1]["files"]["result"].update(bytes=len(data),sha256=sha256(data))
    atomic_write(c.cap / "native-return.json", canonical_bytes(c.result))
    if bad:
        with pytest.raises(ReleaseError, match="ENABLE_FORWARD_NATIVE_UNCONFIRMED"): c.run()
        assert not c.link.exists() and c.ctx["schema_effects"]["enable"]["state"] == "ISSUED"
    else:
        assert c.run()["native_child_count"] == 2 and c.link.exists()
        assert c.ctx["schema_effects"]["enable"]["state"] == "CONFIRMED"
    assert c.calls == []


def test_nf1_same_claim_confirms_only_after_real_health_recovers(tmp_path, monkeypatch):
    c = forward_case(tmp_path, monkeypatch, health="unhealthy")
    original = c.claim.read_bytes()
    with pytest.raises(ReleaseError, match="DEPLOY_HEALTHCHECK_UNVERIFIED"): c.run()
    default_validator(tmp_path / "material", monkeypatch, status="healthy")
    assert c.run()["status"] == "PASS" and c.claim.read_bytes() == original and c.calls == []


@pytest.mark.parametrize("phase", ["PREFLIGHT", "APPLY"])
@pytest.mark.parametrize("bad", [None, "printf", "docker", "project", "root", "envfile", "compose", "service",
    "entrypoint", "python", "module", "endpoint", "command", "mode_reason", "env_action", "env_reason",
    "operation", "invocation", "source", "phase", "duplicate_env", "positional_env", "extra_env", "request", "image", "previous", "proof"])
def test_nf3_argv_actual_forward_rejects_wrong_command_or_scope(tmp_path, monkeypatch, phase, bad):
    c = forward_case(tmp_path, monkeypatch)
    index = 0 if phase == "PREFLIGHT" else 1
    path = c.cap / f"out.{index + 1}.intent.json"
    intent = json.loads(path.read_bytes()); argv = intent["argv"]
    positions = {"docker": 0, "project": 3, "root": 5, "envfile": 7, "compose": 9}
    named = {"service": "admin-cli", "entrypoint": "/usr/local/bin/remote-ops-runtime-env", "python": "python",
             "module": "app.cli", "endpoint": "proxmox-refresh-control"}
    env = {"env_action": "ACTION", "env_reason": "REASON", "operation": "OPERATION_ID", "invocation": "INVOCATION_ID",
           "source": "SOURCE_COMMIT", "phase": "PHASE", "request": "REQUEST_HASH", "image": "API_IMAGE_DIGEST", "previous": "PREFLIGHT_WORKER_ID"}
    if bad == "printf":
        argv = ["/usr/bin/printf"] + [x for x in argv if x.startswith(tuple("REMOTE_OPS_CONTROL_" + key + "=" for key in ("PHASE", "INVOCATION_ID", "SOURCE_COMMIT")))]
    elif bad in positions: argv[positions[bad]] = "/usr/bin/docker" if bad == "docker" else "foreign"
    elif bad in named: argv[argv.index(named[bad])] = "foreign"
    elif bad == "command": argv[-3] = "disable"
    elif bad == "mode_reason": argv[-1] = "drain" if phase == "PREFLIGHT" else "EMERGENCY_DISABLE"
    elif bad in env:
        key = "REMOTE_OPS_CONTROL_" + env[bad] + "="
        at = next(i for i,x in enumerate(argv) if x.startswith(key)); argv[at] = key + "foreign"
    elif bad == "duplicate_env": argv[24:24] = ["-e", argv[25]]
    elif bad == "positional_env": del argv[24]
    elif bad == "extra_env": argv[24:24] = ["-e", "UNAUTHORIZED=1"]
    elif bad == "proof":
        at = argv.index("--volume") + 1; argv[at] = argv[at].replace("proof.", "unapproved.")
    intent["argv"] = argv
    data = canonical_bytes(intent); atomic_write(path, data)
    c.result["children"][index]["files"]["intent"].update(bytes=len(data), sha256=sha256(data))
    atomic_write(c.cap / "native-return.json", canonical_bytes(c.result))
    if bad is None:
        assert c.run()["status"] == "PASS" and c.link.exists()
    else:
        with pytest.raises(ReleaseError, match="ENABLE_FORWARD_NATIVE_UNCONFIRMED"): c.run()
        assert not c.link.exists() and c.ctx["schema_effects"]["enable"]["state"] == "ISSUED"
    assert c.calls == []


@pytest.mark.parametrize("extra", ["pyc", "module"])
def test_nf2_actual_shell_rejects_extra_code_before_helper_marker(tmp_path, extra):
    manifest_path = os.environ.get("C2_NATIVE_TEST_MANIFEST")
    if not manifest_path:
        pytest.skip("requires immutable full source snapshot manifest")
    source = Path(__file__).parents[2]
    controller = tmp_path / "controller"
    files = []
    for item in json.loads(Path(manifest_path).read_bytes())["files"]:
        name = Path(item["path"]).relative_to(source.name)
        path = controller / name; path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        shutil.copyfile(source / name, path); path.chmod(0o755 if (source / name).stat().st_mode & 0o111 else 0o644)
        data=path.read_bytes()
        import hashlib
        files.append({"path": name.as_posix(), "bytes": len(data), "sha256": sha256(data),
                      "git_blob": hashlib.sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest(),
                      "mode": "100755" if path.stat().st_mode & 0o111 else "100644"})
    mp = tmp_path / "manifest.json"; atomic_write(mp, canonical_bytes({"source": "a"*40, "files": files}))
    script = controller / "deploy/p2-003/scripts/proxmox-refresh-control.sh"
    bp = tmp_path / "binding.json"
    atomic_write(bp, canonical_bytes({"version": 1, "approved_by": "PM", "contract": "C2_NATIVE_CONTROLLER_MATERIAL_V1",
        "controller_root": str(controller), "controller_source": "a"*40, "controller_manifest": str(mp),
        "controller_manifest_sha256": sha256(mp.read_bytes()), "native_script_sha256": sha256(script.read_bytes())}))
    helper = controller / "tools/runtime_release/source_material.py"
    original = helper.read_bytes(); marker = tmp_path / "UNVERIFIED_HELPER_EXECUTED"
    program = f"from pathlib import Path\nPath({str(marker)!r}).write_text('executed')\n"
    if extra == "pyc":
        cache = Path(importlib.util.cache_from_source(str(helper))); cache.parent.mkdir(mode=0o700)
        header = importlib.util.MAGIC_NUMBER + struct.pack("<III", 0, int(helper.stat().st_mtime) & 0xffffffff, len(original))
        cache.write_bytes(header + marshal.dumps(compile(program, str(helper), "exec")))
    else:
        (controller / "tools/runtime_release/unregistered.py").write_text(program)
    result = subprocess.run([str(script), "--controller-binding", str(bp), "status"], capture_output=True, timeout=15)
    assert result.returncode != 0 and b"CODE: CONTROL_PRECONDITION_CHANGED" in result.stdout
    assert not marker.exists() and helper.read_bytes() == original
