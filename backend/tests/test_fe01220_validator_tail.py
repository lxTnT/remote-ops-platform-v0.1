"""Capture the real validator tail with all Docker/network actions intercepted."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import test_fe01220_linux_entrypoints as fixture
from fixtures.fe01220_isolated.docker_adapter import DENIED_EXIT, PLAN_SCHEMA, resolve_response
from test_fe01220_rollback_plan import packages

RESPONDER = """
import json,sys
from pathlib import Path
capture=Path(sys.argv[1]); sys.path.insert(0,sys.argv[2])
from fixtures.fe01220_isolated.docker_adapter import resolve_response
kind=sys.argv[3]; argv=sys.argv[4:]
if kind != "docker":
    with (capture/"events.jsonl").open("a",encoding="utf-8") as f:
        f.write(json.dumps({"kind":kind,"argv":argv})+"\\n")
    raise SystemExit(0)
plan=json.loads((capture/"plan.json").read_bytes())
state=json.loads((capture/"state.json").read_bytes())
response=resolve_response(plan,argv,state["index"])
with (capture/"trace.jsonl").open("a",encoding="utf-8") as f:
    f.write(json.dumps({"index":state["index"],"argv":argv,"response":response})+"\\n")
if not response["denied"]:
    state["index"]+=1
    (capture/"state.json").write_text(json.dumps(state),encoding="utf-8")
