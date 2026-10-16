"""Exact OS-denial continuation consumers, using the retained real-kernel fixture."""
import importlib.util
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
from runtime_release.core import canonical_bytes, read_private_json, sha256


@pytest.fixture
def denied_case(tmp_path):
    location = os.environ.get("EXEC_DENIED_FIXTURE_ROOT")
    if os.name != "posix" or not location:
        pytest.skip("requires isolated real PermissionError capture and complete Git-mode source trees")
    root = Path(location)
    spec = importlib.util.spec_from_file_location("exec_fixture", root / "fixture_factory.py")
    factory = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(factory)
    case = factory.copy_denied_case(tmp_path)
    return factory, case


@pytest.mark.parametrize("bad", ["timeout", "generic_oserror", "nonempty_raw", "raw_drift", "script",
    "interpreter", "host_runtime", "native_directory", "reserved_directory", "existing_lost_return",
    "second_continuation", "attempt_uuid", "operation_uuid", "running_original", "terminal_success",
    "install_proof", "journal_drift", "forward_approval", "claim_drift"])
def test_exec_denial_rejects_unproven_or_repeated_entry(denied_case, monkeypatch, bad):
    factory, c = denied_case
    approval = read_private_json(c.approval)
    outcome = read_private_json(c.capture / "outcome.json")
    intent = read_private_json(c.capture / "intent.json")
    def rewrite(path, value):
        path.write_bytes(canonical_bytes(value))
    if bad in {"timeout", "generic_oserror"}:
        outcome["exception"] = "TimeoutExpired" if bad == "timeout" else "OSError"
        outcome["timeout"] = bad == "timeout"
        rewrite(c.capture / "outcome.json", outcome)
        approval["original_files"]["denied_outcome"] = sha256((c.capture / "outcome.json").read_bytes())
    if bad in {"raw_drift", "nonempty_raw"}:
        (c.capture / "stdout.private").write_bytes(b"not-empty")
        if bad == "nonempty_raw":
            approval["original_files"]["denied_stdout"] = sha256(b"not-empty")
            outcome["stdout_sha256"] = sha256(b"not-empty")
            rewrite(c.capture / "outcome.json", outcome)
            approval["original_files"]["denied_outcome"] = sha256((c.capture / "outcome.json").read_bytes())
    if bad == "script":
        intent["actual_script"] = "/unapproved/native.sh"; intent["argv"][0] = intent["actual_script"]
        rewrite(c.capture / "intent.json", intent)
        approval["original_files"]["denied_intent"] = sha256((c.capture / "intent.json").read_bytes())
    if bad == "interpreter": approval["execution_identity"]["interpreter"]["path"] = "/usr/bin/sh"
    if bad == "host_runtime": approval["execution_identity"]["host_runtime"]["sha256"] = "0" * 64
    if bad == "attempt_uuid": approval["attempt_id"] = "00000000-0000-4000-8000-000000000001"
    if bad == "operation_uuid": approval["operation_id"] = "00000000-0000-4000-8000-000000000002"
    if bad in {"running_original", "terminal_success", "install_proof"}:
        key = {"running_original": "denied_invocation", "terminal_success": "denied_output", "install_proof": "native_installation"}[bad]
        path = Path(approval[key]["path"]); value = read_private_json(path)
        value.update({"pid": os.getpid()} if bad == "running_original" else {"status": "PASS"} if bad == "terminal_success" else {"full_hash_mode_owner_nlink_exact_files_dirs": False})
        rewrite(path, value); approval[key]["sha256"] = sha256(path.read_bytes())
    if bad == "journal_drift":
        value = read_private_json(c.parent); value["detail"] = "OTHER_UNKNOWN"; rewrite(c.parent, value)
    if bad == "forward_approval": approval["forward_approval_sha256"] = "0" * 64
    if bad == "claim_drift":
        value = read_private_json(c.claim); value["different_attempt"] = True; rewrite(c.claim, value)
        approval["original_files"]["claim"] = sha256(c.claim.read_bytes())
    rewrite(c.approval, approval)
    extra = c.capture / "exec-continuation"
    if bad == "reserved_directory": extra.mkdir(mode=0o700)
    if bad in {"existing_lost_return", "second_continuation"}:
        factory.reserve_execution(c)
        if bad == "second_continuation":
            approval["extra_authorization"] = "cannot replace a consumed intent"
            rewrite(c.approval, approval)
    if bad == "native_directory":
        import runtime_release.schema_transition as module
        original = module.os.path.lexists
        native = "/var/lib/remote-ops/native-control-captures/" + c.attempt
        monkeypatch.setattr(module.os.path, "lexists", lambda p: True if str(p) == native else original(p))
    preserved = {str(p):p.read_bytes() for p in [c.claim, c.capture / "intent.json", c.capture / "outcome.json"]}
    calls = factory.native_calls()
    result = factory.invoke_cli(c)
    assert result["status"] in {"UNKNOWN", "FAIL"}
    expected = {
        "timeout": "EXEC_CONTINUATION_NOT_EXACT_OS_DENIAL", "generic_oserror": "EXEC_CONTINUATION_NOT_EXACT_OS_DENIAL",
        "nonempty_raw": "EXEC_CONTINUATION_NOT_EXACT_OS_DENIAL", "raw_drift": "EXEC_CONTINUATION_ORIGINAL_CHANGED",
        "script": "EXEC_CONTINUATION_NOT_EXACT_OS_DENIAL", "interpreter": "EXEC_CONTINUATION_EXECUTOR_CHANGED",
        "host_runtime": "EXEC_CONTINUATION_EXECUTOR_CHANGED", "native_directory": "EXEC_CONTINUATION_ALREADY_ENTERED_OR_RESERVED",
        "reserved_directory": "EXEC_CONTINUATION_ALREADY_ENTERED_OR_RESERVED", "existing_lost_return": "SCHEMA_TRANSITION_UNVERIFIED",
        "second_continuation": "EXEC_CONTINUATION_INTENT_CHANGED", "attempt_uuid": "EXEC_CONTINUATION_APPROVAL_INVALID",
        "operation_uuid": "EXEC_CONTINUATION_APPROVAL_INVALID", "running_original": "EXEC_CONTINUATION_ORIGINAL_PROCESS_UNPROVEN",
        "terminal_success": "EXEC_CONTINUATION_ORIGINAL_PROCESS_UNPROVEN", "install_proof": "EXEC_CONTINUATION_ORIGINAL_PROCESS_UNPROVEN",
        "journal_drift": "EXEC_CONTINUATION_JOURNAL_CHANGED", "forward_approval": "EXEC_CONTINUATION_APPROVAL_INVALID",
        "claim_drift": "ENABLE_FORWARD_ANOTHER_ATTEMPT_FORBIDDEN",
    }
    assert read_private_json(c.parent)["detail"] == expected[bad]
    assert factory.native_calls() == calls
    assert not c.link.exists()
    assert read_private_json(c.parent)["schema_effects"]["enable"]["state"] == "ISSUED"
    assert all(Path(p).read_bytes() == raw for p,raw in preserved.items())


def test_fixed_bash_rejects_arbitrary_path_without_changing_material_entry(tmp_path):
    from runtime_release.source_material import trusted_system_bash
    from runtime_release.operations import SubprocessActionAdapter
    from runtime_release.locks import HighMutex
    from runtime_release.core import atomic_write
    from uuid import uuid4
    if os.name != "posix": pytest.skip("fixed Linux interpreter identity")
    result = trusted_system_bash()
    assert result["path"] == "/usr/bin/bash" and result["identity"]["uid"] == 0
    script = tmp_path / "material-native.sh"
    script.write_text("#!/bin/sh\nprintf 'RESULT: PASS\\nCODE: ENABLE_CONFIRMED\\n'\n")
    script.chmod(0o755)
    journal = tmp_path / (str(uuid4()) + ".json")
    atomic_write(journal, canonical_bytes({"plan": {}}))
    adapter = SubprocessActionAdapter(root=tmp_path, project="synthetic", control_script=script)
    with HighMutex(tmp_path / "high.lock") as high:
        assert adapter.enable(reason="ACTIVATION_BEGIN", parent_lock=high, journal_path=journal).status == "PASS"
    assert adapter.last_argv[0] == str(script) and script.stat().st_mode & 0o777 == 0o755
