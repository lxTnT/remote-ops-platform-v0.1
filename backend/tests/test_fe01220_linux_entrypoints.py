"""FE-012-20 R1 isolated Linux entrypoint assets.

L1-L3 and one L4 fail-first node use unchanged production Bash/Python
entrypoints and a strict Docker command adapter. L2 executes the actual
trusted-reader helper extracted from the frozen control wrapper. L3 is run in
its own disposable Profile A container because the deliberately retained
marker must survive until that container is destroyed. The broader L4 matrix
and full L5 remain HARNESS_BLOCKED; L5 needs a complete stateful response
matrix for ubuntu-validate and nested rollback.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import pytest
from fixtures.fe01220_isolated.docker_adapter import (
    DENIED_EXIT,
    PLAN_SCHEMA,
    redact_argv,
    resolve_response,
)
from fixtures.fe01220_isolated.guard import (
    FIXTURE_HASH_PATHS,
    FROZEN_SOURCE_SHA,
    IsolationContext,
    IsolationGuardError,
    load_authorized_profile,
    validate_proof_document,
    verify_proof_hashes,
)

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_ROOT = ROOT / "backend" / "tests" / "fixtures" / "fe01220_isolated"
SOURCE_MANIFEST = FIXTURE_ROOT / "source_sha256.json"
CONTROL_SOURCE_PATHS = (
    "deploy/p2-003/docker-compose.yml",
    "deploy/p2-003/scripts/proxmox-refresh-control.sh",
    "deploy/p2-003/scripts/ubuntu-deploy.sh",
    "deploy/p2-003/scripts/ubuntu-preflight.sh",
    "deploy/p2-003/scripts/fe012-21-contract-preflight.sh",
    "deploy/p2-003/scripts/runtime-env.sh",
)
CONTROL_IMAGE = "remote-ops/api:r1-isolated-test"
CONTROL_IMAGE_ID = "sha256:" + "a" * 64
DOCKER_PLAN_PATH = Path("/evidence/fe01220-r1-docker-plan.json")
DOCKER_TRACE_PATH = Path("/evidence/fe01220-r1-docker-trace.jsonl")
LOCK_PATH = Path("/run/lock/remote-ops-p2-003-proxmox-refresh-control.lock")
GATE_PATH = Path("/var/lib/remote-ops/proxmox-refresh-control/inflight.json")
UUID_PATTERN = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
HEX64_PATTERN = r"[0-9a-f]{64}"


def _example_proof(profile: str) -> dict[str, object]:
    container_id = "abcdef012345" + "0" * 52
    return {
        "schema": "fe01220-r1-isolation-proof-v1",
        "profile": profile,
        "run_id": "11111111-2222-4333-8444-555555555555",
        "container_id": container_id,
        "hostname": container_id[:12],
        "image_id": "sha256:" + "a" * 64,
        "image_digest": "sha256:" + "b" * 64,
        "source_commit": FROZEN_SOURCE_SHA,
        "source_hashes": {"deploy/p2-003/scripts/proxmox-refresh-control.sh": "c" * 64},
        "source_hash_manifest_sha256": "d" * 64,
        "fixture_hashes": {path: "e" * 64 for path in FIXTURE_HASH_PATHS},
        "observed_at_utc": "2026-09-21T00:00:00Z",
        "network_mode": "none" if profile == "A" else "isolated",
        "networks": ([] if profile == "A" else [{"id": "f" * 64, "internal": True}]),
        "published_ports": [],
        "mysql_refused_endpoint": (
            None if profile == "A" else {"host": "fe01220-refused", "port": 3306}
        ),
        "pid_mode": "private",
        "init_enabled": True,
        "privileged": False,
        "cap_add": [],
        "cap_drop": ["ALL"],
        "mounts": [
            {"source": "/tmp/source", "target": "/source", "read_only": True},
            {"source": "/tmp/proof", "target": "/proof", "read_only": True},
            {"source": "/tmp/evidence", "target": "/evidence", "read_only": False},
        ],
        "host_inspect_verified": True,
    }


def _integration_context(profile: str) -> IsolationContext:
    if os.getenv("FE01220_R1_OPT_IN") != "1":
        pytest.skip("isolated FE-012-20 R1 opt-in is disabled")
    if os.getenv("FE01220_R1_PROFILE") != profile:
        pytest.skip(f"this node requires isolated Profile {profile}")
    try:
        context = load_authorized_profile(profile)
        verify_proof_hashes(context, fixture_manifest=SOURCE_MANIFEST)
    except IsolationGuardError as error:
        pytest.fail(f"isolated execution guard: {error.code}")
    return context


def _manifest_files() -> dict[str, str]:
    try:
        document = json.loads(SOURCE_MANIFEST.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        pytest.fail("source hash manifest is unreadable")
    if (
        not isinstance(document, dict)
        or document.get("schema") != "fe01220-r1-source-hashes-v1"
        or document.get("source_commit") != FROZEN_SOURCE_SHA
        or not isinstance(document.get("files"), dict)
    ):
        pytest.fail("source hash manifest does not bind the frozen source")
    return document["files"]


def _assert_private_runtime_paths() -> None:
    for path in (Path("/run/lock"), Path("/var/lib")):
        try:
            info = os.lstat(path)
        except OSError:
            pytest.fail("HARNESS_BLOCKED: private runtime directory is missing")
        if (
            not stat.S_ISDIR(info.st_mode)
            or stat.S_ISLNK(info.st_mode)
            or info.st_uid != 0
            or info.st_mode & 0o022
            and not info.st_mode & stat.S_ISVTX
        ):
            pytest.fail("HARNESS_BLOCKED: private runtime directory has unsafe ownership or mode")
    if GATE_PATH.exists() or GATE_PATH.is_symlink():
        pytest.fail("HARNESS_BLOCKED: pre-existing control marker requires a fresh container")


def _prepare_private_gate_directory() -> None:
    for path, expected_mode in (
        (Path("/var/lib/remote-ops"), 0o755),
        (GATE_PATH.parent, 0o700),
    ):
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            path.mkdir(mode=expected_mode)
            info = os.lstat(path)
        except OSError:
            pytest.fail("HARNESS_BLOCKED: private marker directory cannot be inspected")
        if (
            not stat.S_ISDIR(info.st_mode)
            or stat.S_ISLNK(info.st_mode)
            or info.st_uid != 0
            or stat.S_IMODE(info.st_mode) != expected_mode
        ):
            pytest.fail(
                "HARNESS_BLOCKED: private marker directory has unexpected ownership or mode"
            )


def _require_docker_adapter(context: IsolationContext) -> None:
    files = context.proof.get("fixture_hashes")
    adapter_relative = "backend/tests/fixtures/fe01220_isolated/docker_adapter.py"
    expected = files.get(adapter_relative) if isinstance(files, dict) else None
    if not isinstance(expected, str) or not re.fullmatch(HEX64_PATTERN, expected):
        pytest.fail("HARNESS_BLOCKED: adapter hash is absent from the fixture manifest")
    adapter = Path("/usr/local/bin/docker")
    try:
        info = os.lstat(adapter)
        actual = hashlib.sha256(adapter.read_bytes()).hexdigest()
    except OSError:
        pytest.fail("HARNESS_BLOCKED: strict Docker adapter is not installed")
    if (
        not stat.S_ISREG(info.st_mode)
        or stat.S_ISLNK(info.st_mode)
        or not info.st_mode & stat.S_IXUSR
        or actual != expected
    ):
        pytest.fail("HARNESS_BLOCKED: installed Docker adapter differs from reviewed fixture")


def _secure_mkdir(path: Path, mode: int = 0o700) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=mode)
    os.chmod(path, mode)
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_uid != 0:
        pytest.fail("HARNESS_BLOCKED: private package directory is not root-owned")


def _write_file(path: Path, content: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(
        path,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        mode,
    )
    try:
        remaining = memoryview(content)
        while remaining:
            written = os.write(descriptor, remaining)
            if written <= 0:
                raise OSError("short write while creating isolated package input")
            remaining = remaining[written:]
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    os.chmod(path, mode)


def _prepare_control_package(context: IsolationContext, label: str) -> tuple[Path, Path]:
    _assert_private_runtime_paths()
    _require_docker_adapter(context)
    files = _manifest_files()
    run_dir = context.evidence_dir / "fe01220-r1" / f"{label}-{uuid.uuid4()}"
    package_root = run_dir / "current" / "deploy" / "p2-003"
    _secure_mkdir(package_root)
    _secure_mkdir(package_root / "scripts")
    _secure_mkdir(package_root / "offline-images")

    for relative in CONTROL_SOURCE_PATHS:
        expected = files.get(relative)
        if not isinstance(expected, str) or not re.fullmatch(HEX64_PATTERN, expected):
            pytest.fail("HARNESS_BLOCKED: a required production source hash is absent")
        source = context.source_root / relative
        try:
            payload = source.read_bytes()
        except OSError:
            pytest.fail("HARNESS_BLOCKED: a frozen production input is unreadable")
        if hashlib.sha256(payload).hexdigest() != expected:
            pytest.fail("HARNESS_BLOCKED: source input differs from the frozen hash")
        local_relative = Path(relative).relative_to("deploy/p2-003")
        target = package_root / local_relative
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        _write_file(target, payload, 0o555 if relative.endswith(".sh") else 0o444)

    env_file = (
        f"COMPOSE_PROJECT_NAME=remote-ops-p2-003\n"
        f"API_IMAGE={CONTROL_IMAGE}\n"
        f"FE012_21_IMAGE_REVISION={FROZEN_SOURCE_SHA}\n"
        "APP_PROXMOX_API_BASE_URL=https://proxmox.invalid:8006/api2/json\n"
        "OFFLINE_IMAGE_DIR=offline-images\n"
    ).encode("ascii")
    _write_file(package_root / ".env", env_file, 0o600)
    manifest = [
        {
            "image": CONTROL_IMAGE,
            "image_id": CONTROL_IMAGE_ID,
            "source_commit": FROZEN_SOURCE_SHA,
        }
    ]
    _write_file(
        package_root / "offline-images" / "MANIFEST.json",
        json.dumps(manifest, sort_keys=True).encode("utf-8"),
        0o444,
    )
    _write_file(
        package_root / "offline-images" / "SOURCE-COMMIT.txt",
        (FROZEN_SOURCE_SHA + "\n").encode("ascii"),
        0o444,
    )
    return run_dir, package_root


def _regex(pattern: str) -> dict[str, str]:
    return {"regex": pattern}


def _compose_prefix(package_root: Path) -> list[object]:
    return [
        "compose",
        "--project-name",
        "remote-ops-p2-003",
        "--project-directory",
        str(package_root),
        "--env-file",
        str(package_root / ".env"),
        "-f",
        str(package_root / "docker-compose.yml"),
    ]


def _admin_step(
    package_root: Path,
    kind: str,
    *,
    mode: str = "",
    barrier: dict[str, str] | None = None,
    stdout: str = "",
) -> dict[str, object]:
    argv: list[object] = _compose_prefix(package_root) + [
        "--profile",
        "admin",
        "run",
        "--rm",
        "--pull",
        "never",
        "--no-deps",
        "-T",
        "--name",
        _regex(r"remote-ops-p2-003-control-" + UUID_PATTERN),
        "--label",
        "org.opencontainers.image.created_by=remote-ops-proxmox-refresh-control",
        "--label",
        _regex(r"org.opencontainers.image.invocation=" + UUID_PATTERN),
    ]
    if kind != "status":
        phase = "DRAIN" if kind == "inspect" else "APPLY"
        previous = "NONE"
        preflight = "false"
        values = [
            ("REMOTE_OPS_CONTROL_ACTION", "disable"),
            ("REMOTE_OPS_CONTROL_REASON", "WINDOW_END"),
            ("REMOTE_OPS_CONTROL_OPERATION_ID", _regex(UUID_PATTERN)),
            ("REMOTE_OPS_CONTROL_REQUEST_HASH", _regex(HEX64_PATTERN)),
            ("REMOTE_OPS_CONTROL_SOURCE_COMMIT", FROZEN_SOURCE_SHA),
            ("REMOTE_OPS_CONTROL_API_IMAGE_DIGEST", CONTROL_IMAGE_ID),
            ("REMOTE_OPS_CONTROL_WORKER_CONTAINER_ID", "NONE"),
            ("REMOTE_OPS_CONTROL_WORKER_ENV_STATE", "STOPPED"),
            ("REMOTE_OPS_CONTROL_PHASE", phase),
            ("REMOTE_OPS_CONTROL_INVOCATION_ID", _regex(UUID_PATTERN)),
            ("REMOTE_OPS_CONTROL_INPUT_FINGERPRINT", _regex(HEX64_PATTERN)),
            ("REMOTE_OPS_CONTROL_PREFLIGHT_OK", preflight),
            ("REMOTE_OPS_CONTROL_PREFLIGHT_WORKER_ID", previous),
            (
                "REMOTE_OPS_CONTROL_ATTESTATION_PATH",
                "/run/remote-ops/proxmox-refresh-control-attestation",
            ),
        ]
        for key, value in values:
            argv.extend(
                [
                    "-e",
                    f"{key}={value}"
                    if isinstance(value, str)
                    else _regex(re.escape(key) + "=" + value["regex"]),
                ]
            )
        argv.extend(
            [
                "--volume",
                _regex(
                    r"/run/remote-ops-p2-003-control\."
                    + UUID_PATTERN
                    + r"/proof\.[0-9]+:/run/remote-ops/proxmox-refresh-control-attestation:ro"
                ),
                "--volume",
                f"{LOCK_PATH}:{LOCK_PATH}:ro",
            ]
        )
    argv.extend(["--entrypoint", "/usr/local/bin/remote-ops-runtime-env", "admin-cli"])
    if kind == "status":
        argv.extend(["python", "-m", "app.cli", "proxmox-refresh-control", "status"])
    elif kind == "inspect":
        argv.extend(
            ["python", "-m", "app.cli", "proxmox-refresh-control", "inspect", "--mode", mode]
        )
    else:
        argv.extend(
            [
                "python",
                "-m",
                "app.cli",
                "proxmox-refresh-control",
                "disable",
                "--reason",
                "WINDOW_END",
            ]
        )
    step: dict[str, object] = {"argv": argv, "exit_code": 0, "stdout": stdout}
    if barrier is not None:
        step["barrier"] = barrier
    return step


def _control_steps(
    package_root: Path,
    action: str,
    *,
    barrier: dict[str, str] | None = None,
) -> list[dict[str, object]]:
    compose = _compose_prefix(package_root)
    config = {
        "services": {
            "api": {"image": CONTROL_IMAGE},
            "admin-cli": {"image": CONTROL_IMAGE},
        }
    }
    steps: list[dict[str, object]] = [
        {
            "argv": compose + ["config", "--format", "json"],
            "stdout": json.dumps(config, sort_keys=True) + "\n",
        },
        {
            "argv": [
                "image",
                "inspect",
                "--format",
                "{{.Id}}",
                CONTROL_IMAGE,
            ],
            "stdout": CONTROL_IMAGE_ID + "\n",
        },
        {
            "argv": [
                "image",
                "inspect",
                "--format",
                '{{index .Config.Labels "org.opencontainers.image.revision"}}',
                CONTROL_IMAGE,
            ],
            "stdout": FROZEN_SOURCE_SHA + "\n",
        },
    ]
    if action == "status":
        steps.append(
            _admin_step(
                package_root,
                "status",
                barrier=barrier,
                stdout=(
                    "RESULT: PASS\n"
                    "CODE: STATUS_OK\n"
                    "FENCE_STATE: CONFIRMED_FALSE\n"
                    "DRAIN_STATE: NOT_ATTEMPTED\n"
                    "SCHEMA_OK: true\n"
                    "DB_TIME_OK: true\n"
                    "ENABLED: false\n"
                    "TIME_BLOCK: false\n"
                    "OWNER_PRESENT: false\n"
                    "CLAIM_ACTIVE: false\n"
                    "PENDING_PRESENT: false\n"
                    "CIRCUIT_ACTIVE: false\n"
                    "CONSECUTIVE_FAILURES: 0\n"
                    "HEARTBEAT_AGE_SECONDS: NONE\n"
                    "PENDING_DEADLINE_AGE_SECONDS: NONE\n"
                    "LAST_CONTROL_RESULT: NONE\n"
                    "LAST_CONTROL_REASON: NONE\n"
                ),
            )
        )
        return steps

    steps.append(
        {
            "argv": compose + ["ps", "-aq", "proxmox-refresh-worker"],
            "stdout": "",
        }
    )
    if action == "disable":
        steps.append(
            _admin_step(
                package_root,
                "inspect",
                mode="schema",
                stdout=(
                    "RESULT: PASS\n"
                    "CODE: SCHEMA_0023_OK\n"
                    "FENCE_STATE: UNKNOWN\n"
                    "DRAIN_STATE: NOT_ATTEMPTED\n"
                ),
            )
        )
        steps.append(
            _admin_step(
                package_root,
                "apply",
                barrier=barrier,
                stdout=(
                    "RESULT: FAIL\n"
                    "CODE: CONTROL_STATE_UNAVAILABLE\n"
                    "FENCE_STATE: UNKNOWN\n"
                    "DRAIN_STATE: NOT_ATTEMPTED\n"
                ),
            )
        )
    return steps


def _install_docker_plan(context: IsolationContext, steps: list[dict[str, object]]) -> None:
    DOCKER_PLAN_PATH.write_text(
        json.dumps({"schema": PLAN_SCHEMA, "steps": steps}, sort_keys=True, indent=2),
        encoding="utf-8",
    )
    DOCKER_PLAN_PATH.chmod(0o600)
    for path in (
        DOCKER_PLAN_PATH.with_suffix(DOCKER_PLAN_PATH.suffix + ".state"),
        DOCKER_PLAN_PATH.with_suffix(DOCKER_PLAN_PATH.suffix + ".lock"),
        DOCKER_TRACE_PATH,
    ):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)


def _process_environment() -> dict[str, str]:
    return {
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "HOME": "/root",
        "LANG": "C.UTF-8",
        "LC_ALL": "C",
        "FE01220_R1_DOCKER_PLAN": str(DOCKER_PLAN_PATH),
        "FE01220_R1_DOCKER_TRACE": str(DOCKER_TRACE_PATH),
    }


def _read_trace() -> list[dict[str, object]]:
    if not DOCKER_TRACE_PATH.exists():
        return []
    rows = []
    for line in DOCKER_TRACE_PATH.read_text(encoding="utf-8").splitlines():
        if line:
            rows.append(json.loads(line))
    return rows


def _start_script(script: Path, args: list[str], package_root: Path) -> subprocess.Popen[str]:
    return subprocess.Popen(
        ["bash", str(script), *args],
        cwd=package_root,
        env=_process_environment(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
        close_fds=True,
    )


def _finish_process(process: subprocess.Popen[str], timeout: float = 20.0) -> tuple[int, str]:
    try:
        output, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        output, _ = process.communicate(timeout=5)
        pytest.fail(
            "HARNESS_FAILURE: controlled Bash entrypoint exceeded its production deadline "
            "plus cleanup margin"
        )
    return int(process.returncode or 0), output


def _remaining_deadline(started_at: float, budget_seconds: float) -> float:
    remaining = started_at + budget_seconds - time.monotonic()
    if remaining <= 0:
        pytest.fail("HARNESS_FAILURE: production deadline plus cleanup margin elapsed")
    return remaining


def _read_proc_stat(pid: int) -> dict[str, int | str] | None:
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
        close = raw.rfind(")")
        fields = raw[close + 2 :].split()
        return {
            "state": fields[0],
            "ppid": int(fields[1]),
            "pgid": int(fields[2]),
            "sid": int(fields[3]),
            "starttime": int(fields[19]),
        }
    except (OSError, ValueError, IndexError):
        return None


def _descendant_records(root_pid: int) -> list[dict[str, object]]:
    parent_by_pid: dict[int, int] = {}
    for item in Path("/proc").iterdir():
        if not item.name.isdigit():
            continue
        info = _read_proc_stat(int(item.name))
        if info is not None:
            parent_by_pid[int(item.name)] = info["ppid"]
    pids = {root_pid}
    changed = True
    while changed:
        changed = False
        for pid, parent in parent_by_pid.items():
            if parent in pids and pid not in pids:
                pids.add(pid)
                changed = True
    records: list[dict[str, object]] = []
    for pid in sorted(pids):
        info = _read_proc_stat(pid)
        if info is None:
            continue
        role = "bash" if pid == root_pid else "child"
        try:
            command_line = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        except OSError:
            command_line = []
        if (
            any(b"proxmox-refresh-control.sh" in value for value in command_line)
            and str(root_pid).encode() in command_line
        ):
            role = "control-python"
        if any(b"/usr/local/bin/docker" in value for value in command_line):
            role = "docker-adapter"
        records.append({"pid": pid, **info, "role": role})
    return records


def _current_process_record(
    pid: int, *, expected_starttime: int | None = None
) -> dict[str, object] | None:
    info = _read_proc_stat(pid)
    if info is None:
        return None
    if expected_starttime is not None and info["starttime"] != expected_starttime:
        pytest.fail("HARNESS_FAILURE: registered PID was reused; refusing to signal it")
    return {"pid": pid, **info}


def _assert_registered_process_identity(
    record: dict[str, object],
) -> dict[str, object] | None:
    current = _current_process_record(
        int(record["pid"]),
        expected_starttime=int(record["starttime"]),
    )
    if current is None:
        return None
    for field in ("pgid", "sid"):
        if current[field] != record[field]:
            pytest.fail("HARNESS_FAILURE: registered process group or session changed")
    expected_ppid = int(record.get("expected_ppid", record["ppid"]))
    if current["ppid"] != expected_ppid:
        if current["ppid"] == 1:
            # The verified private-PID container init may adopt the exact orphan.
            record["expected_ppid"] = 1
        else:
            pytest.fail("HARNESS_FAILURE: registered process parent changed unexpectedly")
    return current


def _wait_process_quiescence(
    record: dict[str, object],
    *,
    timeout: float,
    owned_process: subprocess.Popen[str] | None = None,
) -> str:
    """Wait for an exact process generation to be reaped, never by process group."""
    pid = int(record["pid"])
    deadline = time.monotonic() + timeout
    saw_zombie = False
    while True:
        if owned_process is not None and owned_process.pid == pid:
            owned_process.poll()
        current = _assert_registered_process_identity(record)
        if current is None:
            return "GONE"
        if current["state"] == "Z":
            saw_zombie = True
        if time.monotonic() >= deadline:
            return "ZOMBIE" if saw_zombie else "ACTIVE"
        time.sleep(0.02)


def _signal_exact_process(
    record: dict[str, object],
    signum: int,
    *,
    owned_process: subprocess.Popen[str] | None = None,
    timeout: float = 5,
) -> dict[str, object]:
    """Signal one recorded PID only after its start time still matches."""
    if signum not in {signal.SIGTERM, signal.SIGKILL}:
        pytest.fail("HARNESS_FAILURE: unsupported process cleanup signal")
    pid = int(record["pid"])
    current = _assert_registered_process_identity(record)
    if current is None:
        return {"signal": signal.Signals(signum).name, "already_gone": True, "escalated": False}
    try:
        os.kill(pid, signum)
    except ProcessLookupError:
        return {"signal": signal.Signals(signum).name, "already_gone": True, "escalated": False}
    outcome = _wait_process_quiescence(
        record,
        timeout=timeout,
        owned_process=owned_process,
    )
    if outcome == "GONE":
        return {"signal": signal.Signals(signum).name, "already_gone": False, "escalated": False}
    if outcome == "ZOMBIE":
        pytest.fail(
            "HARNESS_FAILURE: the owning parent or isolated PID 1 did not reap a terminated "
            "child within five seconds"
        )
    if signum == signal.SIGTERM:
        current = _assert_registered_process_identity(record)
        if current is None:
            return {"signal": "SIGTERM", "already_gone": False, "escalated": False}
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            return {"signal": "SIGTERM", "already_gone": False, "escalated": True}
        outcome = _wait_process_quiescence(
            record,
            timeout=timeout,
            owned_process=owned_process,
        )
        if outcome == "GONE":
            return {"signal": "SIGTERM", "already_gone": False, "escalated": True}
        if outcome == "ZOMBIE":
            pytest.fail(
                "HARNESS_FAILURE: the owning parent or isolated PID 1 did not reap the "
                "SIGKILLed child within five seconds"
            )
    pytest.fail("HARNESS_FAILURE: exact registered process survived bounded cleanup")


def _cleanup_registered_processes(
    owner: subprocess.Popen[str],
    barrier: _SocketBarrier,
    registered: list[dict[str, object]],
) -> None:
    """Release the test barrier, then clean only exact recorded descendants."""
    barrier.release()
    cleanup_failed = False
    try:
        current = _descendant_records(owner.pid)
    except OSError:
        current = []
    by_role = {str(row["role"]): row for row in current}
    for role in ("docker-adapter", "control-python", "bash"):
        candidates = [row for row in registered if row.get("role") == role]
        if role in by_role:
            candidates.append(by_role[role])
        seen: set[tuple[int, int]] = set()
        for row in candidates:
            key = (int(row["pid"]), int(row["starttime"]))
            if key in seen:
                continue
            seen.add(key)
            if _assert_registered_process_identity(row) is None:
                continue
            try:
                _signal_exact_process(
                    row,
                    signal.SIGTERM,
                    owned_process=owner if key[0] == owner.pid else None,
                )
            except pytest.fail.Exception:
                cleanup_failed = True
    if owner.poll() is None:
        root = next((row for row in registered if row.get("role") == "bash"), None)
        if root is not None:
            try:
                _signal_exact_process(root, signal.SIGTERM, owned_process=owner)
            except pytest.fail.Exception:
                cleanup_failed = True
    try:
        owner.communicate(timeout=1)
    except subprocess.TimeoutExpired:
        root = next((row for row in registered if row.get("role") == "bash"), None)
        if root is not None:
            try:
                _signal_exact_process(root, signal.SIGTERM, owned_process=owner)
            except pytest.fail.Exception:
                cleanup_failed = True
        try:
            owner.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            cleanup_failed = True
    barrier.close()
    if cleanup_failed:
        pytest.fail("HARNESS_FAILURE: an exact registered process needed additional cleanup")


def _control_python_record(records: list[dict[str, object]]) -> dict[str, object]:
    matches = [row for row in records if row["role"] == "control-python"]
    if len(matches) != 1:
        pytest.fail("HARNESS_FAILURE: could not identify the exact control Python child")
    return matches[0]


def _fd9_holds_lock(pid: int) -> bool:
    try:
        held = os.stat(f"/proc/{pid}/fd/9")
        lock = os.stat(LOCK_PATH)
        info = Path(f"/proc/{pid}/fdinfo/9").read_text(encoding="ascii")
    except OSError:
        return False
    return (held.st_dev, held.st_ino) == (lock.st_dev, lock.st_ino) and re.search(
        r"(?m)^\s*lock:\s+[0-9]+:\s+FLOCK ADVISORY WRITE(?:\s|$)", info
    ) is not None


def _lock_holders(path: Path) -> list[dict[str, int]]:
    lock = os.stat(path)
    holders: list[dict[str, int]] = []
    for item in Path("/proc").iterdir():
        if not item.name.isdigit():
            continue
        pid = int(item.name)
        try:
            held = os.stat(item / "fd/9")
            fd_info = (item / "fdinfo/9").read_text(encoding="ascii")
        except OSError:
            continue
        if (held.st_dev, held.st_ino) != (lock.st_dev, lock.st_ino):
            continue
        if re.search(r"(?m)^\s*lock:\s+[0-9]+:\s+FLOCK ADVISORY WRITE(?:\s|$)", fd_info) is None:
            continue
        info = _read_proc_stat(pid)
        if info is not None:
            holders.append(
                {
                    "pid": pid,
                    "ppid": int(info["ppid"]),
                    "pgid": int(info["pgid"]),
                    "sid": int(info["sid"]),
                    "starttime": int(info["starttime"]),
                }
            )
    return sorted(holders, key=lambda row: row["pid"])


def _write_case_evidence(path: Path, document: dict[str, object]) -> None:
    path.write_text(json.dumps(document, sort_keys=True, indent=2), encoding="utf-8")
    path.chmod(0o600)


def test_guard_requires_explicit_opt_in_even_for_container_root() -> None:
    environment = {
        "FE01220_R1_PROFILE": "A",
        "FE01220_R1_SOURCE_ROOT": "/source",
        "FE01220_R1_EVIDENCE_DIR": "/evidence",
        "FE01220_R1_ISOLATION_PROOF": "/proof/inspect.json",
    }
    with pytest.raises(IsolationGuardError) as error:
        load_authorized_profile(
            "A",
            environ=environment,
            platform="linux",
            effective_uid=0,
            hostname="abcdef012345",
        )
    assert error.value.code == "NO_OPT_IN"


@pytest.mark.parametrize(
    ("profile", "mutation", "expected_code"),
    [
        ("A", lambda proof: proof.update(network_mode="bridge"), "PROFILE_A_NETWORK_INVALID"),
        ("A", lambda proof: proof.update(published_ports=["8080:80"]), "PROOF_INVALID"),
        (
            "A",
            lambda proof: proof["fixture_hashes"].pop(
                "backend/tests/test_fe01220_linux_entrypoints.py", None
            ),
            "PROOF_HASHES_INVALID",
        ),
        ("B", lambda proof: proof.update(pid_mode="host"), "PROOF_INVALID"),
        ("B", lambda proof: proof.update(privileged=True), "PROOF_INVALID"),
        (
            "B",
            lambda proof: proof.update(
                mysql_refused_endpoint={"host": "example.com", "port": 3306}
            ),
            "PROFILE_B_ENDPOINT_INVALID",
        ),
        (
            "B",
            lambda proof: proof["mounts"].append(
                {
                    "source": "/var/run/docker.sock",
                    "target": "/var/run/docker.sock",
                    "read_only": False,
                }
            ),
            "MOUNTS_INVALID",
        ),
    ],
)
def test_guard_rejects_unsafe_isolation_evidence(
    profile: str, mutation: Any, expected_code: str
) -> None:
    proof = _example_proof(profile)
    mutation(proof)
    with pytest.raises(IsolationGuardError) as error:
        validate_proof_document(proof, profile, runtime_hostname="abcdef012345")
    assert error.value.code == expected_code


def test_guard_docker_adapter_denies_unlisted_commands_without_fallback() -> None:
    plan = {
        "schema": PLAN_SCHEMA,
        "steps": [{"argv": ["compose", "version"], "stdout": "Docker Compose fixture\n"}],
    }
    denied = resolve_response(plan, ["system", "prune", "--all", "--force"], 0)
    assert denied["denied"] is True
    assert denied["exit_code"] == DENIED_EXIT
    assert denied["stdout"] == ""
    assert denied["stderr"] == "FE01220_DOCKER_STUB_DENIED"
    allowed = resolve_response(plan, ["compose", "version"], 0)
    assert allowed["denied"] is False
    assert allowed["stdout"] == "Docker Compose fixture\n"


def test_guard_docker_adapter_redacts_credentials_but_keeps_command_shape() -> None:
    rendered = redact_argv(
        [
            "compose",
            "run",
            "-e",
            "APP_DATABASE_URL=mysql+pymysql://user:pass@fe01220-db/test",
            "-e",
            "REMOTE_OPS_CONTROL_PHASE=APPLY",
        ]
    )
    assert rendered == [
        "compose",
        "run",
        "-e",
        "APP_DATABASE_URL=<redacted>",
        "-e",
        "REMOTE_OPS_CONTROL_PHASE=APPLY",
    ]


def test_guard_source_hash_manifest_matches_the_frozen_worktree() -> None:
    files = _manifest_files()
    assert files
    for relative, expected in files.items():
        assert isinstance(relative, str) and not relative.startswith("/")
        assert isinstance(expected, str) and re.fullmatch(HEX64_PATTERN, expected)
        path = ROOT / relative
        assert hashlib.sha256(path.read_bytes()).hexdigest() == expected


def test_l1_real_control_lock_contention_fd9_and_release(tmp_path: Path) -> None:
    context = _integration_context("A")
    started = time.monotonic()
    run_dir, package_root = _prepare_control_package(context, "l1")
    wrapper = package_root / "scripts" / "proxmox-refresh-control.sh"
    deploy = package_root / "scripts" / "ubuntu-deploy.sh"
    barrier_path = run_dir / "admin-status.sock"
    barrier = _SocketBarrier(barrier_path)
    barrier.start()
    _install_docker_plan(
        context,
        _control_steps(
            package_root,
            "status",
            barrier={"socket": str(barrier_path), "event": "L1_STATUS_ADMIN"},
        ),
    )
    owner: subprocess.Popen[str] | None = None
    registered: list[dict[str, object]] = []
    try:
        owner_started = time.monotonic()
        owner = _start_script(wrapper, ["status"], package_root)
        root_record = _current_process_record(owner.pid)
        if root_record is None:
            pytest.fail("HARNESS_FAILURE: control status exited before its barrier")
        root_record["role"] = "bash"
        registered.append(root_record)
        event_record = barrier.wait(timeout=12)
        assert event_record["event"] == "L1_STATUS_ADMIN"
        lock_info = os.stat(LOCK_PATH)
        assert stat.S_IMODE(lock_info.st_mode) == 0o600
        assert lock_info.st_uid == 0 and lock_info.st_nlink == 1
        records = _descendant_records(owner.pid)
        control_python = _control_python_record(records)
        registered.extend(records)
        assert _fd9_holds_lock(owner.pid)
        assert _fd9_holds_lock(int(control_python["pid"]))

        first_trace = _read_trace()
        trace_count = len(first_trace)
        competitor = _start_script(deploy, ["load-images"], package_root)
        competitor_code, competitor_output = _finish_process(competitor, timeout=5)
        assert competitor_code != 0
        assert "CONTROL_LOCK_BUSY" in competitor_output
        assert len(_read_trace()) == trace_count
        current_lock = os.stat(LOCK_PATH)
        assert (current_lock.st_dev, current_lock.st_ino) == (lock_info.st_dev, lock_info.st_ino)

        barrier.release()
        owner_code, owner_output = _finish_process(
            owner,
            timeout=_remaining_deadline(owner_started, 20),
        )
        assert owner_code == 0
        assert "CODE: STATUS_OK" in owner_output
        assert not GATE_PATH.exists()

        _install_docker_plan(context, _control_steps(package_root, "status"))
        second_started = time.monotonic()
        second = _start_script(wrapper, ["status"], package_root)
        second_code, second_output = _finish_process(
            second,
            timeout=_remaining_deadline(second_started, 20),
        )
        assert second_code == 0
        assert "CODE: STATUS_OK" in second_output
        reacquire_trace = _read_trace()
        _write_case_evidence(
            tmp_path / "fe01220-r1-l1.json",
            {
                "schema": "fe01220-r1-linux-case-evidence-v1",
                "run_id": context.run_id,
                "profile": "A",
                "source_commit": FROZEN_SOURCE_SHA,
                "case": "L1",
                "entrypoint": "proxmox-refresh-control.sh status / ubuntu-deploy.sh load-images",
                "external_commands": "EXTERNAL_COMMANDS_STUBBED",
                "barrier_reached": event_record["event"],
                "bash_pid": owner.pid,
                "control_python": control_python,
                "lock_inode": f"{lock_info.st_dev}:{lock_info.st_ino}",
                "fd9_bash": True,
                "fd9_control_python": True,
                "first_docker_trace": first_trace,
                "contender_exit_code": competitor_code,
                "contender_reason": "CONTROL_LOCK_BUSY",
                "reacquire_exit_code": second_code,
                "reacquire_docker_trace": reacquire_trace,
                "marker_present": False,
                "elapsed_seconds": round(time.monotonic() - started, 3),
                "harness_result": "PASS",
            },
        )
    finally:
        if owner is not None:
            _cleanup_registered_processes(owner, barrier, registered)
        else:
            barrier.release()
            barrier.close()


class _SocketBarrier:
    def __init__(self, path: Path):
        self.path = path
        self.arrived = threading.Event()
        self.release_requested = threading.Event()
        self.listening = threading.Event()
        self.payload: dict[str, object] | None = None
        self.listener: socket.socket | None = None
        self.error: str | None = None
        self.thread = threading.Thread(target=self._serve, name="fe01220-r1-barrier", daemon=True)

    def start(self) -> None:
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()
        self.thread.start()
        if not self.listening.wait(timeout=5):
            pytest.fail("HARNESS_FAILURE: synchronization socket did not start")

    def _serve(self) -> None:
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener = listener
        try:
            listener.bind(str(self.path))
            os.chmod(self.path, 0o600)
            listener.listen(1)
            self.listening.set()
            connection, _ = listener.accept()
            with connection:
                data = bytearray()
                while b"\n" not in data:
                    chunk = connection.recv(4096)
                    if not chunk:
                        break
                    data.extend(chunk)
                try:
                    parsed = json.loads(bytes(data).split(b"\n", 1)[0].decode("utf-8"))
                    self.payload = parsed if isinstance(parsed, dict) else None
                except (UnicodeError, json.JSONDecodeError):
                    self.error = "BARRIER_EVENT_INVALID"
                self.arrived.set()
                self.release_requested.wait()
                connection.sendall(b"R")
        except OSError:
            self.error = "BARRIER_SOCKET_FAILURE"
            self.listening.set()
            self.arrived.set()
        finally:
            listener.close()

    def wait(self, timeout: float) -> dict[str, object]:
        if not self.arrived.wait(timeout):
            pytest.fail("HARNESS_FAILURE: Docker adapter did not reach the synchronized barrier")
        if self.error or not isinstance(self.payload, dict):
            pytest.fail("HARNESS_FAILURE: Docker adapter barrier evidence is invalid")
        return self.payload

    def release(self) -> None:
        self.release_requested.set()

    def close(self) -> None:
        self.release()
        if self.thread.is_alive():
            self.thread.join(timeout=5)
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()


def _extract_production_reader(wrapper: Path, root: Path) -> dict[str, object]:
    source = wrapper.read_text(encoding="utf-8").replace("\r\n", "\n")
    start_marker = 'python3 - "$ROOT_DIR" "$BASHPID" "$BASH_SOURCE" "$@" <<\'PY\'\n'
    start = source.index(start_marker) + len(start_marker)
    end = source.index("\nPY\n", start)
    program = source[start:end].split("\ntry:\n    if os.geteuid() != 0:", 1)[0]
    old_argv = sys.argv
    sys.argv = ["proxmox-refresh-control.sh", str(root), "123", str(wrapper), "status"]
    namespace: dict[str, object] = {}
    try:
        exec(compile(program, str(wrapper), "exec"), namespace)
    finally:
        sys.argv = old_argv
    namespace["root"] = root
    return namespace


def test_l2_real_trusted_reader_rejects_links_and_untrusted_ancestor(
    tmp_path: Path,
) -> None:
    context = _integration_context("A")
    started = time.monotonic()
    root = tmp_path / "l2-reader-root"
    _secure_mkdir(root)
    env_path = root / ".env"
    _write_file(env_path, b"synthetic=true\n", 0o600)
    source_wrapper = context.source_root / "deploy/p2-003/scripts/proxmox-refresh-control.sh"
    namespace = _extract_production_reader(source_wrapper, root)
    reader = namespace["read_trusted_input"]
    assert callable(reader)

    alias = root / ".env.alias"
    os.link(env_path, alias)
    before = (env_path.stat().st_dev, env_path.stat().st_ino, env_path.stat().st_nlink)
    with pytest.raises(RuntimeError, match="CONTROL_INPUT_CHANGED") as hardlink_error:
        reader(".env")
    assert before[2] == 2
    alias.unlink()

    target = root / ".env.target"
    _write_file(target, b"synthetic=true\n", 0o600)
    env_path.unlink()
    env_path.symlink_to(target)
    with pytest.raises((RuntimeError, OSError)) as symlink_error:
        reader(".env")
    symlink_rejected = env_path.is_symlink()
    env_path.unlink()
    _write_file(env_path, b"synthetic=true\n", 0o600)

    untrusted_parent = tmp_path / "untrusted-ancestor"
    _secure_mkdir(untrusted_parent)
    nested = untrusted_parent / "reader"
    _secure_mkdir(nested)
    _write_file(nested / ".env", b"synthetic=true\n", 0o600)
    unsafe_before = os.stat(untrusted_parent)
    os.chmod(untrusted_parent, 0o777)
    unsafe_mode = os.stat(untrusted_parent).st_mode
    namespace["root"] = nested
    with pytest.raises(RuntimeError, match="CONTROL_INPUT_CHANGED") as ancestor_error:
        reader(".env")
    unsafe_after = os.stat(untrusted_parent)
    assert stat.S_IMODE(unsafe_after.st_mode) == 0o777
    assert unsafe_after.st_uid == unsafe_before.st_uid
    assert unsafe_after.st_ino == unsafe_before.st_ino
    os.chmod(untrusted_parent, 0o700)
    _write_case_evidence(
        tmp_path / "fe01220-r1-l2-link-rejections.json",
        {
            "schema": "fe01220-r1-linux-case-evidence-v1",
            "run_id": context.run_id,
            "profile": "A",
            "source_commit": FROZEN_SOURCE_SHA,
            "case": "L2-link-and-ancestor-rejections",
            "entrypoint": "trusted reader extracted from proxmox-refresh-control.sh",
            "external_commands": "NONE",
            "hardlink_rejection": str(hardlink_error.value),
            "hardlink_count_before_rejection": before[2],
            "symlink_rejection_type": type(symlink_error.value).__name__,
            "symlink_remained_at_rejection": symlink_rejected,
            "untrusted_ancestor_rejection": str(ancestor_error.value),
            "ancestor_mode_before": stat.S_IMODE(unsafe_before.st_mode),
            "ancestor_mode_during_rejection": stat.S_IMODE(unsafe_mode),
            "ancestor_mode_after": stat.S_IMODE(unsafe_after.st_mode),
            "ancestor_uid_unchanged": unsafe_after.st_uid == unsafe_before.st_uid,
            "ancestor_inode_unchanged": unsafe_after.st_ino == unsafe_before.st_ino,
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "harness_result": "PASS",
        },
    )


def test_l2_real_trusted_reader_keeps_open_inode_after_path_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context = _integration_context("A")
    started = time.monotonic()
    root = tmp_path / "l2-race-root"
    _secure_mkdir(root)
    env_path = root / ".env"
    original_bytes = b"input=trusted-open-inode\n"
    _write_file(env_path, original_bytes, 0o600)
    before_parent = os.stat(root)
    expected_inode = env_path.stat().st_ino
    source_wrapper = context.source_root / "deploy/p2-003/scripts/proxmox-refresh-control.sh"
    namespace = _extract_production_reader(source_wrapper, root)
    reader_path = namespace["read_trusted_path"]
    original_read = os.read
    replaced = False
    replacement = root / ".replacement"
    _write_file(replacement, b"input=untrusted-replacement\n", 0o600)

    def replace_after_open(descriptor: int, size: int) -> bytes:
        nonlocal replaced
        payload = original_read(descriptor, size)
        if not replaced:
            replaced = True
            env_path.unlink()
            env_path.symlink_to(replacement)
        return payload

    monkeypatch.setattr(os, "read", replace_after_open)
    payload, metadata = reader_path(env_path)
    assert replaced
    assert payload == original_bytes
    assert metadata.st_ino == expected_inode
    assert env_path.is_symlink()
    after_parent = os.stat(root)
    assert (
        after_parent.st_dev,
        after_parent.st_ino,
        after_parent.st_uid,
        after_parent.st_mode,
    ) == (
        before_parent.st_dev,
        before_parent.st_ino,
        before_parent.st_uid,
        before_parent.st_mode,
    )
    _write_case_evidence(
        tmp_path / "fe01220-r1-l2-open-inode.json",
        {
            "schema": "fe01220-r1-linux-case-evidence-v1",
            "run_id": context.run_id,
            "profile": "A",
            "source_commit": FROZEN_SOURCE_SHA,
            "case": "L2-open-inode-path-replacement",
            "entrypoint": "trusted reader extracted from proxmox-refresh-control.sh",
            "external_commands": "NONE",
            "opened_inode": metadata.st_ino,
            "expected_inode": expected_inode,
            "returned_original_bytes": payload == original_bytes,
            "replacement_path_is_symlink": env_path.is_symlink(),
            "parent_inode_unchanged": before_parent.st_ino == after_parent.st_ino,
            "parent_uid_unchanged": before_parent.st_uid == after_parent.st_uid,
            "parent_mode_unchanged": before_parent.st_mode == after_parent.st_mode,
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "harness_result": "PASS",
        },
    )


def test_l2_control_lock_rejects_symlink_hardlink_and_untrusted_ancestor(
    tmp_path: Path,
) -> None:
    context = _integration_context("A")
    started = time.monotonic()
    _, package_root = _prepare_control_package(context, "l2-lock-paths")
    wrapper = package_root / "scripts" / "proxmox-refresh-control.sh"
    lock_parent = LOCK_PATH.parent
    parent_before = os.lstat(lock_parent)
    if LOCK_PATH.exists() or LOCK_PATH.is_symlink():
        pytest.fail(
            "HARNESS_BLOCKED: a fresh Profile A container must not have a control lock file"
        )
    cases: dict[str, dict[str, object]] = {}
    link_target = tmp_path / "synthetic-lock-target"
    link_target_bytes = b"synthetic-lock-target\n"
    _write_file(link_target, link_target_bytes, 0o600)
    hardlink_source = lock_parent / f".fe01220-r1-hardlink-{uuid.uuid4()}"
    parent_was_changed = False
    try:
        os.symlink(link_target, LOCK_PATH)
        _install_docker_plan(context, [])
        symlink_started = time.monotonic()
        symlink_process = _start_script(wrapper, ["status"], package_root)
        symlink_code, symlink_output = _finish_process(
            symlink_process,
            timeout=_remaining_deadline(symlink_started, 20),
        )
        cases["symlink"] = {
            "exit_code": symlink_code,
            "reason": "CONTROL_LOCK_LOST"
            if "CONTROL_LOCK_LOST" in symlink_output
            else "UNEXPECTED",
            "docker_trace": _read_trace(),
        }
        assert symlink_code == 1 and "CONTROL_LOCK_LOST" in symlink_output
        assert cases["symlink"]["docker_trace"] == []
        assert link_target.read_bytes() == link_target_bytes
        LOCK_PATH.unlink()

        _write_file(hardlink_source, b"synthetic-hardlink-lock\n", 0o600)
        os.link(hardlink_source, LOCK_PATH)
        assert os.lstat(LOCK_PATH).st_nlink == 2
        _install_docker_plan(context, [])
        hardlink_started = time.monotonic()
        hardlink_process = _start_script(wrapper, ["status"], package_root)
        hardlink_code, hardlink_output = _finish_process(
            hardlink_process,
            timeout=_remaining_deadline(hardlink_started, 20),
        )
        cases["hardlink"] = {
            "exit_code": hardlink_code,
            "reason": "CONTROL_LOCK_LOST"
            if "CONTROL_LOCK_LOST" in hardlink_output
            else "UNEXPECTED",
            "link_count": os.lstat(LOCK_PATH).st_nlink,
            "docker_trace": _read_trace(),
        }
        assert hardlink_code == 1 and "CONTROL_LOCK_LOST" in hardlink_output
        assert cases["hardlink"]["docker_trace"] == []
        LOCK_PATH.unlink()
        hardlink_source.unlink()

        os.chmod(lock_parent, 0o777)
        parent_was_changed = True
        _install_docker_plan(context, [])
        ancestor_started = time.monotonic()
        ancestor_process = _start_script(wrapper, ["status"], package_root)
        ancestor_code, ancestor_output = _finish_process(
            ancestor_process,
            timeout=_remaining_deadline(ancestor_started, 20),
        )
        cases["untrusted_ancestor"] = {
            "exit_code": ancestor_code,
            "reason": "CONTROL_LOCK_LOST"
            if "CONTROL_LOCK_LOST" in ancestor_output
            else "UNEXPECTED",
            "docker_trace": _read_trace(),
        }
        assert ancestor_code == 1 and "CONTROL_LOCK_LOST" in ancestor_output
        assert cases["untrusted_ancestor"]["docker_trace"] == []
    finally:
        if parent_was_changed:
            os.chmod(lock_parent, stat.S_IMODE(parent_before.st_mode))
        for path in (LOCK_PATH, hardlink_source):
            try:
                path_info = os.lstat(path)
            except FileNotFoundError:
                continue
            if path.is_symlink() or stat.S_ISREG(path_info.st_mode):
                path.unlink()
    parent_after = os.lstat(lock_parent)
    assert not LOCK_PATH.exists() and not LOCK_PATH.is_symlink()
    assert (
        parent_after.st_dev,
        parent_after.st_ino,
        parent_after.st_uid,
        stat.S_IMODE(parent_after.st_mode),
    ) == (
        parent_before.st_dev,
        parent_before.st_ino,
        parent_before.st_uid,
        stat.S_IMODE(parent_before.st_mode),
    )
    _write_case_evidence(
        tmp_path / "fe01220-r1-l2-lock-paths.json",
        {
            "schema": "fe01220-r1-linux-case-evidence-v1",
            "run_id": context.run_id,
            "profile": "A",
            "source_commit": FROZEN_SOURCE_SHA,
            "case": "L2-control-lock-path-guards",
            "entrypoint": "proxmox-refresh-control.sh status",
            "external_commands": "NONE",
            "fail_closed_cases": cases,
            "lock_parent_device": parent_before.st_dev,
            "lock_parent_inode": parent_before.st_ino,
            "lock_parent_uid": parent_before.st_uid,
            "lock_parent_mode_before": stat.S_IMODE(parent_before.st_mode),
            "lock_parent_mode_after": stat.S_IMODE(parent_after.st_mode),
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "harness_result": "PASS",
        },
    )


def test_l4_real_enable_stops_on_real_fail_first_preflight(
    tmp_path: Path,
) -> None:
    context = _integration_context("A")
    started = time.monotonic()
    run_dir, package_root = _prepare_control_package(context, "l4-enable")
    wrapper = package_root / "scripts" / "proxmox-refresh-control.sh"
    _install_docker_plan(context, _control_steps(package_root, "enable"))
    process_started = time.monotonic()
    process = _start_script(
        wrapper,
        ["enable", "--reason", "ACTIVATION_BEGIN"],
        package_root,
    )
    exit_code, output = _finish_process(
        process,
        timeout=_remaining_deadline(process_started, 185),
    )
    calls = _read_trace()
    assert exit_code != 0
    assert "CODE: CONTROL_PRECONDITION_CHANGED" in output
    assert not GATE_PATH.exists()
    assert len(calls) == 4
    assert all(row.get("decision") == "STUB" for row in calls)
    assert not any(
        "compose up" in " ".join(str(part) for part in row.get("argv", [])) for row in calls
    )
    _write_case_evidence(
        tmp_path / "fe01220-r1-l4-enable-fail-first.json",
        {
            "schema": "fe01220-r1-linux-case-evidence-v1",
            "run_id": context.run_id,
            "profile": "A",
            "source_commit": FROZEN_SOURCE_SHA,
            "case": "L4-enable-fail-first",
            "entrypoint": "proxmox-refresh-control.sh enable",
            "preflight": "real ubuntu-preflight.sh; stopped at missing frozen host-schema inputs",
            "external_commands": "EXTERNAL_COMMANDS_STUBBED",
            "docker_calls_before_preflight": len(calls),
            "exit_code": exit_code,
            "docker_trace": calls,
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "marker_present": False,
            "harness_result": "PASS",
            "result": "ENABLE_BLOCKED_BEFORE_WORKER_RECREATE_AND_APPLY",
        },
    )


def test_guard_l5_docker_adapter_source_has_no_real_command_fallback() -> None:
    source = (FIXTURE_ROOT / "docker_adapter.py").read_text(encoding="utf-8")
    assert "os.exec" not in source
    assert "subprocess" not in source
    assert "FE01220_DOCKER_STUB_DENIED" in source
    assert "resolve_response(plan, command, index)" in source


def test_l3_disable_failure_updates_persistent_marker_and_blocks_retry(
    tmp_path: Path,
) -> None:
    context = _integration_context("A")
    case_started = time.monotonic()
    run_dir, package_root = _prepare_control_package(context, "l3-marker-update")
    wrapper = package_root / "scripts" / "proxmox-refresh-control.sh"
    barrier_path = run_dir / "admin-apply.sock"
    barrier = _SocketBarrier(barrier_path)
    registered: list[dict[str, object]] = []
    owner: subprocess.Popen[str] | None = None
    try:
        barrier.start()
        _install_docker_plan(
            context,
            _control_steps(
                package_root,
                "disable",
                barrier={"socket": str(barrier_path), "event": "L3_MARKER_UPDATE_APPLY"},
            ),
        )
        owner_started = time.monotonic()
        owner = _start_script(
            wrapper,
            ["disable", "--reason", "WINDOW_END"],
            package_root,
        )
        root_record = _current_process_record(owner.pid)
        if root_record is None:
            pytest.fail("HARNESS_FAILURE: controlled Bash entrypoint exited before marker creation")
        root_record["role"] = "bash"
        registered.append(root_record)
        event_record = barrier.wait(timeout=12)
        assert event_record.get("event") == "L3_MARKER_UPDATE_APPLY"
        records = _descendant_records(owner.pid)
        control_python = _control_python_record(records)
        adapters = [row for row in records if row["role"] == "docker-adapter"]
        assert len(adapters) == 1
        adapter = adapters[0]
        assert int(event_record["pid"]) == int(adapter["pid"])
        registered.extend((control_python, adapter))
        marker_before = json.loads(GATE_PATH.read_text(encoding="utf-8"))
        assert marker_before.get("phase") == "CONTROL_APPLY_STARTED"
        assert marker_before.get("result_code") == "CONTROL_OPERATION_IN_PROGRESS"
        initial_trace = _read_trace()
        assert len(initial_trace) == 6

        barrier.release()
        exit_code, output = _finish_process(
            owner,
            timeout=_remaining_deadline(owner_started, 185),
        )
        marker_after = json.loads(GATE_PATH.read_text(encoding="utf-8"))
        assert exit_code == 1
        assert "CODE: CONTROL_STATE_UNAVAILABLE" in output
        assert marker_after.get("phase") == "CONTROL_APPLY_STARTED"
        assert marker_after.get("result_code") == "CONTROL_STATE_UNAVAILABLE"
        failure_trace = _read_trace()
        assert len(failure_trace) == 6
        assert all(row.get("decision") == "STUB" for row in failure_trace)

        marker_bytes = GATE_PATH.read_bytes()
        _install_docker_plan(context, [])
        retry_started = time.monotonic()
        retry = _start_script(
            wrapper,
            ["disable", "--reason", "WINDOW_END"],
            package_root,
        )
        retry_code, retry_output = _finish_process(
            retry,
            timeout=_remaining_deadline(retry_started, 185),
        )
        retry_trace = _read_trace()
        assert retry_code == 1
        assert "CODE: RESIDUAL_GATE_BLOCKED" in retry_output
        assert retry_trace == []
        assert GATE_PATH.read_bytes() == marker_bytes

        _write_case_evidence(
            tmp_path / "fe01220-r1-l3-marker-update.json",
            {
                "schema": "fe01220-r1-linux-case-evidence-v1",
                "run_id": context.run_id,
                "profile": "A",
                "source_commit": FROZEN_SOURCE_SHA,
                "case": "L3-marker-create-update-residual",
                "entrypoint": "proxmox-refresh-control.sh disable",
                "external_commands": "EXTERNAL_COMMANDS_STUBBED",
                "marker_at_apply_barrier": marker_before,
                "marker_after_failure": marker_after,
                "initial_docker_trace": initial_trace,
                "failure_docker_trace": failure_trace,
                "failure_exit_code": exit_code,
                "elapsed_seconds": round(time.monotonic() - case_started, 3),
                "retry_exit_code": retry_code,
                "retry_reason": "RESIDUAL_GATE_BLOCKED",
                "retry_docker_calls": len(retry_trace),
                "marker_preserved_after_retry": True,
            },
        )
    finally:
        if owner is not None:
            _cleanup_registered_processes(owner, barrier, registered)
        else:
            barrier.release()
            barrier.close()


def test_l3_malformed_marker_allows_read_only_status_and_blocks_mutation(
    tmp_path: Path,
) -> None:
    context = _integration_context("A")
    started = time.monotonic()
    _, package_root = _prepare_control_package(context, "l3-malformed-marker")
    wrapper = package_root / "scripts" / "proxmox-refresh-control.sh"
    _prepare_private_gate_directory()
    malformed = b'{"version":2,"phase":'
    _write_file(GATE_PATH, malformed, 0o600)

    _install_docker_plan(context, _control_steps(package_root, "status"))
    status_started = time.monotonic()
    status = _start_script(wrapper, ["status"], package_root)
    status_code, status_output = _finish_process(
        status,
        timeout=_remaining_deadline(status_started, 20),
    )
    status_trace = _read_trace()
    assert status_code == 0
    assert "CODE: STATUS_OK" in status_output
    assert len(status_trace) == 4
    assert GATE_PATH.read_bytes() == malformed

    _install_docker_plan(context, [])
    mutation_started = time.monotonic()
    mutation = _start_script(
        wrapper,
        ["disable", "--reason", "WINDOW_END"],
        package_root,
    )
    mutation_code, mutation_output = _finish_process(
        mutation,
        timeout=_remaining_deadline(mutation_started, 185),
    )
    mutation_trace = _read_trace()
    assert mutation_code == 1
    assert "CODE: RESIDUAL_GATE_BLOCKED" in mutation_output
    assert mutation_trace == []
    assert GATE_PATH.read_bytes() == malformed

    _write_case_evidence(
        tmp_path / "fe01220-r1-l3-malformed-marker.json",
        {
            "schema": "fe01220-r1-linux-case-evidence-v1",
            "run_id": context.run_id,
            "profile": "A",
            "source_commit": FROZEN_SOURCE_SHA,
            "case": "L3-malformed-marker",
            "entrypoint": "proxmox-refresh-control.sh status / disable",
            "external_commands": "EXTERNAL_COMMANDS_STUBBED",
            "marker_bytes": len(malformed),
            "marker_sha256": hashlib.sha256(malformed).hexdigest(),
            "status_exit_code": status_code,
            "status_docker_trace": status_trace,
            "mutation_exit_code": mutation_code,
            "mutation_reason": "RESIDUAL_GATE_BLOCKED",
            "mutation_docker_calls": len(mutation_trace),
            "malformed_marker_preserved": True,
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "harness_result": "PASS",
        },
    )


def test_l3_exact_process_interruption_leaves_retry_blocking_marker(
    tmp_path: Path,
) -> None:
    context = _integration_context("A")
    started = time.monotonic()
    target = os.getenv("FE01220_R1_L3_TARGET", "")
    if target not in {"bash-term", "python-kill"}:
        pytest.fail(
            "HARNESS_BLOCKED: set FE01220_R1_L3_TARGET to bash-term or python-kill "
            "for one fresh container run"
        )

    run_dir, package_root = _prepare_control_package(context, "l3-" + target)
    wrapper = package_root / "scripts" / "proxmox-refresh-control.sh"
    deploy = package_root / "scripts" / "ubuntu-deploy.sh"
    barrier_path = run_dir / "admin-apply.sock"
    barrier = _SocketBarrier(barrier_path)
    registered: list[dict[str, object]] = []
    owner: subprocess.Popen[str] | None = None
    try:
        barrier.start()
        _install_docker_plan(
            context,
            _control_steps(
                package_root,
                "disable",
                barrier={"socket": str(barrier_path), "event": "L3_ADMIN_APPLY"},
            ),
        )
        owner = _start_script(
            wrapper,
            ["disable", "--reason", "WINDOW_END"],
            package_root,
        )
        root_record = _current_process_record(owner.pid)
        if root_record is None:
            pytest.fail("HARNESS_FAILURE: controlled Bash entrypoint exited before the L3 barrier")
        root_record["role"] = "bash"
        registered.append(root_record)

        event_record = barrier.wait(timeout=12)
        assert event_record.get("event") == "L3_ADMIN_APPLY"
        assert type(event_record.get("pid")) is int
        records = _descendant_records(owner.pid)
        control_python = _control_python_record(records)
        adapters = [row for row in records if row["role"] == "docker-adapter"]
        assert len(adapters) == 1
        adapter = adapters[0]
        assert int(adapter["pid"]) == event_record["pid"]
        assert control_python["pgid"] == root_record["pgid"]
        assert control_python["sid"] == root_record["sid"]
        assert adapter["pgid"] == adapter["pid"]
        assert adapter["sid"] == adapter["pid"]
        registered.extend((control_python, adapter))
        assert context.proof.get("init_enabled") is True
        assert context.proof.get("pid_mode") == "private"
        assert _fd9_holds_lock(int(root_record["pid"]))
        assert _fd9_holds_lock(int(control_python["pid"]))
        assert GATE_PATH.is_file() and not GATE_PATH.is_symlink()
        marker_before = json.loads(GATE_PATH.read_text(encoding="utf-8"))
        assert marker_before.get("phase") == "CONTROL_APPLY_STARTED"

        initial_lock_holders = _lock_holders(LOCK_PATH)
        initial_holder_pids = {row["pid"] for row in initial_lock_holders}
        assert initial_holder_pids == {int(root_record["pid"]), int(control_python["pid"])}
        first_trace = _read_trace()
        first_trace_count = len(first_trace)
        if target == "bash-term":
            bash_signal = _signal_exact_process(
                root_record,
                signal.SIGTERM,
                owned_process=owner,
            )
            assert (
                _current_process_record(
                    int(root_record["pid"]),
                    expected_starttime=int(root_record["starttime"]),
                )
                is None
            )
            python_current = _assert_registered_process_identity(control_python)
            assert python_current is not None
            assert python_current["ppid"] == 1
            assert _fd9_holds_lock(int(control_python["pid"]))
            adapter_current = _assert_registered_process_identity(adapter)
            assert adapter_current is not None
            holders_after_interruption = _lock_holders(LOCK_PATH)
            assert {row["pid"] for row in holders_after_interruption} == {
                int(control_python["pid"])
            }

            competitor = _start_script(deploy, ["load-images"], package_root)
            competitor_code, competitor_output = _finish_process(competitor, timeout=5)
            assert competitor_code != 0
            assert "CONTROL_LOCK_BUSY" in competitor_output
            assert len(_read_trace()) == first_trace_count
            python_signal = _signal_exact_process(control_python, signal.SIGTERM)
            bash_evidence: dict[str, object] = {
                "signal": bash_signal,
                "fd9_holder_after_signal": "control-python",
                "control_python_ppid_after_bash_term": python_current["ppid"],
                "surviving_processes": ["control-python", "docker-adapter"],
                "contender_exit_code": competitor_code,
                "contender_reason": "CONTROL_LOCK_BUSY",
            }
        else:
            python_signal = _signal_exact_process(control_python, signal.SIGKILL)
            shell_outcome = _wait_process_quiescence(
                root_record,
                timeout=5,
                owned_process=owner,
            )
            assert shell_outcome == "GONE"
            assert _assert_registered_process_identity(control_python) is None
            adapter_current = _assert_registered_process_identity(adapter)
            assert adapter_current is not None
            holders_after_interruption = _lock_holders(LOCK_PATH)
            assert holders_after_interruption == []
            bash_evidence = {
                "signal": "SIGKILL",
                "bash_after_python_exit": shell_outcome,
                "surviving_processes": ["docker-adapter"],
                "trace_count_at_interruption": first_trace_count,
            }

        adapter_orphan = _assert_registered_process_identity(adapter)
        assert adapter_orphan is not None and adapter_orphan["ppid"] == 1
        barrier.release()
        adapter_outcome = _wait_process_quiescence(adapter, timeout=5)
        if adapter_outcome != "GONE":
            adapter_cleanup = _signal_exact_process(adapter, signal.SIGTERM)
        else:
            adapter_cleanup = {"signal": "NONE", "already_gone": True, "escalated": False}
        assert (
            _current_process_record(
                int(control_python["pid"]),
                expected_starttime=int(control_python["starttime"]),
            )
            is None
        )
        assert (
            _current_process_record(
                int(adapter["pid"]),
                expected_starttime=int(adapter["starttime"]),
            )
            is None
        )
        assert (
            _current_process_record(
                int(root_record["pid"]),
                expected_starttime=int(root_record["starttime"]),
            )
            is None
        )
        assert _lock_holders(LOCK_PATH) == []

        marker_after_interruption = json.loads(GATE_PATH.read_text(encoding="utf-8"))
        assert marker_after_interruption.get("phase") == "CONTROL_APPLY_STARTED"
        marker_bytes_after_interruption = GATE_PATH.read_bytes()

        _install_docker_plan(context, _control_steps(package_root, "status"))
        status_started = time.monotonic()
        status_process = _start_script(wrapper, ["status"], package_root)
        status_code, status_output = _finish_process(
            status_process,
            timeout=_remaining_deadline(status_started, 20),
        )
        status_trace = _read_trace()
        assert status_code == 0
        assert "CODE: STATUS_OK" in status_output
        assert len(status_trace) == 4
        assert GATE_PATH.read_bytes() == marker_bytes_after_interruption

        _install_docker_plan(context, _control_steps(package_root, "disable"))
        retry_started = time.monotonic()
        retry = _start_script(
            wrapper,
            ["disable", "--reason", "WINDOW_END"],
            package_root,
        )
        retry_code, retry_output = _finish_process(
            retry,
            timeout=_remaining_deadline(retry_started, 185),
        )
        retry_trace = _read_trace()
        assert retry_code != 0
        assert "CODE: RESIDUAL_GATE_BLOCKED" in retry_output
        assert retry_trace == []
        marker_after_retry = json.loads(GATE_PATH.read_text(encoding="utf-8"))
        assert marker_after_retry.get("phase") == "CONTROL_APPLY_STARTED"
        assert GATE_PATH.read_bytes() == marker_bytes_after_interruption

        _write_case_evidence(
            tmp_path / ("fe01220-r1-l3-" + target + ".json"),
            {
                "schema": "fe01220-r1-linux-case-evidence-v1",
                "run_id": context.run_id,
                "profile": "A",
                "source_commit": FROZEN_SOURCE_SHA,
                "case": "L3-exact-process-interruption",
                "scenario": target,
                "entrypoint": "proxmox-refresh-control.sh disable",
                "host_inspect_init_enabled": True,
                "external_commands": "EXTERNAL_COMMANDS_STUBBED",
                "processes": [
                    {key: row[key] for key in ("role", "pid", "ppid", "pgid", "sid", "starttime")}
                    for row in (root_record, control_python, adapter)
                ],
                "marker_before_interruption": marker_before,
                "initial_lock_holders": initial_lock_holders,
                "lock_holders_after_interruption": holders_after_interruption,
                "initial_docker_trace": first_trace,
                "bash_interruption": bash_evidence,
                "python_interruption": python_signal,
                "docker_adapter_ppid_after_control_python_exit": adapter_orphan["ppid"],
                "docker_adapter_cleanup": adapter_cleanup,
                "marker_after_interruption": "CONTROL_APPLY_STARTED",
                "residual_status_exit_code": status_code,
                "residual_status_docker_calls": len(status_trace),
                "status_preserved_marker": True,
                "status_docker_trace": status_trace,
                "retry_exit_code": retry_code,
                "retry_reason": "RESIDUAL_GATE_BLOCKED",
                "retry_docker_calls": len(retry_trace),
                "marker_retained_after_retry": True,
                "container_must_be_destroyed": True,
                "elapsed_seconds": round(time.monotonic() - started, 3),
                "harness_result": "PASS",
            },
        )
    finally:
        if owner is not None:
            _cleanup_registered_processes(owner, barrier, registered)
        else:
            barrier.release()
            barrier.close()