sys.stdout.write(response["stdout"]); sys.stderr.write(response["stderr"])
raise SystemExit(response["exit_code"])
"""


def function(source, name):
    match = re.search(r"(?m)^" + re.escape(name) + r"\(\) \{\n.*?^\}", source, re.S)
    assert match is not None
    return match.group()


def capture(tmp_path, plan, package_root):
    source_path = fixture.ROOT / "deploy/p2-003/scripts/ubuntu-validate.sh"
    source = source_path.read_text(encoding="utf-8")
    start = source.index("\n# The API and revoke worker")
    tail = source[start:]
    compose = re.search(r"(?m)^COMPOSE=\(docker compose[^)]*\)", source).group()
    # Match the Linux argv representation while using local metadata files.
    old, new = str(package_root), package_root.as_posix()
    for step in plan:
        step["argv"] = [
            arg.replace(old, new).replace("\\", "/")
            if isinstance(arg, str) and arg.startswith(old)
            else arg
            for arg in step["argv"]
        ]
    ids = {
        s["argv"][-1]: s["stdout"].strip()
        for s in plan
        if s["argv"][:1] == ["compose"] and s["argv"][-3:-1] == ["ps", "-aq"]
    }
    group_add = [
        i
        for i, s in enumerate(plan)
        if s["argv"] == ["inspect", "-f", "{{json .HostConfig.GroupAdd}}", ids["guacamole"]]
    ][-1]
    cursor = group_add + 1
    (tmp_path / "plan.json").write_text(
        json.dumps({"schema": PLAN_SCHEMA, "steps": plan}), encoding="utf-8"
    )
    (tmp_path / "state.json").write_text(json.dumps({"index": cursor}), encoding="utf-8")
    responder = tmp_path / "respond.py"
    responder.write_text(RESPONDER, encoding="utf-8")
    shell = (
        'set -euo pipefail; PYTHON="$1"; RESPONDER="$2"; CAPTURE="$3"; FIXTURE="$4"; '
        'ROOT_DIR="$5"; guacd_id="$6"; guacamole_id="$7"; sync_worker_id="$8"; '
        "project_name=remote-ops-p2-003; transfer_gid=1000; frontend_enabled=0; "
        'fail() { printf "%s\\n" "$*" >&2; exit 95; }; '
        'docker() { "$PYTHON" "$RESPONDER" "$CAPTURE" "$FIXTURE" docker "$@"; }; '
        'curl() { "$PYTHON" "$RESPONDER" "$CAPTURE" "$FIXTURE" curl "$@"; }; '
        'ss() { "$PYTHON" "$RESPONDER" "$CAPTURE" "$FIXTURE" ss "$@"; '
        'printf "%s\\n" "LISTEN 0 0 127.0.0.1:8010 *:*" '
        '"LISTEN 0 0 127.0.0.1:8090 *:*" "LISTEN 0 0 127.0.0.1:8180 *:*"; }; '
        'bash() { "$PYTHON" "$RESPONDER" "$CAPTURE" "$FIXTURE" egress "$@"; }; '
        'env_value() { awk -F= -v key="$1" '
        '\'$1 == key {sub(/^[^=]*=/, ""); print; exit}\' "$ROOT_DIR/.env"; }; '
        'resolve_path() { printf "%s/%s" "$ROOT_DIR" "$1"; }; '
        + compose
        + "\n"
        + function(source, "container_id")
        + "\n"
        + function(source, "assert_guacamole_transfer_access")
        + "\n"
        + tail
    )
    (tmp_path / "selected-tail.sh").write_text(shell, encoding="utf-8")
    bash = "bash" if os.name != "nt" else "C:/Program Files/Git/bin/bash.exe"
    result = subprocess.run(
        [
            bash,
            (tmp_path / "selected-tail.sh").as_posix(),
            Path(sys.executable).as_posix(),
            responder.as_posix(),
            tmp_path.as_posix(),
            (fixture.ROOT / "backend/tests").as_posix(),
            new,
            ids["guacd"],
            ids["guacamole"],
            ids["sync-worker"],
        ],
        cwd=package_root,
        capture_output=True,
        timeout=30,
        env={**os.environ, "MSYS2_ARG_CONV_EXCL": "*", "MSYS_NO_PATHCONV": "1"},
    )
    trace = [
        json.loads(line)
        for line in (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    events_path = tmp_path / "events.jsonl"
    events = (
        [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines()]
        if events_path.exists()
        else []
    )
    summary = {
        "source_sha256": hashlib.sha256(source_path.read_bytes()).hexdigest(),
        "exit": result.returncode,
        "start_index": cursor,
        "final_index": json.loads((tmp_path / "state.json").read_bytes())["index"],
        "docker_calls": len(trace),
        "non_docker_events": events,
        "all_docker_responses_synthetic": True,
        "real_health_or_permissions_tested": False,
    }
    (tmp_path / "capture-summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return result, trace, events, cursor


def tail_fixture_inputs(package_root):
    tree = ast.parse(Path(fixture.__file__).read_text(encoding="utf-8"))
    producer = next(
        n
        for n in tree.body
        if isinstance(n, ast.FunctionDef) and n.name == "_prepare_profile_b_package"
    )
    env = next(
        n.value
        for n in producer.body
        if isinstance(n, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "env_rows" for t in n.targets)
    )
    literals = {
        k.value: v.value
        for k, v in zip(env.keys, env.values, strict=True)
        if isinstance(k, ast.Constant) and isinstance(v, ast.Constant) and isinstance(v.value, str)
    }
    egress = {
        name: f"test-evidence/{name}-egress.txt" for name in ("ingress", "feishu", "rdp", "proxmox")
    }
    namespace = {"package_root": package_root, "_write_file": fixture._write_file}
    selected = [
        n
        for n in producer.body
        if (
            isinstance(n, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "egress" for t in n.targets)
        )
        or (
            isinstance(n, ast.AnnAssign)
            and isinstance(n.target, ast.Name)
            and n.target.id == "egress_paths"
        )
        or (
            isinstance(n, ast.For)
            and isinstance(n.target, ast.Name)
            and n.target.id == "name"
            and any(isinstance(x, ast.Name) and x.id == "egress_paths" for x in ast.walk(n))
        )
    ]
    exec(
        compile(ast.Module(body=selected, type_ignores=[]), "original-egress-producer", "exec"),
        namespace,
    )
    assert namespace["egress_paths"] == egress
    for k, v in zip(env.keys, env.values, strict=True):
        if isinstance(k, ast.Constant) and k.value.startswith("P2_003_"):
            literals[k.value] = eval(
                compile(ast.Expression(v), "original-egress-env", "eval"), namespace
            )
    for key in ("API_TLS_CA_FILE", "GATEWAY_TLS_CA_FILE"):
        fixture._write_file(
            package_root / literals[key], b"synthetic unread certificate; curl intercepted\n", 0o600
        )
    with (package_root / ".env").open("a", encoding="utf-8") as f:
        for key in (
            "API_BIND_PORT",
            "GATEWAY_BIND_PORT",
            "GUACAMOLE_BIND_PORT",
            "API_TLS_CA_FILE",
            "GATEWAY_TLS_CA_FILE",
            *[k for k in literals if k.startswith("P2_003_")],
        ):
            f.write(f"{key}={literals[key]}\n")


def test_real_validator_tail_order_and_strict_response_consumption(tmp_path):
    root, _previous = packages(tmp_path)
    tail_fixture_inputs(root)
    plan = fixture._ubuntu_validate_docker_steps(root)
    result, trace, events, cursor = capture(tmp_path, plan, root)
    assert result.returncode == 0, result.stderr.decode()
    assert all(not row["response"]["denied"] for row in trace)
    assert trace[0]["argv"][:2] == ["inspect", "-f"]
    assert trace[-1]["index"] + 1 == len(plan)
    assert [e["kind"] for e in events] == [
        "ss",
        "ss",
        "ss",
        "curl",
        "curl",
        "egress",
        "egress",
        "egress",
        "egress",
    ]
    assert [e["argv"][-1] for e in events if e["kind"] == "egress"] == [
        "P2-003 ingress",
        "P2-003 Feishu egress",
        "P2-003 RDP egress",
        "P2-003 Proxmox egress",
    ]
    contract = {"schema": PLAN_SCHEMA, "steps": plan}
    getent = next(row["argv"] for row in trace if "getent" in row["argv"])
    for wrong in (getent, [*trace[0]["argv"], "--illegal"], ["exec", "UNKNOWN"]):
        rejected = resolve_response(contract, wrong, cursor)
        assert rejected["denied"] is True and rejected["exit_code"] == DENIED_EXIT
