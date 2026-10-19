#!/usr/bin/env bash
set -uo pipefail
umask 077

ROOT_DIR="$(cd "$(dirname "$BASH_SOURCE")/.." && pwd -P)"
LOCK_PATH="/run/lock/remote-ops-p2-003-proxmox-refresh-control.lock"
HIGH_LOCK_PATH="/run/lock/remote-ops-v2-operations.lock"
CONTROLLER_BINDING=""
if [[ "${1:-}" == "--controller-binding" ]]; then
  [[ $# -ge 3 ]] || { printf 'RESULT: FAIL\nCODE: CONTROL_REQUEST_INVALID\n'; exit 1; }
  CONTROLLER_BINDING="$2"
  shift 2
fi

fixed_failure() {
  printf 'RESULT: FAIL\nCODE: %s\nCONTROL_CODE: NOT_ATTEMPTED\nFENCE_STATE: UNKNOWN\nDRAIN_STATE: NOT_ATTEMPTED\nRESIDUAL_PRESENT: false\n' "$1"
  exit 1
}

[[ "$(id -u)" == 0 ]] || fixed_failure CONTROL_NOT_ROOT
[[ -d /run/lock && ! -L /run/lock ]] || fixed_failure CONTROL_LOCK_LOST

python3 - "$LOCK_PATH" <<'PY'
import os, stat, sys
path = sys.argv[1]
parent = os.path.dirname(path)
directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
parent_fd = -1
lock_fd = -1
try:
    parent_fd = os.open("/", directory_flags)
    root_info = os.fstat(parent_fd)
    if not stat.S_ISDIR(root_info.st_mode) or root_info.st_uid != 0:
        raise SystemExit(2)
    for part in parent.split("/"):
        if not part:
            continue
        child_fd = os.open(part, directory_flags, dir_fd=parent_fd)
        item = os.fstat(child_fd)
        if not stat.S_ISDIR(item.st_mode) or item.st_uid != 0:
            os.close(child_fd)
            raise SystemExit(2)
        if item.st_mode & 0o022 and not item.st_mode & stat.S_ISVTX:
            os.close(child_fd)
            raise SystemExit(2)
        os.close(parent_fd)
        parent_fd = child_fd
    name = os.path.basename(path)
    created = False
    try:
        lock_fd = os.open(
            name,
            os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
            dir_fd=parent_fd,
        )
        created = True
    except FileExistsError:
        lock_fd = os.open(name, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), dir_fd=parent_fd)
    item = os.fstat(lock_fd)
    if (
        not stat.S_ISREG(item.st_mode)
        or item.st_uid != 0
        or stat.S_IMODE(item.st_mode) != 0o600
        or item.st_nlink != 1
    ):
        raise SystemExit(2)
    if created:
        os.fchown(lock_fd, 0, 0)
        os.fsync(lock_fd)
    os.fsync(parent_fd)
except OSError:
    raise SystemExit(2)
finally:
    if lock_fd >= 0:
        os.close(lock_fd)
    if parent_fd >= 0:
        os.close(parent_fd)
PY
create_rc=$?
(( create_rc == 0 )) || fixed_failure CONTROL_LOCK_LOST
exec 9<>"$LOCK_PATH" || fixed_failure CONTROL_LOCK_LOST
flock -n 9 || fixed_failure CONTROL_LOCK_BUSY

python3 - "$ROOT_DIR" "$BASHPID" "$BASH_SOURCE" "$CONTROLLER_BINDING" "$@" <<'PY'
from __future__ import annotations

import fcntl
import hashlib
import importlib.abc
import importlib.util
import json
import os
import re
import signal
import stat
import subprocess
import sys
import time
import types
import uuid
from pathlib import Path
sys.dont_write_bytecode = True

root = Path(sys.argv[1]).resolve()
bash_pid = int(sys.argv[2])
script_path = Path(sys.argv[3])
binding_path = Path(sys.argv[4]) if sys.argv[4] else None
arguments = sys.argv[5:]
binding = None
binding_sha256 = None
lock_path = Path("/run/lock/remote-ops-p2-003-proxmox-refresh-control.lock")
high_lock_path = Path("/run/lock/remote-ops-v2-operations.lock")
parent_lock_fd: int | None = None
parent_journal_path: Path | None = None
gate_parent = Path("/var/lib/remote-ops")
gate_dir = gate_parent / "proxmox-refresh-control"
gate_file = gate_dir / "inflight.json"
attestation_container_path = "/run/remote-ops/proxmox-refresh-control-attestation"
input_paths = [
    ".env",
    "docker-compose.yml",
    "offline-images/MANIFEST.json",
    "offline-images/SOURCE-COMMIT.txt",
    "scripts/proxmox-refresh-control.sh",
    "scripts/proxmox-refresh-env.py",
    "scripts/runtime-env.sh",
    "scripts/ubuntu-deploy.sh",
    "scripts/ubuntu-preflight.sh",
    "scripts/validate-network-policy.py",
]
codes = {
    "CONTROL_NOT_ROOT", "CONTROL_REQUEST_INVALID", "CONTROL_PRECONDITION_CHANGED",
    "CONTROL_LOCK_BUSY", "CONTROL_LOCK_LOST", "CONTROL_INPUT_CHANGED",
    "CONTROL_IMAGE_IDENTITY_INVALID", "CONTROL_WORKER_IDENTITY_UNKNOWN",
    "CONTROL_TIMEOUT", "CONTROL_STATE_UNAVAILABLE", "CONTROL_SCHEMA_UNAVAILABLE",
    "CONTROL_ATTESTATION_REQUIRED", "CONTROL_ATTESTATION_INVALID",
    "CONTROL_REQUEST_CONFLICT", "CONTROL_REJECTED", "CONTROL_ALREADY_ENABLED",
    "CONTROL_CHANGED", "CONTROL_NOOP", "CONTROL_COMMIT_UNKNOWN", "MYSQL_REQUIRED",
    "RESIDUAL_GATE_BLOCKED", "DISABLE_DRAIN_BLOCKED", "DISABLE_DRAIN_PENDING",
    "DISABLE_DRAIN_UNKNOWN", "DISABLE_DRAIN_TIMEOUT", "STATUS_OK",
    "ENABLE_CONFIRMED", "DISABLE_DRAIN_CONFIRMED",
    "CONTROL_ENV_RESTORE_FAILED",
    "CONTROL_HOST_RUNTIME_INVALID", "CONTROL_HOST_PREFLIGHT_FAILED",
    "CONTROL_HOST_SCHEMA_VALIDATOR_UNAVAILABLE",
    "PARENT_JOIN_UNTRUSTED",
}
result = "FAIL"
code = "CONTROL_PRECONDITION_CHANGED"
control_code = "NOT_ATTEMPTED"
fence_state = "UNKNOWN"
drain_state = "NOT_ATTEMPTED"
residual_present = False
code_rank = 0
operation_id = str(uuid.uuid4())
run_dir = Path("/var/lib/remote-ops/native-control-captures") / operation_id
deadline = 0.0
drain_deadline: float | None = None
input_fingerprint = ""
input_metadata = ""
input_snapshot: dict[str, dict[str, object]] = {}
env_helper = None
env_change = None
enable_owned_worker = "UNKNOWN"
source_commit = ""
api_image = ""
api_image_digest = ""
prox_base_url = ""
compose_project = ""
worker_id = "UNKNOWN"
worker_env_state = "UNKNOWN"
worker_valid = False
worker_healthy = False
action = ""
reason = ""
output_sequence = 0
proof_sequence = 0
captures: list[Path] = []
lock_held = True
observation_values: dict[str, object] = {}


def set_code(candidate: str) -> None:
    global code, code_rank
    if candidate not in codes:
        candidate = "CONTROL_PRECONDITION_CHANGED"
    if candidate == "CONTROL_LOCK_LOST":
        rank = 100
    elif candidate == "CONTROL_COMMIT_UNKNOWN":
        rank = 90
    elif candidate in {
        "CONTROL_HOST_RUNTIME_INVALID", "CONTROL_HOST_PREFLIGHT_FAILED",
        "CONTROL_HOST_SCHEMA_VALIDATOR_UNAVAILABLE",
    }:
        rank = 85
    elif candidate.startswith("CONTROL_") and candidate not in {
        "CONTROL_TIMEOUT", "CONTROL_IMAGE_IDENTITY_INVALID",
        "CONTROL_WORKER_IDENTITY_UNKNOWN", "CONTROL_INPUT_CHANGED",
        "CONTROL_LOCK_BUSY", "CONTROL_LOCK_LOST",
    }:
        rank = 80
    elif candidate.startswith("DISABLE_DRAIN_") or candidate == "RESIDUAL_GATE_BLOCKED":
        rank = 60
    else:
        rank = 40
    if rank >= code_rank:
        code, code_rank = candidate, rank


def assert_lock() -> None:
    try:
        item = os.lstat(lock_path)
        held = os.stat(f"/proc/{bash_pid}/fd/9")
        fields = open(f"/proc/{bash_pid}/fdinfo/9", encoding="ascii").read().splitlines()
        match = [line for line in fields if re.match(
            r"^\s*lock:\s+[0-9]+:\s+FLOCK\s+ADVISORY\s+WRITE(?:\s|$)", line
        )]
        if (item.st_dev, item.st_ino) != (held.st_dev, held.st_ino):
            raise OSError
        if item.st_uid != 0 or stat.S_IMODE(item.st_mode) != 0o600 or item.st_nlink != 1:
            raise OSError
        if not stat.S_ISREG(item.st_mode) or stat.S_ISLNK(item.st_mode) or len(match) != 1:
            raise OSError
    except OSError:
        set_code("CONTROL_LOCK_LOST")
        raise RuntimeError("CONTROL_LOCK_LOST") from None
    assert_parent_join()


def assert_parent_join() -> None:
    """Require a kernel-visible inherited high-level lock and journal."""
    if parent_lock_fd is None:
        # The current V2 root is not a standalone mutation authority.  The
        # immutable legacy entrypoint has its own historical window; this
        # root only mutates as a child of a live high-level operation.
        if action in {"enable", "disable"}:
            raise RuntimeError("PARENT_JOIN_UNTRUSTED")
        return
    if parent_journal_path is None or parent_lock_fd < 0:
        raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
    try:
        def trusted_parent_chain(path: Path) -> None:
            if not path.is_absolute():
                raise OSError
            current = Path(path.anchor)
            for part in path.parts[1:]:
                current = current / part
                item = os.lstat(current)
                if not stat.S_ISDIR(item.st_mode) or stat.S_ISLNK(item.st_mode) or item.st_uid != 0:
                    raise OSError
                mode = stat.S_IMODE(item.st_mode)
                if mode & 0o022 and not mode & stat.S_ISVTX:
                    raise OSError

        if bash_pid != os.getppid():
            raise OSError
        high_item = os.lstat(high_lock_path)
        if (
            not stat.S_ISREG(high_item.st_mode)
            or stat.S_ISLNK(high_item.st_mode)
            or high_item.st_uid != 0
            or stat.S_IMODE(high_item.st_mode) != 0o600
            or high_item.st_nlink != 1
        ):
            raise OSError
        lock_item = os.fstat(parent_lock_fd)
        inherited = os.stat(f"/proc/{bash_pid}/fd/{parent_lock_fd}")
        fdinfo = Path(f"/proc/{bash_pid}/fdinfo/{parent_lock_fd}").read_text(encoding="ascii")
        if (
            not stat.S_ISREG(lock_item.st_mode)
            or stat.S_ISLNK(lock_item.st_mode)
            or lock_item.st_uid != 0
            or stat.S_IMODE(lock_item.st_mode) != 0o600
            or lock_item.st_nlink != 1
            or (lock_item.st_dev, lock_item.st_ino) != (high_item.st_dev, high_item.st_ino)
            or (inherited.st_dev, inherited.st_ino) != (high_item.st_dev, high_item.st_ino)
        ):
            raise OSError
        if not re.search(
            r"^lock:\s+[0-9]+:\s+FLOCK\s+ADVISORY\s+WRITE(?:\s|$)",
            fdinfo,
            re.MULTILINE,
        ):
            raise OSError
        trusted_parent_chain(parent_journal_path.parent)
        journal_item = os.lstat(parent_journal_path)
        if (
            not stat.S_ISREG(journal_item.st_mode)
            or stat.S_ISLNK(journal_item.st_mode)
            or journal_item.st_uid != 0
            or journal_item.st_nlink != 1
            or stat.S_IMODE(journal_item.st_mode) != 0o600
        ):
            raise OSError
        payload = json.loads(parent_journal_path.read_text(encoding="utf-8"))
        if (
            not isinstance(payload, dict)
            or not isinstance(payload.get("operation_id"), str)
            or not re.fullmatch(
                r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
                payload["operation_id"],
            )
            or payload.get("phase") in {"COMPLETE", "COMMITTED"}
            or payload.get("status") not in {"IN_PROGRESS", "UNKNOWN", "FINALIZATION_PENDING"}
            or payload.get("kind") not in {None, "config", "deploy", "pve", "owner"}
        ):
            raise OSError
        if parent_journal_path.name != payload["operation_id"] + ".json":
            raise OSError
        bound = payload.get("high_lock_path")
        if bound != str(high_lock_path) or not os.path.samestat(os.stat(high_lock_path), inherited):
            raise OSError
        environment = payload.get("environment")
        if not isinstance(environment, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}", environment
        ):
            raise OSError
        kind = payload.get("kind")
        if kind in {"config", "deploy"}:
            plan = payload.get("plan")
            if not isinstance(plan, dict) or plan.get("kind") != kind:
                raise OSError
            project = plan.get("project")
            version_root = plan.get("version_root")
            source = plan.get("source_commit")
            target = plan.get("target_revision")
            if kind == "deploy" and action == "disable":
                metadata = plan.get("metadata")
                if not isinstance(metadata, dict):
                    raise OSError
                version_root = metadata.get("previous_version_root")
                source = metadata.get("previous_source_commit")
            if (
                not isinstance(project, str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}", project)
                or not isinstance(version_root, str)
                or not os.path.isabs(version_root)
                or os.path.normpath(version_root) != os.path.normpath(str(root))
                or not isinstance(source, str)
                or not re.fullmatch(r"[0-9a-f]{40}", source)
                or not isinstance(target, str)
                or not re.fullmatch(r"[A-Za-z0-9_.-]{1,96}", target)
            ):
                raise OSError
        elif kind == "pve":
            if payload.get("action") not in {"enable", "disable"}:
                raise OSError
        elif payload.get("operation") == "owner-restore":
            if kind != "owner":
                raise OSError
            project = payload.get("project")
            action_name = payload.get("action")
            version_root = payload.get("version_root")
            source = payload.get("source_commit")
            config_revision = payload.get("config_revision")
            if (
                not isinstance(project, str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}", project)
                or action_name not in {"restore-preserve", "restore-off"}
                or not isinstance(version_root, str)
                or not os.path.isabs(version_root)
                or os.path.normpath(version_root) != os.path.normpath(str(root))
                or not isinstance(source, str)
                or not re.fullmatch(r"[0-9a-f]{40}", source)
                or not isinstance(config_revision, str)
                or not re.fullmatch(r"[A-Za-z0-9_.-]{1,96}", config_revision)
                or payload.get("revision") != config_revision
                or type(payload.get("target_enabled")) is not bool
                or not re.fullmatch(r"[0-9a-f]{64}", str(payload.get("before_sha256", "")))
                or not re.fullmatch(r"[0-9a-f]{64}", str(payload.get("target_sha256", "")))
            ):
                raise OSError
            if project != (env_value("COMPOSE_PROJECT_NAME") or "remote-ops-p2-003"):
                raise OSError
        else:
            raise OSError
        if kind != "pve":
            source_path = root / "SOURCE-COMMIT.txt"
            if not source_path.is_file():
                source_path = root / "offline-images" / "SOURCE-COMMIT.txt"
            source_raw, _source_item = read_trusted_path(source_path)
            if source_raw.decode("ascii").strip() != source:
                raise OSError
    except (OSError, UnicodeError, ValueError, TypeError, json.JSONDecodeError):
        raise RuntimeError("CONTROL_PRECONDITION_CHANGED") from None


