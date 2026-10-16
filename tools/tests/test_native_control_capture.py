"""Raw native control outcomes survive strict protocol/sink rejection."""

import json
import ast
import re
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
from runtime_release.core import atomic_write, canonical_bytes
from runtime_release.locks import HighMutex
from runtime_release.operations import SubprocessActionAdapter

pytestmark = pytest.mark.skipif(os.name != "posix", reason="native executable/FD/capture")


@pytest.mark.parametrize("kind", ["pass_stderr", "unknown", "duplicate", "illegal_code", "nonzero", "timeout", "binary", "sink_error"])
def test_native_capture_is_durable_before_sink_and_strict_stdout(tmp_path, monkeypatch, kind):
    root = tmp_path / "controller"
    root.mkdir()
    op = str(uuid4())
    journal = root / (op + ".json")
    atomic_write(journal, canonical_bytes({"operation_id": op, "kind": "deploy", "plan": {}}))
    script = root / "native.sh"
    protocol = "RESULT: PASS\nCODE: ENABLE_CONFIRMED\nCONTROL_CODE: CONTROL_CHANGED\nFENCE_STATE: CONFIRMED_TRUE\nDRAIN_STATE: NOT_ATTEMPTED\nRESIDUAL_PRESENT: false\n"
    if kind == "unknown":
        protocol += "UNRECOGNIZED: true\n"
    if kind == "duplicate":
        protocol += "RESULT: PASS\n"
    if kind == "illegal_code":
        protocol = protocol.replace("ENABLE_CONFIRMED", "UNKNOWN_NOT_ALLOWED")
    script.write_text("#!/bin/sh\nprintf '%s' '" + protocol + "'\nprintf 'compose orphan warning\\n' >&2\nexit " + ("1" if kind == "nonzero" else "0") + "\n")
    script.chmod(0o755)
    adapter = SubprocessActionAdapter(root=root, project="synthetic", control_script=script)
    capture_id = str(uuid4())
    adapter.native_capture_id = capture_id
    capture = root / op / "native-control-captures" / capture_id
    sinks = []
    def sink(*args):
        assert (capture / "outcome.json").exists()
        assert (capture / "stdout.private").read_text() == protocol
        assert "orphan" in (capture / "stderr.private").read_text()
        sinks.append(args)
        if kind == "sink_error":
            raise RuntimeError("SYNTHETIC_SINK_REJECTED")
    adapter.control_receipt_sink = sink
    if kind == "timeout":
        def expired(*args, **kwargs):
            raise subprocess.TimeoutExpired(args[0], 240, output=b"partial", stderr=b"private diagnostic")
        monkeypatch.setattr(subprocess, "run", expired)
    if kind == "binary":
        monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a[0], 0, b"\xff", b"\xfe"))
    with HighMutex(root / "high.lock") as high:
        if kind == "sink_error":
            with pytest.raises(RuntimeError, match="SYNTHETIC_SINK_REJECTED"):
                adapter.enable(reason="ACTIVATION_BEGIN", parent_lock=high, journal_path=journal)
        else:
            result = adapter.enable(reason="ACTIVATION_BEGIN", parent_lock=high, journal_path=journal)
    saved = json.loads((capture / "outcome.json").read_text())
    assert saved["status"] == ("PASS" if kind == "sink_error" else result.status)
    from runtime_release.core import sha256
    assert saved["stdout_sha256"] == sha256((capture / "stdout.private").read_bytes())
    assert saved["stderr_sha256"] == sha256((capture / "stderr.private").read_bytes())
    assert all((capture / name).stat().st_mode & 0o777 == 0o600 for name in ["intent.json", "outcome.json", "stdout.private", "stderr.private"])
    if kind in {"pass_stderr", "sink_error"}:
        assert saved["status"] == "PASS" and len(sinks) == 1
    else:
        assert result.status != "PASS" and sinks == []
    if kind == "timeout":
        assert saved["timeout"] is True and (capture / "stdout.private").read_bytes() == b"partial"
    if kind == "binary":
        assert (capture / "stdout.private").read_bytes() == b"\xff"
        assert (capture / "stderr.private").read_bytes() == b"\xfe"


@pytest.mark.parametrize("extra", ["UNRECOGNIZED: true\n", "RESULT: PASS\n", "compose non-protocol text\n", "CODE: UNKNOWN_CODE\n"])
def test_exact_native_stdout_parser_rejects_extra_lines(tmp_path, extra):
    raw = (Path(__file__).parents[2] / "deploy/p2-003/scripts/proxmox-refresh-control.sh").read_text()
    embedded = raw.split("<<'PY'\n")[-1].rsplit("\nPY", 1)[0]
    node = next(n for n in ast.parse(embedded).body if isinstance(n, ast.FunctionDef) and n.name == "parse_cli")
    scope = {"Path": Path, "re": re}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])), "exact-native-parser", "exec"), scope)
    output = tmp_path / "stdout.private"
    output.write_text("RESULT: PASS\nCODE: CONTROL_SCHEMA_OK\nFENCE_STATE: UNKNOWN\nDRAIN_STATE: NOT_ATTEMPTED\n" + extra)
    with pytest.raises(RuntimeError, match="CONTROL_STATE_UNAVAILABLE"):
        scope["parse_cli"](output, kind="inspect", mode="schema")