def new_capture() -> Path:
    global output_sequence
    assert_lock()
    output_sequence += 1
    path = run_dir / f"out.{output_sequence}"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    captures.append(path)
    return path


def capture_record(path: Path, value: dict[str, object]) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(value, stream); stream.flush(); os.fsync(stream.fileno())
    fd = open_trusted_directory(path.parent)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def run_external(cap_seconds: float, argv: list[str], *, env: dict[str, str] | None = None,
                 phase: str = "", protocol_kind: str = "", protocol_mode: str = "") -> tuple[int, Path]:
    assert_lock()
    output = new_capture()
    error = output.with_name(output.name + ".stderr")
    error_fd = os.open(error, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    os.close(error_fd)
    parent = json.loads(read_trusted_path(parent_journal_path)[0]) if parent_journal_path else {}
    intent = {"argv": argv, "native_invocation_id": operation_id, "action": action,
              "material_root": str(root), "source_commit": source_commit,
              "phase": phase or action, "parent_phase": parent.get("schema_phase", parent.get("phase")),
              "protocol_kind": protocol_kind, "protocol_mode": protocol_mode,
              "plan_sha256": hashlib.sha256((json.dumps(parent.get("plan", {}), sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode()).hexdigest(),
              "parent_journal": str(parent_journal_path) if parent_journal_path else None,
              "parent_fd": parent_lock_fd, "high_lock_path": str(high_lock_path),
              "control_lock_path": str(lock_path), "control_fd": 9, "issued_at_ns": time.time_ns()}
    record = output.with_name(output.name + ".intent.json")
    capture_record(record, intent)
    now = time.monotonic()
    remaining = deadline - now
    if drain_deadline is not None:
        remaining = min(remaining, drain_deadline - now)
    timeout = min(cap_seconds, remaining)
    if timeout <= 0:
        rc = 124
        result = output.with_name(output.name + ".result.json")
        capture_record(result, {"exit": rc, "timeout": True, "started": False,
                       "stdout": str(output), "stderr": str(error),
                       "stdout_sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
                       "stderr_sha256": hashlib.sha256(error.read_bytes()).hexdigest(),
                       "ended_at_ns": time.time_ns()})
        return rc, output
    child_env = {
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "HOME": "/root",
        "LANG": "C.UTF-8",
    }
    if env:
        child_env.update(env)
    try:
        with output.open("wb") as stream, error.open("wb") as error_stream:
            child = subprocess.Popen(
                argv, stdin=subprocess.DEVNULL, stdout=stream, stderr=error_stream,
                start_new_session=True, close_fds=True, env=child_env,
            )
            try:
                rc = child.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(child.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    child.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    try:
                        child.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        pass
                rc = 124
            stream.flush(); os.fsync(stream.fileno())
            error_stream.flush(); os.fsync(error_stream.fileno())
    except OSError:
        rc = 127
    result = output.with_name(output.name + ".result.json")
    capture_record(result, {"exit": rc, "timeout": rc == 124, "stdout": str(output), "stderr": str(error),
                   "stdout_sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
                   "stderr_sha256": hashlib.sha256(error.read_bytes()).hexdigest(),
                   "ended_at_ns": time.time_ns()})
    assert_lock()
    return rc, output


def host_runtime_snapshot() -> dict[str, object]:
    """Bind the host validator to the trusted lexical interpreter, including venv links."""
    objects: dict[str, tuple[object, ...]] = {}

    def directories(path: Path) -> None:
        for directory in reversed([path, *path.parents]):
            fd = open_trusted_directory(directory)
            try:
                info = os.fstat(fd)
                if info.st_mode & 0o022:
                    raise RuntimeError("CONTROL_HOST_RUNTIME_INVALID")
                objects[str(directory)] = (
                    info.st_dev, info.st_ino, info.st_uid, info.st_gid,
                    stat.S_IMODE(info.st_mode),
                )
            finally:
                os.close(fd)

    def entry(path: Path):
        directories(path.parent)
        fd = open_trusted_directory(path.parent)
        try:
            info = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
            target = os.readlink(path.name, dir_fd=fd) if stat.S_ISLNK(info.st_mode) else None
            objects[str(path)] = (
                info.st_dev, info.st_ino, info.st_uid, info.st_gid, info.st_mode,
                info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns, target,
            )
            return info, target
        finally:
            os.close(fd)

    try:
        if os.name != "posix" or os.geteuid() != 0:
            raise RuntimeError("CONTROL_HOST_RUNTIME_INVALID")
        executable, prefix = Path(sys.executable), Path(sys.prefix)
        if (
            not executable.is_absolute() or not prefix.is_absolute()
            or ".." in executable.parts or ".." in prefix.parts
            or executable.parent != prefix / "bin"
        ):
            raise RuntimeError("CONTROL_HOST_RUNTIME_INVALID")
        directories(prefix)
        directories(executable.parent)
        def interpreter(path: Path) -> tuple[int, int]:
            current = path
            visited: set[str] = set()
            while True:
                if str(current) in visited:
                    raise RuntimeError("CONTROL_HOST_RUNTIME_INVALID")
                visited.add(str(current))
                info, target = entry(current)
                if info.st_uid != 0:
                    raise RuntimeError("CONTROL_HOST_RUNTIME_INVALID")
                if target is not None:
                    if not target or ".." in Path(target).parts:
                        raise RuntimeError("CONTROL_HOST_RUNTIME_INVALID")
                    destination = Path(target)
                    if not destination.is_absolute():
                        destination = current.parent / destination
                    current = Path(os.path.normpath(destination))
                    continue
                if (
                    not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022
                    or not info.st_mode & 0o111
                ):
                    raise RuntimeError("CONTROL_HOST_RUNTIME_INVALID")
                return info.st_dev, info.st_ino

        if interpreter(executable) != interpreter(executable.parent / "python3"):
            raise RuntimeError("CONTROL_HOST_RUNTIME_INVALID")
        if sys.prefix != sys.base_prefix:
            info, target = entry(prefix / "pyvenv.cfg")
            if (
                target is not None or not stat.S_ISREG(info.st_mode)
                or info.st_uid != 0 or info.st_nlink != 1 or info.st_mode & 0o022
            ):
                raise RuntimeError("CONTROL_HOST_RUNTIME_INVALID")
        return {
            "executable": str(executable), "prefix": str(prefix),
            "base_prefix": sys.base_prefix, "bin": str(executable.parent),
            "objects": objects,
        }
    except (OSError, ValueError, TypeError, RuntimeError):
        raise RuntimeError("CONTROL_HOST_RUNTIME_INVALID") from None


def host_runtime_environment(snapshot: dict[str, object]) -> dict[str, str]:
    return {
        "PATH": str(snapshot["bin"]) + ":/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "HOME": "/root", "LANG": "C.UTF-8",
        "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1",
    }


def host_preflight_failure_code(output: Path) -> str:
    try:
        lines = output.read_bytes().splitlines()
    except OSError:
        return "CONTROL_HOST_PREFLIGHT_FAILED"
    if b"FE012_21_PREFLIGHT=FAIL REASON=SCHEMA_VALIDATOR_UNAVAILABLE" in lines:
        return "CONTROL_HOST_SCHEMA_VALIDATOR_UNAVAILABLE"
    return "CONTROL_HOST_PREFLIGHT_FAILED"


def _check_private_runtime_directory(info: os.stat_result) -> None:
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o700:
        raise RuntimeError("CONTROL_PRECONDITION_CHANGED")


def _check_trusted_directory(info: os.stat_result) -> None:
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_uid != 0:
        raise RuntimeError("CONTROL_INPUT_CHANGED")
    if info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX:
        raise RuntimeError("CONTROL_INPUT_CHANGED")


def open_trusted_directory(path: Path) -> int:
    if os.name == "nt":
        info = os.stat(path)
        if not stat.S_ISDIR(info.st_mode):
            raise RuntimeError("CONTROL_INPUT_CHANGED")
        return os.open(path, os.O_RDONLY)
    if not path.is_absolute():
        raise RuntimeError("CONTROL_INPUT_CHANGED")
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open("/", flags)
    try:
        _check_trusted_directory(os.fstat(fd))
        for part in path.parts[1:]:
            if part in {"", ".", ".."}:
                raise RuntimeError("CONTROL_INPUT_CHANGED")
            next_fd = os.open(part, flags, dir_fd=fd)
            try:
                _check_trusted_directory(os.fstat(next_fd))
            except BaseException:
                os.close(next_fd)
                raise
            os.close(fd)
            fd = next_fd
        return fd
    except BaseException:
        os.close(fd)
        raise


def read_trusted_path(
    path: Path, *, exact_mode: int | None = None, exact_parent_mode: int | None = None
) -> tuple[bytes, os.stat_result]:
    if os.name == "nt":
        item = os.lstat(path)
        if not stat.S_ISREG(item.st_mode) or stat.S_ISLNK(item.st_mode):
            raise RuntimeError("CONTROL_INPUT_CHANGED")
        if exact_mode is not None and stat.S_IMODE(item.st_mode) != exact_mode:
            raise RuntimeError("CONTROL_INPUT_CHANGED")
        return path.read_bytes(), item
    parent_fd = open_trusted_directory(path.parent)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        parent_info = os.fstat(parent_fd)
        if exact_parent_mode is not None and stat.S_IMODE(parent_info.st_mode) != exact_parent_mode:
            raise RuntimeError("CONTROL_INPUT_CHANGED")
        fd = os.open(path.name, flags, dir_fd=parent_fd)
    finally:
        os.close(parent_fd)
    try:
        before = os.fstat(fd)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != 0
            or before.st_nlink != 1
            or before.st_mode & 0o022
        ):
            raise RuntimeError("CONTROL_INPUT_CHANGED")
        if exact_mode is not None and stat.S_IMODE(before.st_mode) != exact_mode:
            raise RuntimeError("CONTROL_INPUT_CHANGED")
        chunks: list[bytes] = []
        while True:
            chunk = os.read(fd, 1024 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
        after = os.fstat(fd)
        before_signature = (
            before.st_dev, before.st_ino, before.st_uid, before.st_gid, before.st_mode,
            before.st_nlink, before.st_size, before.st_mtime_ns,
        )
        after_signature = (
            after.st_dev, after.st_ino, after.st_uid, after.st_gid, after.st_mode,
            after.st_nlink, after.st_size, after.st_mtime_ns,
        )
        if before_signature != after_signature:
            raise RuntimeError("CONTROL_INPUT_CHANGED")
        return b"".join(chunks), after
    finally:
        os.close(fd)


def read_trusted_input(relative: str) -> tuple[bytes, os.stat_result]:
    candidate = Path(relative)
    if candidate.is_absolute() or ".." in candidate.parts or relative not in input_paths:
        raise RuntimeError("CONTROL_INPUT_CHANGED")
    return read_trusted_path(root / candidate)


def env_value(key: str) -> str:
    contents, _metadata = read_trusted_input(".env")
    helper_raw, _helper_metadata = read_trusted_input("scripts/proxmox-refresh-env.py")
    module = types.ModuleType("remote_ops_control_env_parser")
    try:
        exec(
            compile(
                helper_raw,
                str(root / "scripts/proxmox-refresh-env.py"),
                "exec",
            ),
            module.__dict__,
        )
        parser = module.__dict__["parse_env"]
        values = parser(contents.decode("utf-8"))
    except (KeyError, TypeError, UnicodeError, RuntimeError, ValueError):
        raise RuntimeError("CONTROL_INPUT_CHANGED") from None
    if not isinstance(values, dict) or any(
        not isinstance(name, str) or not isinstance(value, str)
        for name, value in values.items()
    ):
        raise RuntimeError("CONTROL_INPUT_CHANGED")
    return values.get(key, "")


def collect_inputs() -> dict[str, dict[str, object]]:
    records = {}
    for relative in sorted(input_paths):
        raw, item = read_trusted_input(relative)
        parent = os.stat((root / relative).parent, follow_symlinks=False)
        records[relative] = {
            "sha256": hashlib.sha256(raw).hexdigest(),
            "identity": (item.st_dev, item.st_ino, item.st_uid, item.st_gid,
                         stat.S_IMODE(item.st_mode), item.st_nlink, item.st_size, item.st_mtime_ns),
            "parent": (parent.st_dev, parent.st_ino, parent.st_uid, parent.st_gid,
                       stat.S_IMODE(parent.st_mode)),
        }
    return records


def fingerprints(records) -> tuple[str, str]:
    contents: list[list[str]] = []
    metadata: list[list[object]] = []
    for relative in sorted(records):
        item = records[relative]
        contents.append([relative, item["sha256"]])
        metadata.append([relative, *item["identity"], *item["parent"]])
    canonical = json.dumps(contents, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    meta = json.dumps(metadata, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest(), hashlib.sha256(meta).hexdigest()


def compute_inputs() -> tuple[str, str]:
    return fingerprints(collect_inputs())


def initialize_inputs() -> None:
    global input_fingerprint, input_metadata, input_snapshot
    input_snapshot = collect_inputs()
    input_fingerprint, input_metadata = fingerprints(input_snapshot)


def assert_inputs() -> None:
    global input_fingerprint, input_metadata
    current_fp, current_meta = compute_inputs()
    if current_fp != input_fingerprint or current_meta != input_metadata:
        raise RuntimeError("CONTROL_INPUT_CHANGED")
    if binding_path is not None and hashlib.sha256(binding_path.read_bytes()).hexdigest() != binding_sha256:
        raise RuntimeError("CONTROL_INPUT_CHANGED")


def load_env_helper():
    global env_helper
    assert_inputs()
    raw, item = read_trusted_input("scripts/proxmox-refresh-env.py")
    bound = input_snapshot.get("scripts/proxmox-refresh-env.py")
    identity = (item.st_dev, item.st_ino, item.st_uid, item.st_gid,
                stat.S_IMODE(item.st_mode), item.st_nlink, item.st_size, item.st_mtime_ns)
    if not bound or bound["sha256"] != hashlib.sha256(raw).hexdigest() or bound["identity"] != identity:
        raise RuntimeError("CONTROL_INPUT_CHANGED")
    module = types.ModuleType("remote_ops_control_env")
    exec(compile(raw, str(root / "scripts/proxmox-refresh-env.py"), "exec"), module.__dict__)
    assert_inputs()
    env_helper = module
    return module


def rebind_env(expected) -> None:
    global input_fingerprint, input_metadata, input_snapshot
    assert_lock()
    if not input_snapshot or env_helper is None or env_change is None:
        raise RuntimeError("CONTROL_INPUT_CHANGED")
    if expected != env_change["after"] or expected["raw"] not in {
        env_change["before"]["raw"], env_change["target"]
    }:
        raise RuntimeError("CONTROL_INPUT_CHANGED")
    if env_helper.snapshot(root / ".env") != expected:
        raise RuntimeError("CONTROL_INPUT_CHANGED")
    records = collect_inputs()
    for relative, original in input_snapshot.items():
        if relative != ".env" and records.get(relative) != original:
            raise RuntimeError("CONTROL_INPUT_CHANGED")
    exact = {"sha256": hashlib.sha256(expected["raw"]).hexdigest(),
             "identity": expected["identity"], "parent": expected["parents"][-1]}
    if records.get(".env") != exact:
        raise RuntimeError("CONTROL_INPUT_CHANGED")
    input_snapshot = {**input_snapshot, ".env": exact}
    input_fingerprint, input_metadata = fingerprints(input_snapshot)
    assert_inputs()


def inflight_record(
    phase: str,
    *,
    service: str = "proxmox-refresh-worker",
    container_id: str = "UNKNOWN",
    result_code: str = "CONTROL_OPERATION_IN_PROGRESS",
) -> dict[str, object]:
    return {
        "version": 2,
        "invocation_id": operation_id,
        "action": action,
        "source_commit": source_commit or "UNKNOWN",
        "image": api_image or "UNKNOWN",
        "image_id": api_image_digest or "UNKNOWN",
        "compose_project": compose_project or "UNKNOWN",
        "service": service,
        "container_id": container_id,
        "phase": phase,
        "result_code": result_code,
    }


def _valid_inflight_record(payload: object) -> bool:
    expected = {
        "version", "invocation_id", "action", "source_commit", "image",
        "image_id", "compose_project", "service", "container_id", "phase",
        "result_code",
    }
    if not isinstance(payload, dict) or set(payload) != expected:
        return False
    source = payload.get("source_commit")
    image = payload.get("image")
    image_id = payload.get("image_id")
    project = payload.get("compose_project")
    container = payload.get("container_id")
    phases = {
        "ENV_WRITE_STARTED", "ENV_RESTORE_STARTED",
        "WORKER_RECREATE_STARTED", "CONTROL_APPLY_STARTED", "WORKER_STOP_STARTED",
        "SETTLE_STARTED", "DRAIN_INSPECT_STARTED",
    }
    valid_results = codes | {"CONTROL_OPERATION_IN_PROGRESS", "CONTROL_OPERATION_UNKNOWN"}
    return (
        type(payload.get("version")) is int
        and payload["version"] == 2
        and isinstance(payload.get("invocation_id"), str)
        and bool(re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", payload["invocation_id"]))
        and payload.get("action") in {"enable", "disable"}
        and isinstance(source, str)
        and (source == "UNKNOWN" or bool(re.fullmatch(r"[0-9a-f]{40}", source)))
        and isinstance(image, str)
        and (image == "UNKNOWN" or bool(re.fullmatch(r"remote-ops/api:[A-Za-z0-9][A-Za-z0-9._-]{0,127}", image)))
        and isinstance(image_id, str)
        and (image_id == "UNKNOWN" or bool(re.fullmatch(r"sha256:[0-9a-f]{64}", image_id)))
        and isinstance(project, str)
        and (project == "UNKNOWN" or bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}", project)))
        and payload.get("service") in {"proxmox-refresh-worker", "admin-cli"}
        and isinstance(container, str)
        and (container in {"UNKNOWN", "NONE"} or bool(re.fullmatch(r"[0-9a-f]{12,64}", container)))
        and payload.get("phase") in phases
        and payload.get("result_code") in valid_results
    )


def _read_gate_payload() -> dict[str, object]:
    raw, _metadata = read_trusted_path(
        gate_file, exact_mode=0o600, exact_parent_mode=0o700
    )
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError):
        raise RuntimeError("CONTROL_PRECONDITION_CHANGED") from None
    if not _valid_inflight_record(payload):
        raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
    return payload


def gate_state() -> str:
    try:
        _read_gate_payload()
        return "PRESENT"
    except FileNotFoundError:
        return "ABSENT"
    except (OSError, RuntimeError, ValueError, TypeError):
        return "MALFORMED"


def ensure_gate_directory() -> None:
    assert_lock()
    if os.name == "nt":
        gate_parent.mkdir(parents=True, exist_ok=True)
        gate_dir.mkdir(mode=0o700, exist_ok=True)
        if gate_parent.is_symlink() or gate_dir.is_symlink():
            raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
        return
    parent_fd = open_trusted_directory(Path("/var/lib"))
    directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        for name, mode, exact_mode in (
            ("remote-ops", 0o755, None),
            ("proxmox-refresh-control", 0o700, 0o700),
        ):
            try:
                child_fd = os.open(name, directory_flags, dir_fd=parent_fd)
            except FileNotFoundError:
                os.mkdir(name, mode, dir_fd=parent_fd)
                os.fsync(parent_fd)
                child_fd = os.open(name, directory_flags, dir_fd=parent_fd)
            try:
                child_info = os.fstat(child_fd)
                _check_trusted_directory(child_info)
                if exact_mode is not None and stat.S_IMODE(child_info.st_mode) != exact_mode:
                    raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
            except BaseException:
                os.close(child_fd)
                raise
            os.close(parent_fd)
            parent_fd = child_fd
    finally:
        os.close(parent_fd)
    assert_lock()


def write_gate(
    phase: str,
    *,
    service: str | None = None,
    container_id: str | None = None,
    result_code: str = "CONTROL_OPERATION_IN_PROGRESS",
    verify_inputs: bool = True,
) -> None:
    global residual_present
    assert_lock()
    if verify_inputs and input_fingerprint:
        assert_inputs()
    ensure_gate_directory()
    current = gate_state()
    if current not in {"ABSENT", "PRESENT"}:
        raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
    if current == "PRESENT":
        previous = _read_gate_payload()
        if previous.get("invocation_id") != operation_id or previous.get("action") != action:
            raise RuntimeError("RESIDUAL_GATE_BLOCKED")
    if service is None:
        service = "proxmox-refresh-worker" if phase != "DRAIN_INSPECT_STARTED" else "admin-cli"
    if container_id is None:
        container_id = worker_id if service == "proxmox-refresh-worker" and worker_valid else "UNKNOWN"
    payload = inflight_record(
        phase,
        service=service,
        container_id=container_id,
        result_code=result_code,
    )
    if not _valid_inflight_record(payload):
        raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
    directory_fd = open_trusted_directory(gate_dir)
    temporary_name = ".inflight." + uuid.uuid4().hex
    fd = -1
    try:
        directory_info = os.fstat(directory_fd)
        if stat.S_IMODE(directory_info.st_mode) != 0o700:
            raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
        fd = os.open(
            temporary_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
            dir_fd=directory_fd,
        )
        os.fchown(fd, 0, 0)
        with os.fdopen(fd, "w", encoding="utf-8", closefd=False) as stream:
            stream.write(json.dumps(payload, sort_keys=True, separators=(",", ":")))
            stream.flush()
            os.fsync(stream.fileno())
        os.close(fd)
        fd = -1
        os.replace(
            temporary_name,
            gate_file.name,
            src_dir_fd=directory_fd,
            dst_dir_fd=directory_fd,
        )
        os.fsync(directory_fd)
    finally:
        if fd >= 0:
            os.close(fd)
        try:
            os.unlink(temporary_name, dir_fd=directory_fd)
        except FileNotFoundError:
            pass
        os.close(directory_fd)
    assert_lock()
    residual_present = True


def update_gate_result(result_code: str) -> None:
    payload = _read_gate_payload()
    write_gate(
        str(payload["phase"]),
        service=str(payload["service"]),
        container_id=str(payload["container_id"]),
        result_code=result_code,
        verify_inputs=False,
    )


def clear_gate() -> None:
    global residual_present
    assert_lock()
    payload = _read_gate_payload()
    if payload.get("invocation_id") != operation_id or payload.get("action") != action:
        raise RuntimeError("RESIDUAL_GATE_BLOCKED")
    directory_fd = open_trusted_directory(gate_dir)
    try:
        directory_info = os.fstat(directory_fd)
        if stat.S_IMODE(directory_info.st_mode) != 0o700:
            raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
        item = os.stat(gate_file.name, dir_fd=directory_fd, follow_symlinks=False)
        if (
            not stat.S_ISREG(item.st_mode)
            or item.st_uid != 0
            or stat.S_IMODE(item.st_mode) != 0o600
            or item.st_nlink != 1
        ):
            raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
        os.unlink(gate_file.name, dir_fd=directory_fd)
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)
    assert_lock()
    residual_present = False


def compose_prefix() -> list[str]:
    return [
        "docker", "compose", "--project-name", compose_project,
        "--project-directory", str(root), "--env-file", str(root / ".env"),
        "-f", str(root / "docker-compose.yml"),
    ]


def validate_admin_mapping() -> None:
    services: dict[str, str] = {}
    current = ""
    compose_text, _metadata = read_trusted_input("docker-compose.yml")
    for line in compose_text.decode("utf-8").splitlines():
        match = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
        if match:
            current = match.group(1)
            continue
        if current in {"api", "admin-cli"}:
            image_match = re.match(r"^    image:\s*(.*?)\s*$", line)
            if image_match:
                if current in services:
                    raise RuntimeError("CONTROL_IMAGE_IDENTITY_INVALID")
                services[current] = image_match.group(1).strip("\"'")
    expected_image = "${API_IMAGE:?set API_IMAGE}"
    if (
        set(services) != {"api", "admin-cli"}
        or services["api"] != expected_image
        or services["admin-cli"] != expected_image
    ):
        raise RuntimeError("CONTROL_IMAGE_IDENTITY_INVALID")
    if not re.fullmatch(r"remote-ops/api:[A-Za-z0-9][A-Za-z0-9._-]{0,127}", api_image):
        raise RuntimeError("CONTROL_IMAGE_IDENTITY_INVALID")


def load_identity() -> None:
    global source_commit, api_image, api_image_digest, prox_base_url
    global compose_project

    def assert_bound_inputs() -> None:
        if input_fingerprint:
            assert_inputs()

    compose_project = env_value("COMPOSE_PROJECT_NAME") or "remote-ops-p2-003"
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}", compose_project):
        raise RuntimeError("CONTROL_IMAGE_IDENTITY_INVALID")
    source_bytes, _metadata = read_trusted_input("offline-images/SOURCE-COMMIT.txt")
    source_commit = source_bytes.decode("ascii").strip()
    if not re.fullmatch(r"[0-9a-f]{40}", source_commit):
        raise RuntimeError("CONTROL_IMAGE_IDENTITY_INVALID")
    configured_commit = env_value("FE012_21_IMAGE_REVISION")
    if not re.fullmatch(r"[0-9a-f]{40}", configured_commit) or configured_commit != source_commit:
        raise RuntimeError("CONTROL_IMAGE_IDENTITY_INVALID")
    api_image = env_value("API_IMAGE")
    validate_admin_mapping()
    manifest_bytes, _metadata = read_trusted_input("offline-images/MANIFEST.json")
    try:
        manifest = json.loads(manifest_bytes.decode("utf-8"))
    except (UnicodeError, ValueError):
        raise RuntimeError("CONTROL_IMAGE_IDENTITY_INVALID") from None
    if not isinstance(manifest, list):
        raise RuntimeError("CONTROL_IMAGE_IDENTITY_INVALID")
    manifest_entries = [
        entry for entry in manifest
        if isinstance(entry, dict) and entry.get("image") == api_image
    ]
    if len(manifest_entries) != 1:
        raise RuntimeError("CONTROL_IMAGE_IDENTITY_INVALID")
    manifest_entry = manifest_entries[0]
    manifest_image_id = manifest_entry.get("image_id")
    if (
        manifest_entry.get("source_commit") != source_commit
        or not isinstance(manifest_image_id, str)
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", manifest_image_id)
    ):
        raise RuntimeError("CONTROL_IMAGE_IDENTITY_INVALID")
    prox_base_url = env_value("APP_PROXMOX_API_BASE_URL")
    offline_dir = env_value("OFFLINE_IMAGE_DIR") or "offline-images"
    if Path(offline_dir).is_absolute() or Path(offline_dir).parts != ("offline-images",):
        raise RuntimeError("CONTROL_IMAGE_IDENTITY_INVALID")
    assert_bound_inputs()
    rc, output = run_external(
        5, compose_prefix() + ["--profile", "admin", "config", "--format", "json"]
    )
    if rc != 0:
        raise RuntimeError("CONTROL_IMAGE_IDENTITY_INVALID")
    try:
        resolved_compose = json.loads(output.read_text(encoding="utf-8"))
        services = resolved_compose["services"]
        resolved_images = {
            name: services[name]["image"] for name in ("api", "admin-cli")
        }
    except (OSError, ValueError, KeyError, TypeError):
        raise RuntimeError("CONTROL_IMAGE_IDENTITY_INVALID") from None
    if resolved_images != {"api": api_image, "admin-cli": api_image}:
        raise RuntimeError("CONTROL_IMAGE_IDENTITY_INVALID")
    assert_bound_inputs()
    rc, output = run_external(5, ["docker", "image", "inspect", "--format", "{{.Id}}", api_image])
    if rc != 0:
        raise RuntimeError("CONTROL_IMAGE_IDENTITY_INVALID")
    api_image_digest = output.read_text(encoding="ascii").strip()
    if (
        not re.fullmatch(r"sha256:[0-9a-f]{64}", api_image_digest)
        or api_image_digest != manifest_image_id
    ):
        raise RuntimeError("CONTROL_IMAGE_IDENTITY_INVALID")
    assert_bound_inputs()
    rc, output = run_external(5, ["docker", "image", "inspect", "--format", '{{index .Config.Labels "org.opencontainers.image.revision"}}', api_image])
    if rc != 0 or output.read_text(encoding="ascii").strip() != source_commit:
        raise RuntimeError("CONTROL_IMAGE_IDENTITY_INVALID")
    assert_bound_inputs()


def enumerate_worker() -> bool:
    global worker_id, worker_env_state, worker_valid, worker_healthy
    worker_id, worker_env_state, worker_valid = "UNKNOWN", "UNKNOWN", False
    worker_healthy = False
    rc, output = run_external(5, compose_prefix() + ["ps", "-aq", "proxmox-refresh-worker"])
    if rc != 0:
        return False
    ids = [line.strip() for line in output.read_text(encoding="ascii").splitlines() if line.strip()]
    if not ids:
        worker_id, worker_env_state, worker_valid = "NONE", "STOPPED", True
        return True
    if len(ids) != 1 or not re.fullmatch(r"[0-9a-f]{12,64}", ids[0]):
        return False
    rc, output = run_external(5, ["docker", "inspect", ids[0]])
    if rc != 0:
        return False
    try:
        rows = json.loads(output.read_text(encoding="utf-8"))
        if not isinstance(rows, list) or len(rows) != 1:
            return False
        row, = rows
        config, state = row["Config"], row["State"]["Status"]
        environment = [
            item.split("=", 1)[1] for item in config.get("Env", [])
            if item.split("=", 1)[0] == "APP_PROXMOX_BACKGROUND_REFRESH_ENABLED"
        ]
        ident, image = row["Id"], row["Image"]
        labels = config.get("Labels") or {}
        if not re.fullmatch(r"[0-9a-f]{64}", ident):
            return False
        if image not in {api_image_digest, api_image_digest.removeprefix("sha256:")}:
            return False
        if labels.get("org.opencontainers.image.revision") != source_commit:
            return False
        if config.get("Cmd") != ["python", "-m", "app.tasks.proxmox_refresh_scheduler"]:
            return False
        if len(environment) != 1 or state not in {"running", "exited", "created"}:
            return False
        if environment[0] not in {"true", "false"}:
            return False
        if state == "running":
            env_state = "ENABLED" if environment[0] == "true" else "DISABLED" if environment[0] == "false" else "UNKNOWN"
        else:
            env_state = "STOPPED"
        if env_state == "UNKNOWN":
            return False
        if state == "running":
            rc, uid = run_external(5, ["docker", "exec", ident, "id", "-u"])
            if rc != 0 or uid.read_text(encoding="ascii").strip() != "0":
                return False
            worker_healthy = row["State"].get("Health", {}).get("Status") == "healthy"
        worker_id, worker_env_state, worker_valid = ident, env_state, True
        return True
    except (KeyError, TypeError, ValueError, OSError):
        return False


def exact_worker_stopped(expected_worker: str) -> bool:
    return (
        enumerate_worker()
        and worker_id == expected_worker
        and worker_env_state == "STOPPED"
    )


def request_hash(requested: bool) -> str:
    payload = {
        "action": action,
        "api_image_digest": api_image_digest,
        "hash_version": "proxmox-refresh-control-request-v1",
        "reason": reason,
        "requested_enabled": requested,
        "source_commit": source_commit,
        "worker_container_id": worker_id,
        "worker_env_state": worker_env_state,
    }
    if any(ord(char) > 127 for value in payload.values() if isinstance(value, str) for char in value):
        raise RuntimeError("CONTROL_REQUEST_INVALID")
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def create_proof(phase: str, preflight_ok: bool, previous_worker: str, requested: bool) -> Path:
    global proof_sequence
    proof_sequence += 1
    path = run_dir / f"proof.{proof_sequence}"
    payload = {
        "api_image_digest": api_image_digest,
        "action": action,
        "lock_inode": f"{os.stat(lock_path).st_dev}:{os.stat(lock_path).st_ino}",
        "lock_path": str(lock_path),
        "operation_id": operation_id,
        "reason": reason,
        "request_hash": request_hash(requested),
        "source_commit": source_commit,
        "version": "proxmox-refresh-control-attestation-v2",
        "worker_container_id": worker_id,
        "worker_env_state": worker_env_state,
        "phase": phase,
        "invocation_id": operation_id,
        "input_fingerprint": input_fingerprint,
        "preflight_ok": preflight_ok,
        "preflight_worker_id": previous_worker,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    payload["attestation_hash"] = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        os.fchown(fd, 0, 0)
        with os.fdopen(fd, "w", encoding="utf-8", closefd=False) as stream:
            stream.write(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        os.close(fd)
    return path


def parse_cli(
    path: Path, *, kind: str, mode: str = "", action: str = ""
) -> dict[str, str]:
    allowed_codes = {
        "STATUS_OK", "CONTROL_CHANGED", "CONTROL_NOOP", "CONTROL_REJECTED",
        "CONTROL_ALREADY_ENABLED", "CONTROL_REQUEST_CONFLICT", "CONTROL_STATE_UNAVAILABLE",
        "CONTROL_PRECONDITION_CHANGED", "CONTROL_COMMIT_UNKNOWN", "CONTROL_ATTESTATION_REQUIRED",
        "CONTROL_ATTESTATION_INVALID", "CONTROL_SCHEMA_UNAVAILABLE", "MYSQL_REQUIRED",
        "CONTROL_NOT_ROOT", "CONTROL_REQUEST_INVALID", "CONTROL_SCHEMA_OK",
        "ACTIVATION_PREFLIGHT_OK", "FENCE_READ_OK", "DRAIN_SNAPSHOT_OK",
    }
    common = {"RESULT", "CODE", "FENCE_STATE", "DRAIN_STATE"}
    status_fields = {
        "SCHEMA_OK", "DB_TIME_OK", "ENABLED", "TIME_BLOCK", "OWNER_PRESENT",
        "CLAIM_ACTIVE", "PENDING_PRESENT", "CIRCUIT_ACTIVE", "CONSECUTIVE_FAILURES",
        "HEARTBEAT_AGE_SECONDS", "PENDING_DEADLINE_AGE_SECONDS", "LAST_CONTROL_RESULT",
        "LAST_CONTROL_REASON",
    }
    owner_key = "DRAIN_OWNER_ATTESTATION"
    values: dict[str, str] = {}
    allowed_keys = common | (status_fields if kind == "status" else set()) | {owner_key}
    if kind not in {"status", "inspect", "apply"}:
        raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        if ":" not in line:
            raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
        key, value = line.split(":", 1)
        key, value = key.strip(), value.strip()
        if key not in allowed_keys or key in values or not value:
            raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
        values[key] = value
    if not common <= values.keys():
        raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
    if values["RESULT"] not in {"PASS", "FAIL"} or values["CODE"] not in allowed_codes:
        raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
    if values["FENCE_STATE"] not in {"UNKNOWN", "CONFIRMED_TRUE", "CONFIRMED_FALSE"}:
        raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
    if values["DRAIN_STATE"] not in {"NOT_ATTEMPTED", "CONFIRMED", "PENDING", "BLOCKED", "UNKNOWN"}:
        raise RuntimeError("CONTROL_STATE_UNAVAILABLE")

    passed = values["RESULT"] == "PASS"
    success_codes = {
        "STATUS_OK", "CONTROL_CHANGED", "CONTROL_NOOP", "CONTROL_SCHEMA_OK",
        "ACTIVATION_PREFLIGHT_OK", "FENCE_READ_OK", "DRAIN_SNAPSHOT_OK",
    }
    if not passed and (
        values["CODE"] in success_codes or values["DRAIN_STATE"] != "NOT_ATTEMPTED"
    ):
        raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
    if not passed and set(values) - common not in (set(), {owner_key}):
        raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
    if kind == "status":
        if passed:
            if values["CODE"] != "STATUS_OK" or values["DRAIN_STATE"] != "NOT_ATTEMPTED":
                raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
            if set(values) != common | status_fields:
                raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
            bool_fields = {
                "SCHEMA_OK", "DB_TIME_OK", "ENABLED", "TIME_BLOCK", "OWNER_PRESENT",
                "CLAIM_ACTIVE", "PENDING_PRESENT", "CIRCUIT_ACTIVE",
            }
            if any(values[field] not in {"true", "false"} for field in bool_fields):
                raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
            if not re.fullmatch(r"0|[1-9][0-9]*", values["CONSECUTIVE_FAILURES"]):
                raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
            age_pattern = r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?|NONE"
            if any(
                not re.fullmatch(age_pattern, values[field])
                for field in ("HEARTBEAT_AGE_SECONDS", "PENDING_DEADLINE_AGE_SECONDS")
            ):
                raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
            if values["LAST_CONTROL_RESULT"] not in {"NONE", "SUCCESS", "NOOP", "REJECTED"}:
                raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
            if values["LAST_CONTROL_REASON"] not in {
                "NONE", "ACTIVATION_BEGIN", "ACTIVATION_STOP", "WINDOW_END",
                "MAINTENANCE_DISABLE", "EMERGENCY_DISABLE",
            }:
                raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
            expected_fence = "CONFIRMED_TRUE" if values["ENABLED"] == "true" else "CONFIRMED_FALSE"
            if values["FENCE_STATE"] != expected_fence:
                raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
        elif set(values) != common:
            raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
    elif kind == "inspect":
        if mode not in {"schema", "preflight", "fence", "drain"}:
            raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
        if passed:
            expected_code = {
                "schema": "CONTROL_SCHEMA_OK",
                "preflight": "ACTIVATION_PREFLIGHT_OK",
                "fence": "FENCE_READ_OK",
                "drain": "DRAIN_SNAPSHOT_OK",
            }[mode]
            if values["CODE"] != expected_code:
                raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
            if set(values) != common:
                raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
            if mode == "schema" and values["FENCE_STATE"] != "UNKNOWN":
                raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
            if mode == "preflight" and values["FENCE_STATE"] != "CONFIRMED_FALSE":
                raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
            if mode == "fence" and values["FENCE_STATE"] not in {"CONFIRMED_TRUE", "CONFIRMED_FALSE"}:
                raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
            if mode == "drain" and values["DRAIN_STATE"] == "NOT_ATTEMPTED":
                raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
            if mode != "drain" and values["DRAIN_STATE"] != "NOT_ATTEMPTED":
                raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
        elif set(values) != common:
            raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
    else:
        if action not in {"enable", "disable"}:
            raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
        owner = values.get(owner_key)
        if passed:
            expected_fence = "CONFIRMED_TRUE" if action == "enable" else "CONFIRMED_FALSE"
            if (
                values["CODE"] not in {"CONTROL_CHANGED", "CONTROL_NOOP"}
                or values["FENCE_STATE"] != expected_fence
                or values["DRAIN_STATE"] != "NOT_ATTEMPTED"
                or set(values) != (common | ({owner_key} if owner is not None else set()))
                or owner is not None
                and (
                    action != "disable"
                    or not re.fullmatch(r"[0-9a-f]{64}", owner)
                )
            ):
                raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
        elif owner is None:
            if set(values) != common:
                raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
        elif (
            action != "disable"
            or values["CODE"] != "CONTROL_COMMIT_UNKNOWN"
            or values["FENCE_STATE"] != "CONFIRMED_FALSE"
            or values["DRAIN_STATE"] != "NOT_ATTEMPTED"
            or not re.fullmatch(r"[0-9a-f]{64}", owner)
        ):
            raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
    return values


def admin_command(kind: str, *, phase: str = "", previous: str = "NONE",
                  preflight_ok: bool = False, mode: str = "", owner: str = "") -> tuple[int, Path, dict[str, str]]:
    global control_code, drain_state
    requested = action == "enable"
    name = "remote-ops-p2-003-control-" + str(uuid.uuid4())
    argv = compose_prefix() + [
        "--profile", "admin", "run", "--rm", "--pull", "never", "--no-deps", "-T",
        "--name", name, "--label", "org.opencontainers.image.created_by=remote-ops-proxmox-refresh-control",
        "--label", "org.opencontainers.image.invocation=" + operation_id,
    ]
    proof: Path | None = None
    if kind in {"inspect", "apply"}:
        proof = create_proof(phase, preflight_ok, previous, requested)
        environment = {
            "REMOTE_OPS_CONTROL_OPERATION_ID": operation_id,
            "REMOTE_OPS_CONTROL_REQUEST_HASH": request_hash(requested),
            "REMOTE_OPS_CONTROL_SOURCE_COMMIT": source_commit,
            "REMOTE_OPS_CONTROL_API_IMAGE_DIGEST": api_image_digest,
            "REMOTE_OPS_CONTROL_WORKER_CONTAINER_ID": worker_id,
            "REMOTE_OPS_CONTROL_WORKER_ENV_STATE": worker_env_state,
            "REMOTE_OPS_CONTROL_PHASE": phase,
            "REMOTE_OPS_CONTROL_INVOCATION_ID": operation_id,
            "REMOTE_OPS_CONTROL_INPUT_FINGERPRINT": input_fingerprint,
            "REMOTE_OPS_CONTROL_PREFLIGHT_OK": str(preflight_ok).lower(),
            "REMOTE_OPS_CONTROL_PREFLIGHT_WORKER_ID": previous,
            "REMOTE_OPS_CONTROL_ATTESTATION_PATH": attestation_container_path,
        }
        argv += ["-e", "REMOTE_OPS_CONTROL_ACTION=" + action,
                 "-e", "REMOTE_OPS_CONTROL_REASON=" + reason]
        argv += [part for key, value in environment.items() for part in ("-e", key + "=" + value)]
        argv += ["--volume", f"{proof}:{attestation_container_path}:ro",
                 "--volume", f"{lock_path}:{lock_path}:ro"]
    if kind == "scheduler":
        argv += ["-e", "APP_PROXMOX_API_BASE_URL=" + prox_base_url]
        argv += ["--entrypoint", "/usr/local/bin/remote-ops-runtime-env",
                 "admin-cli", "python", "-m", "app.tasks.proxmox_refresh_scheduler", "--settle-only"]
        if owner:
            argv += ["--confirm-stopped-owner", owner]
    elif kind == "status":
        argv += ["--entrypoint", "/usr/local/bin/remote-ops-runtime-env",
                 "admin-cli", "python", "-m", "app.cli", "proxmox-refresh-control", "status"]
    elif kind == "inspect":
        argv += ["--entrypoint", "/usr/local/bin/remote-ops-runtime-env",
                 "admin-cli", "python", "-m", "app.cli", "proxmox-refresh-control",
                 "inspect", "--mode", mode]
    elif kind == "apply":
        argv += ["--entrypoint", "/usr/local/bin/remote-ops-runtime-env",
                 "admin-cli", "python", "-m", "app.cli", "proxmox-refresh-control",
                 action, "--reason", reason]
    else:
        raise RuntimeError("CONTROL_REQUEST_INVALID")
    rc, output = run_external(15, argv, phase=phase or kind, protocol_kind=kind, protocol_mode=mode)
    parsed: dict[str, str] = {}
    if proof is not None:
        try:
            item = os.lstat(proof)
            if stat.S_ISREG(item.st_mode) and not stat.S_ISLNK(item.st_mode) and item.st_uid == 0 and stat.S_IMODE(item.st_mode) == 0o600 and item.st_nlink == 1:
                proof.unlink()
        except OSError:
            raise RuntimeError("CONTROL_ATTESTATION_INVALID") from None
    if rc == 124:
        if kind == "apply":
            control_code = "CONTROL_COMMIT_UNKNOWN"
            raise RuntimeError("CONTROL_COMMIT_UNKNOWN")
        if kind == "scheduler":
            if drain_deadline is not None and time.monotonic() >= drain_deadline:
                drain_state = "TIMEOUT"
                raise RuntimeError("DISABLE_DRAIN_TIMEOUT")
            drain_state = "UNKNOWN"
            raise RuntimeError("DISABLE_DRAIN_UNKNOWN")
        if kind == "inspect" and mode == "drain":
            if drain_deadline is not None and time.monotonic() >= drain_deadline:
                drain_state = "TIMEOUT"
                raise RuntimeError("DISABLE_DRAIN_TIMEOUT")
            drain_state = "UNKNOWN"
            raise RuntimeError("DISABLE_DRAIN_UNKNOWN")
        raise RuntimeError("CONTROL_TIMEOUT")
    if kind != "scheduler":
        parsed = parse_cli(output, kind=kind, mode=mode, action=action if kind == "apply" else "")
    return rc, output, parsed


def compute_drain_deadline(start: float, lease_seconds: int, overall_deadline: float) -> float:
    if type(lease_seconds) is not int or lease_seconds != 30:
        raise RuntimeError("DISABLE_DRAIN_UNKNOWN")
    if not all(map(lambda value: isinstance(value, (int, float)), (start, overall_deadline))):
        raise RuntimeError("DISABLE_DRAIN_UNKNOWN")
    if start < 0 or overall_deadline <= start:
        raise RuntimeError("DISABLE_DRAIN_UNKNOWN")
    return min(start + lease_seconds + 2, overall_deadline)


def require_drain_budget() -> None:
    global drain_state
    if drain_deadline is None or time.monotonic() >= drain_deadline:
        drain_state = "TIMEOUT"
        raise RuntimeError("DISABLE_DRAIN_TIMEOUT")


def bounded_drain_sleep(seconds: float) -> None:
    require_drain_budget()
    remaining = min(deadline, drain_deadline) - time.monotonic()
    time.sleep(min(max(0.0, seconds), max(0.0, remaining)))
    require_drain_budget()


def parse_settle(path: Path) -> tuple[str, int | None]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        mode = payload.get("mode") if isinstance(payload, dict) else None
    except (OSError, ValueError):
        raise RuntimeError("DISABLE_DRAIN_UNKNOWN") from None
    allowed = {"SETTLED_ONLY", "EXIT_CONFIRMATION_REQUIRED", "DATABASE_OR_WORKER_FAILURE", "CONFIGURATION_INVALID"}
    if mode not in allowed:
        raise RuntimeError("DISABLE_DRAIN_UNKNOWN")
    lease = payload.get("claim_lease_seconds") if isinstance(payload, dict) else None
    if mode == "CONFIGURATION_INVALID":
        return mode, None
    if type(lease) is not int or lease != 30:
        raise RuntimeError("DISABLE_DRAIN_UNKNOWN")
    return mode, lease


def run_status() -> None:
    global fence_state, code, result
    load_identity()
    rc, _, values = admin_command("status")
    if rc != 0 or values.get("RESULT") != "PASS" or values.get("CODE") != "STATUS_OK":
        failure = (
            values.get("CODE", "CONTROL_STATE_UNAVAILABLE")
            if values.get("RESULT") == "FAIL"
            else "CONTROL_STATE_UNAVAILABLE"
        )
        raise RuntimeError(failure)
    fence_state = values.get("FENCE_STATE", "UNKNOWN")
    set_code("STATUS_OK")
    result = "PASS"


def run_observation() -> None:
    """Emit a bounded, non-secret observation for V2 drain decisions."""
    global fence_state, code, result, observation_values, action
    load_identity()
    original_action = action
    action = "status"
    try:
        rc, _, status = admin_command("status")
        if rc != 0 or status.get("RESULT") != "PASS" or status.get("CODE") != "STATUS_OK":
            raise RuntimeError(status.get("CODE", "CONTROL_STATE_UNAVAILABLE"))
        drain_rc, _, drain = admin_command(
            "inspect", phase="OBSERVATION", previous="NONE", preflight_ok=False, mode="drain"
        )
    finally:
        action = original_action
    if drain_rc != 0 or drain.get("RESULT") != "PASS" or drain.get("CODE") != "DRAIN_SNAPSHOT_OK":
        raise RuntimeError(drain.get("CODE", "CONTROL_STATE_UNAVAILABLE"))
    helper = load_env_helper()
    env_snapshot = helper.snapshot(root / ".env")
    worker_known = enumerate_worker()
    drain_value = drain.get("DRAIN_STATE")
    admission = {"CONFIRMED": False, "BLOCKED": True}.get(drain_value)
    gate = gate_state()
    if worker_known and worker_env_state == "ENABLED" and worker_healthy:
        worker_projection = "RUNNING"
    elif worker_known and worker_env_state == "STOPPED":
        worker_projection = "STOPPED"
    else:
        worker_projection = "UNKNOWN"
    observation_values = {
        "env_enabled": helper.enabled_value(env_snapshot["raw"]),
        "db_enabled": status.get("ENABLED") == "true",
        "worker_state": worker_projection,
        "admission": admission,
        "inflight": None if gate == "MALFORMED" else gate == "PRESENT",
    }
    fence_state = status.get("FENCE_STATE", "UNKNOWN")
    set_code("STATUS_OK")
    result = "PASS"


def run_enable() -> None:
    global worker_id, worker_env_state, worker_valid, control_code, fence_state
    global residual_present, drain_state, result, env_change, enable_owned_worker
    load_identity()
    if not enumerate_worker():
        raise RuntimeError("CONTROL_WORKER_IDENTITY_UNKNOWN")
    old_worker, old_state = worker_id, worker_env_state
    if old_state not in {"DISABLED", "STOPPED", "ENABLED"} or (
        old_state == "ENABLED" and not worker_healthy
    ):
        raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
    helper = load_env_helper()
    before = helper.snapshot(root / ".env")
    helper.enabled_value(before["raw"])
    assert_inputs()
    runtime = host_runtime_snapshot()
    rc, output = run_external(
        300, ["bash", str(root / "scripts/ubuntu-preflight.sh")],
        env=host_runtime_environment(runtime),
    )
    if host_runtime_snapshot() != runtime:
        raise RuntimeError("CONTROL_HOST_RUNTIME_INVALID")
    failure_code = host_preflight_failure_code(output) if rc != 0 else ""
    if failure_code:
        set_code(failure_code)
    assert_inputs()
    if rc != 0:
        raise RuntimeError(failure_code)
    rc, _, values = admin_command("inspect", phase="PREFLIGHT", previous=old_worker,
                                  preflight_ok=False, mode="preflight")
    if (
        rc != 0
        or values.get("RESULT") != "PASS"
        or values.get("CODE") != "ACTIVATION_PREFLIGHT_OK"
    ):
        fence_state = values.get("FENCE_STATE", "UNKNOWN")
        failure = (
            values.get("CODE", "CONTROL_STATE_UNAVAILABLE")
            if values.get("RESULT") == "FAIL"
            else "CONTROL_STATE_UNAVAILABLE"
        )
        raise RuntimeError(failure)
    if values.get("FENCE_STATE") != "CONFIRMED_FALSE":
        raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
    if (not enumerate_worker() or worker_id != old_worker or worker_env_state != old_state
        or old_state == "ENABLED" and not worker_healthy):
        raise RuntimeError("CONTROL_WORKER_IDENTITY_UNKNOWN")
    ensure_gate_directory()
    write_gate("ENV_WRITE_STARTED")
    residual_present = True
    enable_owned_worker = old_worker
    try:
        assert_inputs()
        env_change = helper.prepare(root / ".env", gate_dir, operation_id, before, assert_lock)
        after = helper.persist(env_change, assert_lock)
        rebind_env(after)
        if old_state != "ENABLED":
            write_gate("WORKER_RECREATE_STARTED")
            rc, _ = run_external(
                100,
                compose_prefix() + ["up", "-d", "--pull", "never", "--no-build", "--no-deps",
                                    "--force-recreate", "--wait", "--wait-timeout", "95",
                                    "proxmox-refresh-worker"],
            )
            if rc != 0:
                raise RuntimeError("CONTROL_TIMEOUT")
        if (not enumerate_worker()
            or worker_id == "NONE" or (old_state == "ENABLED" and worker_id != old_worker)
            or (old_state != "ENABLED" and worker_id == old_worker)):
            raise RuntimeError("CONTROL_WORKER_IDENTITY_UNKNOWN")
        enable_owned_worker = worker_id
        if worker_env_state != "ENABLED" or not worker_healthy:
            raise RuntimeError("CONTROL_WORKER_IDENTITY_UNKNOWN")
        if not helper.enabled_value(helper.snapshot(root / ".env")["raw"]):
            raise RuntimeError("CONTROL_INPUT_CHANGED")
        assert_inputs()
        write_gate("CONTROL_APPLY_STARTED")
        control_code = "CONTROL_COMMIT_UNKNOWN"
        rc, _, values = admin_command("apply", phase="APPLY", previous=old_worker, preflight_ok=True)
        control_code = values.get("CODE", "CONTROL_STATE_UNAVAILABLE")
        fence_state = values.get("FENCE_STATE", "UNKNOWN")
        if rc != 0 or values.get("RESULT") != "PASS":
            raise RuntimeError(control_code)
        if control_code not in {"CONTROL_CHANGED", "CONTROL_NOOP"} or fence_state != "CONFIRMED_TRUE":
            raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
        if (not enumerate_worker() or worker_id != enable_owned_worker
            or worker_env_state != "ENABLED" or not worker_healthy):
            raise RuntimeError("CONTROL_WORKER_IDENTITY_UNKNOWN")
        assert_inputs()
        helper.complete(env_change, assert_lock)
        clear_gate()
        residual_present = False
        set_code("ENABLE_CONFIRMED")
        result = "PASS"
    except Exception:
        recover_failed_enable()
        raise


def recover_failed_enable() -> None:
    """Use existing attested reads; never replay enable or write a false DB fence."""
    global fence_state, drain_state, residual_present
    if not residual_present or env_change is None:
        return
    try:
        assert_inputs()
        if not enumerate_worker() or worker_id != enable_owned_worker:
            return
        rc, _, values = admin_command("inspect", phase="DRAIN", previous="NONE",
                                      preflight_ok=False, mode="fence")
        fence_state = values.get("FENCE_STATE", "UNKNOWN") if rc == 0 else "UNKNOWN"
        if worker_id != "NONE" and worker_env_state != "STOPPED":
            write_gate("WORKER_STOP_STARTED")
            rc, _ = run_external(10, ["docker", "stop", "--time", "5", enable_owned_worker])
            if rc != 0 or not exact_worker_stopped(enable_owned_worker):
                drain_state = "UNKNOWN"
                return
        if fence_state != "CONFIRMED_FALSE" or control_code == "CONTROL_COMMIT_UNKNOWN":
            return
        write_gate("DRAIN_INSPECT_STARTED", service="admin-cli", container_id="UNKNOWN")
        rc, _, values = admin_command("inspect", phase="DRAIN", previous="NONE",
                                      preflight_ok=False, mode="drain")
        fence_state = values.get("FENCE_STATE", "UNKNOWN") if rc == 0 else "UNKNOWN"
        drain_state = values.get("DRAIN_STATE", "UNKNOWN") if rc == 0 else "UNKNOWN"
        if fence_state != "CONFIRMED_FALSE":
            return
        if drain_state != "CONFIRMED":
            # No owner attestation is available on a failed enable. The existing
            # settle-only entry will refuse unconfirmed pending ownership; preserve
            # its result/marker rather than inventing a new owner-read protocol.
            if drain_state == "PENDING":
                write_gate("SETTLE_STARTED")
                admin_command("scheduler", owner="")
            return
        assert_inputs()
        write_gate("ENV_RESTORE_STARTED")
        try:
            restored = env_helper.restore(env_change, assert_lock)
        except RuntimeError:
            raise
        except Exception:
            raise RuntimeError("CONTROL_ENV_RESTORE_FAILED") from None
        rebind_env(restored)
        if not exact_worker_stopped(enable_owned_worker):
            drain_state = "UNKNOWN"
            return
        env_helper.complete(env_change, assert_lock)
        clear_gate()
        residual_present = False
    except RuntimeError as error:
        if str(error) in {"CONTROL_INPUT_CHANGED", "CONTROL_LOCK_LOST", "CONTROL_ENV_RESTORE_FAILED"}:
            raise
    except Exception:
        # UNKNOWN is not a recovery PASS; the gate and persistent backup remain.
        return


def run_disable() -> None:
    global worker_id, worker_env_state, worker_valid, control_code, fence_state
    global drain_state, residual_present, result, drain_deadline
    load_identity()
    known_worker = enumerate_worker()
    if not known_worker:
        worker_id, worker_env_state, worker_valid = "UNKNOWN", "UNKNOWN", False
    assert_inputs()
    rc, _, values = admin_command("inspect", phase="DRAIN", previous="NONE",
                                  preflight_ok=False, mode="schema")
    if rc != 0 or values.get("RESULT") != "PASS" or values.get("CODE") != "CONTROL_SCHEMA_OK":
        control_code = (
            values.get("CODE", "CONTROL_SCHEMA_UNAVAILABLE")
            if values.get("RESULT") == "FAIL"
            else "CONTROL_SCHEMA_UNAVAILABLE"
        )
        raise RuntimeError(control_code)
    ensure_gate_directory()
    write_gate("CONTROL_APPLY_STARTED")
    residual_present = True
    assert_inputs()
    rc, _, values = admin_command("apply", phase="APPLY", previous="NONE", preflight_ok=False)
    control_code = values.get("CODE", "CONTROL_STATE_UNAVAILABLE")
    fence_state = values.get("FENCE_STATE", "UNKNOWN")
    owner = values.get("DRAIN_OWNER_ATTESTATION", "")
    if control_code not in {"CONTROL_CHANGED", "CONTROL_NOOP"}:
        set_code(control_code)
    if fence_state != "CONFIRMED_FALSE":
        if control_code == "CONTROL_COMMIT_UNKNOWN":
            raise RuntimeError("CONTROL_COMMIT_UNKNOWN")
        raise RuntimeError(control_code)
    if not known_worker:
        drain_state = "UNKNOWN"
        raise RuntimeError("DISABLE_DRAIN_UNKNOWN")
    worker_before = worker_id
    if worker_before != "NONE" and worker_env_state != "STOPPED":
        assert_inputs()
        if not enumerate_worker() or worker_id != worker_before:
            drain_state = "UNKNOWN"
            raise RuntimeError("DISABLE_DRAIN_UNKNOWN")
        assert_inputs()
        write_gate(
            "WORKER_STOP_STARTED",
            service="proxmox-refresh-worker",
            container_id=worker_before,
        )
        rc, _ = run_external(10, ["docker", "stop", "--time", "5", worker_before])
        if rc != 0:
            drain_state = "UNKNOWN"
            raise RuntimeError("DISABLE_DRAIN_UNKNOWN")
        if not exact_worker_stopped(worker_before):
            drain_state = "UNKNOWN"
            raise RuntimeError("DISABLE_DRAIN_UNKNOWN")
        assert_inputs()
        if owner and not re.fullmatch(r"[0-9a-f]{64}", owner):
            drain_state = "UNKNOWN"
            raise RuntimeError("DISABLE_DRAIN_UNKNOWN")
    drain_started = time.monotonic()
    drain_deadline = compute_drain_deadline(drain_started, 30, deadline)
    while True:
        require_drain_budget()
        assert_inputs()
        require_drain_budget()
        if not exact_worker_stopped(worker_before):
            drain_state = "UNKNOWN"
            raise RuntimeError("DISABLE_DRAIN_UNKNOWN")
        write_gate(
            "SETTLE_STARTED",
            service="proxmox-refresh-worker",
            container_id=worker_before,
        )
        rc, output, _ = admin_command("scheduler", owner=owner)
        settle_mode, lease_seconds = parse_settle(output)
        if lease_seconds is not None:
            drain_deadline = compute_drain_deadline(drain_started, lease_seconds, deadline)
        require_drain_budget()
        if rc != 0 and settle_mode != "EXIT_CONFIRMATION_REQUIRED":
            drain_state = "UNKNOWN"
            raise RuntimeError("DISABLE_DRAIN_UNKNOWN")
        if not exact_worker_stopped(worker_before):
            drain_state = "UNKNOWN"
            raise RuntimeError("DISABLE_DRAIN_UNKNOWN")
        require_drain_budget()
        assert_inputs()
        require_drain_budget()
        write_gate(
            "DRAIN_INSPECT_STARTED",
            service="admin-cli",
            container_id="UNKNOWN",
        )
        rc, _, drained = admin_command("inspect", phase="DRAIN", previous="NONE",
                                       preflight_ok=False, mode="drain")
        require_drain_budget()
        if (
            rc != 0
            or drained.get("RESULT") != "PASS"
            or drained.get("CODE") != "DRAIN_SNAPSHOT_OK"
        ):
            drain_state = "UNKNOWN"
            raise RuntimeError("DISABLE_DRAIN_UNKNOWN")
        fence_state = drained.get("FENCE_STATE", "UNKNOWN")
        drain_state = drained.get("DRAIN_STATE", "UNKNOWN")
        if fence_state != "CONFIRMED_FALSE":
            raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
        if drain_state == "CONFIRMED":
            break
        if drain_state in {"BLOCKED", "UNKNOWN"}:
            break
        bounded_drain_sleep(3)
    if drain_state != "CONFIRMED":
        raise RuntimeError({
            "BLOCKED": "DISABLE_DRAIN_BLOCKED",
            "PENDING": "DISABLE_DRAIN_PENDING",
        }.get(drain_state, "DISABLE_DRAIN_TIMEOUT"))
    if control_code == "CONTROL_COMMIT_UNKNOWN":
        raise RuntimeError("CONTROL_COMMIT_UNKNOWN")
    if rc != 0 or control_code not in {"CONTROL_CHANGED", "CONTROL_NOOP"}:
        raise RuntimeError(control_code)
    assert_inputs()
    clear_gate()
    residual_present = False
    set_code("DISABLE_DRAIN_CONFIRMED")
    result = "PASS"


def cleanup() -> None:
    try:
        info = os.lstat(run_dir)
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o700:
        return
    # Native stdout, stderr, intent and exits are durable evidence, including failures.
    target = run_dir / "native-return.json"
    children = []
    for sequence, output in enumerate(captures, 1):
        files = {}
        for kind, path in {"intent": output.with_name(output.name + ".intent.json"),
                           "result": output.with_name(output.name + ".result.json"),
                           "stdout": output, "stderr": output.with_name(output.name + ".stderr")}.items():
            raw, _ = read_trusted_path(path, exact_mode=0o600)
            files[kind] = {"name": path.name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        children.append({"sequence": sequence, "files": files})
    parent_raw = read_trusted_path(parent_journal_path, exact_mode=0o600)[0] if parent_journal_path else b""
    parent = json.loads(parent_raw) if parent_raw else {}
    capture_record(target, {"contract": "C2_NATIVE_CAPTURE_CHAIN_V1", "children": children,
                   "native_invocation_id": operation_id, "operation_id": parent.get("operation_id"),
                   "action": action, "result": result,
                   "code": code, "control_code": control_code, "fence_state": fence_state,
                   "material_root": str(root), "source_commit": source_commit,
                   "actual_script_path": str(script_path),
                   "actual_script_sha256": hashlib.sha256(read_trusted_path(script_path)[0]).hexdigest(),
                   "binding_path": str(binding_path) if binding_path else None, "binding_sha256": binding_sha256,
                   "controller_source": binding["controller_source"] if binding else None,
                   "plan_sha256": hashlib.sha256((json.dumps(parent.get("plan", {}), sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode()).hexdigest(),
                   "parent_sha256": hashlib.sha256(parent_raw).hexdigest(),
                   "parent_journal": str(parent_journal_path) if parent_journal_path else None})


def load_controller_binding():
    """Gate the entire source tree before source-only loading a fixed closure."""
    def ordinary(path, private=False):
        return read_trusted_path(path, exact_mode=0o600 if private else None)[0]

    descriptor = json.loads(ordinary(binding_path, True))
    controller = script_path.resolve(strict=True).parents[3]
    fd = open_trusted_directory(controller)
    os.close(fd)
    if (descriptor.get("version") != 1 or descriptor.get("approved_by") != "PM"
            or descriptor.get("contract") != "C2_NATIVE_CONTROLLER_MATERIAL_V1"
            or descriptor.get("controller_root") != str(controller)
            or not re.fullmatch(r"[0-9a-f]{40}", str(descriptor.get("controller_source")))):
        raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
    manifest_raw = ordinary(Path(descriptor["controller_manifest"]))
    manifest = json.loads(manifest_raw)
    if (hashlib.sha256(manifest_raw).hexdigest() != descriptor["controller_manifest_sha256"]
            or manifest.get("source") != descriptor["controller_source"]):
        raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
    verified = {}
    directories = {controller}
    for item in manifest["files"]:
        name = item["path"]
        relative = Path(name)
        if (relative.is_absolute() or name != relative.as_posix() or not relative.parts
                or any(x in {".", "..", "__pycache__"} for x in relative.parts)
                or name in verified or item["mode"] not in {"100644", "100755"}):
            raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
        path = controller / relative
        data = ordinary(path)
        if (len(data) != item["bytes"] or hashlib.sha256(data).hexdigest() != item["sha256"]
                or hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest() != item["git_blob"]
                or stat.S_IMODE(path.lstat().st_mode) != (0o755 if item["mode"] == "100755" else 0o644)):
            raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
        verified[name] = data
        directories.update(x for x in path.parents if x == controller or controller in x.parents)
    actual = set()
    for path in controller.rglob("*"):
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            if path not in directories:
                raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
            fd = open_trusted_directory(path)
            os.close(fd)
        elif stat.S_ISREG(info.st_mode):
            actual.add(path.relative_to(controller).as_posix())
        else:
            raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
    if actual != set(verified):
        raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
    native_name = "deploy/p2-003/scripts/proxmox-refresh-control.sh"
    if (script_path != controller / native_name
            or hashlib.sha256(verified[native_name]).hexdigest() != descriptor["native_script_sha256"]):
        raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
    # Same closed, source-only strategy as the installed official entrypoint.
    modules = ("__init__", "core", "layout", "material", "config", "config_continuation",
               "locks", "owner", "operations", "application", "legacy", "cli", "c2_shared",
               "c2_config", "c2_producer", "schema_native", "schema_versions", "schema_transition", "source_material")
    sources = {}
    for name in modules:
        relative = "tools/runtime_release/" + name + ".py"
        sources["runtime_release" if name == "__init__" else "runtime_release." + name] = (
            controller / relative, verified[relative])
    for name in ("registration_source", "catalog_inventory"):
        relative = "backend/app/" + name + ".py"
        sources["runtime_release." + name] = (controller / relative, verified[relative])
    if any(name == "runtime_release" or name.startswith("runtime_release.") for name in sys.modules):
        raise RuntimeError("CONTROL_PRECONDITION_CHANGED")

    class VerifiedLoader(importlib.abc.Loader):
        def create_module(self, spec):
            return None

        def exec_module(self, module):
            path, payload = sources[module.__name__]
            module.__file__ = str(path)
            if module.__name__ == "runtime_release":
                module.__path__ = []
            exec(compile(payload, str(path), "exec", dont_inherit=True), module.__dict__)

    class VerifiedFinder(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path=None, target=None):
            if fullname == "runtime_release" or fullname.startswith("runtime_release."):
                if fullname not in sources:
                    raise ImportError("unregistered runtime dependency")
                return importlib.util.spec_from_loader(fullname, VerifiedLoader(), is_package=fullname == "runtime_release")

    sys.meta_path.insert(0, VerifiedFinder())
    from runtime_release.source_material import verify_native_controller_binding
    return verify_native_controller_binding(binding_path, script=script_path)


try:
    if os.geteuid() != 0:
        raise RuntimeError("CONTROL_NOT_ROOT")
    if binding_path is not None:
        binding = load_controller_binding()
        binding_sha256 = hashlib.sha256(binding_path.read_bytes()).hexdigest()
        root = Path(binding['material_root'])
        operation_id = binding['native_invocation_id']
        run_dir = Path('/var/lib/remote-ops/native-control-captures') / operation_id
    if script_path.is_symlink() or script_path.resolve(strict=True) != (
        Path(binding['controller_root']) / 'deploy/p2-003/scripts/proxmox-refresh-control.sh'
        if binding else root / "scripts/proxmox-refresh-control.sh"
    ):
        raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
    read_trusted_input(".env")
    read_trusted_input("docker-compose.yml")
    inherited = {
        "COMPOSE_FILE", "COMPOSE_PROJECT_NAME", "COMPOSE_PROFILES", "COMPOSE_PATH_SEPARATOR",
        "DOCKER_HOST", "DOCKER_CONTEXT", "API_IMAGE", "OFFLINE_IMAGE_DIR", "APP_DATABASE_URL",
        "APP_PROXMOX_API_TOKEN", "APP_PROXMOX_CA_CERT_FILE",
        "REMOTE_OPS_CONTROL_ACTION", "REMOTE_OPS_CONTROL_REASON", "REMOTE_OPS_CONTROL_OPERATION_ID",
        "REMOTE_OPS_CONTROL_REQUEST_HASH", "REMOTE_OPS_CONTROL_SOURCE_COMMIT",
        "REMOTE_OPS_CONTROL_API_IMAGE_DIGEST", "REMOTE_OPS_CONTROL_WORKER_CONTAINER_ID",
        "REMOTE_OPS_CONTROL_WORKER_ENV_STATE", "REMOTE_OPS_CONTROL_PHASE",
        "REMOTE_OPS_CONTROL_INVOCATION_ID", "REMOTE_OPS_CONTROL_INPUT_FINGERPRINT",
        "REMOTE_OPS_CONTROL_PREFLIGHT_OK", "REMOTE_OPS_CONTROL_PREFLIGHT_WORKER_ID",
        "REMOTE_OPS_CONTROL_ATTESTATION_PATH",
    }
    if inherited.intersection(os.environ):
        raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
    if not arguments:
        raise RuntimeError("CONTROL_REQUEST_INVALID")
    if arguments[0] == "status" and len(arguments) == 1:
        action, reason = "status", ""
        deadline = time.monotonic() + 15
    elif arguments[0] == "observation" and len(arguments) == 1:
        action, reason = "observation", ""
        deadline = time.monotonic() + 30
    elif arguments[0] in {"enable", "disable"} and len(arguments) >= 3 and arguments[1] == "--reason":
        action, reason = arguments[0], arguments[2]
        deadline = time.monotonic() + 180
        allowed = {"ACTIVATION_BEGIN"} if action == "enable" else {
            "ACTIVATION_STOP", "WINDOW_END", "MAINTENANCE_DISABLE", "EMERGENCY_DISABLE"
        }
        if reason not in allowed:
            raise RuntimeError("CONTROL_REQUEST_INVALID")
        tail = arguments[3:]
        if tail:
            if len(tail) != 4 or tail[0] != "--parent-fd" or tail[2] != "--parent-journal":
                raise RuntimeError("CONTROL_REQUEST_INVALID")
            try:
                parent_lock_fd = int(tail[1])
            except (TypeError, ValueError):
                raise RuntimeError("CONTROL_REQUEST_INVALID") from None
            parent_journal_path = Path(tail[3])
            if parent_lock_fd < 0 or not parent_journal_path.is_absolute():
                raise RuntimeError("CONTROL_REQUEST_INVALID")
    else:
        raise RuntimeError("CONTROL_REQUEST_INVALID")
    if binding and binding.get('action') != action and action not in {'status', 'observation'}:
        raise RuntimeError("CONTROL_REQUEST_INVALID")
    if binding and action in {'status', 'observation'}:
        operation_id = str(uuid.uuid4())
        run_dir = Path('/var/lib/remote-ops/native-control-captures') / operation_id
    assert_parent_join()
    if binding and (action in {'enable', 'disable'} and parent_journal_path is None
                    or parent_journal_path is not None and str(parent_journal_path) != binding['parent_journal']):
        raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
    fds = os.stat(lock_path), os.stat(f"/proc/{bash_pid}/fd/9")
    if (fds[0].st_dev, fds[0].st_ino) != (fds[1].st_dev, fds[1].st_ino):
        raise RuntimeError("CONTROL_LOCK_LOST")
    try:
        # Create only the fixed root-owned evidence parent, never a caller path.
        run_dir.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        run_parent_fd = open_trusted_directory(run_dir.parent)
        try:
            os.mkdir(run_dir.name, 0o700, dir_fd=run_parent_fd)
            os.fsync(run_parent_fd)
            run_fd = os.open(
                run_dir.name,
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
                dir_fd=run_parent_fd,
            )
            try:
                info = os.fstat(run_fd)
                _check_private_runtime_directory(info)
            finally:
                os.close(run_fd)
        finally:
            os.close(run_parent_fd)
    except OSError:
        raise RuntimeError("CONTROL_PRECONDITION_CHANGED") from None
    marker = gate_state()
    residual_present = marker in {"PRESENT", "MALFORMED"}
    if residual_present and action != "status":
        raise RuntimeError("RESIDUAL_GATE_BLOCKED")
    if action == "status":
        initialize_inputs()
        run_status()
    elif action == "observation":
        initialize_inputs()
        run_observation()
    else:
        initialize_inputs()
        if action == "enable":
            run_enable()
        else:
            run_disable()
except RuntimeError as error:
    message = str(error)
    set_code(message if message in codes else "CONTROL_PRECONDITION_CHANGED")
    result = "FAIL"
except Exception:
    set_code("CONTROL_STATE_UNAVAILABLE")
    result = "FAIL"
finally:
    try:
        assert_lock()
    except RuntimeError as error:
        candidate = str(error)
        set_code(candidate if candidate in codes else "CONTROL_LOCK_LOST")
        result = "FAIL"
    except Exception:
        set_code("CONTROL_LOCK_LOST")
        result = "FAIL"
    if result != "PASS" and residual_present and action in {"enable", "disable"}:
        try:
            update_gate_result(code if code in codes else "CONTROL_OPERATION_UNKNOWN")
        except Exception:
            pass
    try:
        cleanup()
    except Exception:
        if not residual_present:
            set_code("CONTROL_PRECONDITION_CHANGED")
            result = "FAIL"
    try:
        fcntl.flock(9, fcntl.LOCK_UN)
    except OSError:
        set_code("CONTROL_LOCK_LOST")
        result = "FAIL"
    print(f"RESULT: {result}")
    print(f"CODE: {code}")
    print(f"CONTROL_CODE: {control_code}")
    print(f"FENCE_STATE: {fence_state}")
    print(f"DRAIN_STATE: {drain_state}")
    print(f"RESIDUAL_PRESENT: {str(residual_present).lower()}")
    if action == "observation" and observation_values:
        print(
            "OBSERVATION: "
            + json.dumps(observation_values, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
        )
sys.exit(0 if result == "PASS" else 1)
PY
