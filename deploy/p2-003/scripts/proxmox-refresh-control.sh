#!/usr/bin/env bash
set -uo pipefail
umask 077

ROOT_DIR="$(cd "$(dirname "$BASH_SOURCE")/.." && pwd -P)"
LOCK_PATH="/run/lock/remote-ops-p2-003-proxmox-refresh-control.lock"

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
try:
    parent_info = os.lstat(parent)
    if not stat.S_ISDIR(parent_info.st_mode) or stat.S_ISLNK(parent_info.st_mode):
        raise SystemExit(2)
    if parent_info.st_uid != 0 or (
        parent_info.st_mode & 0o022 and not parent_info.st_mode & stat.S_ISVTX
    ):
        raise SystemExit(2)
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        item = os.lstat(path)
        if not stat.S_ISREG(item.st_mode) or stat.S_ISLNK(item.st_mode):
            raise SystemExit(2)
        if item.st_uid != 0 or stat.S_IMODE(item.st_mode) != 0o600 or item.st_nlink != 1:
            raise SystemExit(2)
        raise SystemExit(0)
    try:
        os.fchmod(fd, 0o600)
        os.fchown(fd, 0, 0)
        os.fsync(fd)
    finally:
        os.close(fd)
    directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
except OSError:
    raise SystemExit(2)
PY
create_rc=$?
(( create_rc == 0 )) || fixed_failure CONTROL_LOCK_LOST
exec 9<>"$LOCK_PATH" || fixed_failure CONTROL_LOCK_LOST
flock -n 9 || fixed_failure CONTROL_LOCK_BUSY

python3 - "$ROOT_DIR" "$BASHPID" "$BASH_SOURCE" "$@" <<'PY'
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import signal
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path

root = Path(sys.argv[1]).resolve()
bash_pid = int(sys.argv[2])
script_path = Path(sys.argv[3])
arguments = sys.argv[4:]
lock_path = Path("/run/lock/remote-ops-p2-003-proxmox-refresh-control.lock")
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
    "scripts/runtime-env.sh",
    "scripts/ubuntu-deploy.sh",
    "scripts/ubuntu-preflight.sh",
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
}
result = "FAIL"
code = "CONTROL_PRECONDITION_CHANGED"
control_code = "NOT_ATTEMPTED"
fence_state = "UNKNOWN"
drain_state = "NOT_ATTEMPTED"
residual_present = False
code_rank = 0
operation_id = str(uuid.uuid4())
run_dir = Path("/run") / ("remote-ops-p2-003-control." + operation_id)
deadline = 0.0
input_fingerprint = ""
input_metadata = ""
source_commit = ""
api_image = ""
api_image_digest = ""
prox_base_url = ""
compose_project = ""
worker_id = "UNKNOWN"
worker_env_state = "UNKNOWN"
worker_valid = False
action = ""
reason = ""
output_sequence = 0
proof_sequence = 0
captures: list[Path] = []
lock_held = True


def set_code(candidate: str) -> None:
    global code, code_rank
    if candidate not in codes:
        candidate = "CONTROL_PRECONDITION_CHANGED"
    if candidate == "CONTROL_LOCK_LOST":
        rank = 100
    elif candidate == "CONTROL_COMMIT_UNKNOWN":
        rank = 90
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
            r"^\s*lock:\s+[0-9]+:\s+FLOCK ADVISORY WRITE(?:\s|$)", line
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


def new_capture() -> Path:
    global output_sequence
    assert_lock()
    output_sequence += 1
    path = run_dir / f"out.{output_sequence}"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    captures.append(path)
    return path


def run_external(cap_seconds: float, argv: list[str], *, env: dict[str, str] | None = None) -> tuple[int, Path]:
    assert_lock()
    output = new_capture()
    remaining = deadline - time.monotonic()
    timeout = min(cap_seconds, remaining)
    if timeout <= 0:
        return 124, output
    child_env = {
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "HOME": "/root",
        "LANG": "C.UTF-8",
    }
    if env:
        child_env.update(env)
    try:
        with output.open("wb") as stream:
            child = subprocess.Popen(
                argv, stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT,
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
    except OSError:
        rc = 127
    assert_lock()
    return rc, output


def env_value(key: str) -> str:
    for line in (root / ".env").read_text(encoding="utf-8").splitlines():
        if line and not line.lstrip().startswith("#") and line.partition("=")[0] == key:
            return line.partition("=")[2]
    return ""


def compute_inputs() -> tuple[str, str]:
    contents: list[list[str]] = []
    metadata: list[list[object]] = []
    for relative in sorted(input_paths):
        path = root / relative
        item = os.lstat(path)
        if not stat.S_ISREG(item.st_mode) or stat.S_ISLNK(item.st_mode):
            raise RuntimeError("CONTROL_INPUT_CHANGED")
        if item.st_uid != 0 or item.st_nlink != 1 or item.st_mode & 0o022:
            raise RuntimeError("CONTROL_INPUT_CHANGED")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        contents.append([relative, digest])
        metadata.append([
            relative, item.st_dev, item.st_ino, item.st_uid, item.st_gid,
            stat.S_IMODE(item.st_mode), item.st_nlink, item.st_size, item.st_mtime_ns,
        ])
    canonical = json.dumps(contents, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    meta = json.dumps(metadata, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest(), hashlib.sha256(meta).hexdigest()


def assert_inputs() -> None:
    global input_fingerprint, input_metadata
    current_fp, current_meta = compute_inputs()
    if current_fp != input_fingerprint or current_meta != input_metadata:
        raise RuntimeError("CONTROL_INPUT_CHANGED")


def gate_state() -> str:
    try:
        parent = os.lstat(gate_parent)
    except FileNotFoundError:
        return "ABSENT"
    if not stat.S_ISDIR(parent.st_mode) or stat.S_ISLNK(parent.st_mode) or parent.st_uid != 0 or parent.st_mode & 0o022:
        return "MALFORMED"
    try:
        directory = os.lstat(gate_dir)
    except FileNotFoundError:
        return "ABSENT"
    if not stat.S_ISDIR(directory.st_mode) or stat.S_ISLNK(directory.st_mode) or directory.st_uid != 0 or stat.S_IMODE(directory.st_mode) != 0o700:
        return "MALFORMED"
    try:
        item = os.lstat(gate_file)
    except FileNotFoundError:
        return "ABSENT"
    if not stat.S_ISREG(item.st_mode) or stat.S_ISLNK(item.st_mode) or item.st_uid != 0 or stat.S_IMODE(item.st_mode) != 0o600 or item.st_nlink != 1:
        return "MALFORMED"
    try:
        payload = json.loads(gate_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "MALFORMED"
    expected = {"version", "invocation_id", "action", "state"}
    return "PRESENT" if isinstance(payload, dict) and set(payload) == expected and payload["version"] == 1 else "MALFORMED"


def ensure_gate_directory() -> None:
    assert_lock()
    if not gate_parent.exists():
        parent_fd = os.open("/var/lib", os.O_RDONLY | os.O_DIRECTORY)
        os.mkdir(gate_parent, 0o755)
        os.fsync(parent_fd)
        os.close(parent_fd)
    parent = os.lstat(gate_parent)
    if not stat.S_ISDIR(parent.st_mode) or stat.S_ISLNK(parent.st_mode) or parent.st_uid != 0 or parent.st_mode & 0o022:
        raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
    if not gate_dir.exists():
        parent_fd = os.open(gate_parent, os.O_RDONLY | os.O_DIRECTORY)
        os.mkdir(gate_dir, 0o700)
        os.fsync(parent_fd)
        os.close(parent_fd)
    directory = os.lstat(gate_dir)
    if not stat.S_ISDIR(directory.st_mode) or stat.S_ISLNK(directory.st_mode) or directory.st_uid != 0 or stat.S_IMODE(directory.st_mode) != 0o700:
        raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
    assert_lock()


def write_gate(state: str) -> None:
    assert_lock()
    ensure_gate_directory()
    current = gate_state()
    if current not in {"ABSENT", "PRESENT"}:
        raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
    if current == "PRESENT":
        previous = json.loads(gate_file.read_text(encoding="utf-8"))
        if previous.get("invocation_id") != operation_id or previous.get("action") != action:
            raise RuntimeError("RESIDUAL_GATE_BLOCKED")
    payload = {"version": 1, "invocation_id": operation_id, "action": action, "state": state}
    temporary = gate_dir / (".inflight." + uuid.uuid4().hex)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        os.fchown(fd, 0, 0)
        with os.fdopen(fd, "w", encoding="utf-8", closefd=False) as stream:
            stream.write(json.dumps(payload, sort_keys=True, separators=(",", ":")))
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        os.close(fd)
    os.replace(temporary, gate_file)
    directory_fd = os.open(gate_dir, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)
    assert_lock()


def clear_gate() -> None:
    assert_lock()
    item = os.lstat(gate_file)
    if not stat.S_ISREG(item.st_mode) or stat.S_ISLNK(item.st_mode) or item.st_uid != 0 or stat.S_IMODE(item.st_mode) != 0o600 or item.st_nlink != 1:
        raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
    payload = json.loads(gate_file.read_text(encoding="utf-8"))
    if payload.get("invocation_id") != operation_id or payload.get("action") != action:
        raise RuntimeError("RESIDUAL_GATE_BLOCKED")
    gate_file.unlink()
    directory_fd = os.open(gate_dir, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)
    assert_lock()


def compose_prefix() -> list[str]:
    return [
        "docker", "compose", "--project-name", compose_project,
        "--project-directory", str(root), "--env-file", str(root / ".env"),
        "-f", str(root / "docker-compose.yml"),
    ]


def validate_admin_mapping() -> None:
    services: dict[str, str] = {}
    current = ""
    for line in (root / "docker-compose.yml").read_text(encoding="utf-8").splitlines():
        match = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
        if match:
            current = match.group(1)
            continue
        if current in {"api", "admin-cli"}:
            image_match = re.match(r"^    image:\s*(\S+)\s*$", line)
            if image_match:
                if current in services:
                    raise RuntimeError("CONTROL_IMAGE_IDENTITY_INVALID")
                services[current] = image_match.group(1)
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
    compose_project = env_value("COMPOSE_PROJECT_NAME") or "remote-ops-p2-003"
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}", compose_project):
        raise RuntimeError("CONTROL_IMAGE_IDENTITY_INVALID")
    source_commit = (root / "offline-images/SOURCE-COMMIT.txt").read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[0-9a-f]{40}", source_commit):
        raise RuntimeError("CONTROL_IMAGE_IDENTITY_INVALID")
    configured_commit = env_value("FE012_21_IMAGE_REVISION")
    if configured_commit and configured_commit != source_commit:
        raise RuntimeError("CONTROL_IMAGE_IDENTITY_INVALID")
    api_image = env_value("API_IMAGE")
    validate_admin_mapping()
    prox_base_url = env_value("APP_PROXMOX_API_BASE_URL")
    offline_dir = env_value("OFFLINE_IMAGE_DIR") or "offline-images"
    offline_path = root / offline_dir
    if Path(offline_dir).is_absolute() or offline_path.is_symlink() or offline_path.resolve(strict=True) != (root / "offline-images").resolve(strict=True):
        raise RuntimeError("CONTROL_IMAGE_IDENTITY_INVALID")
    rc, output = run_external(5, ["docker", "image", "inspect", "--format", "{{.Id}}", api_image])
    if rc != 0:
        raise RuntimeError("CONTROL_IMAGE_IDENTITY_INVALID")
    api_image_digest = output.read_text(encoding="ascii").strip()
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", api_image_digest):
        raise RuntimeError("CONTROL_IMAGE_IDENTITY_INVALID")
    rc, output = run_external(5, ["docker", "image", "inspect", "--format", '{{index .Config.Labels "org.opencontainers.image.revision"}}', api_image])
    if rc != 0 or output.read_text(encoding="ascii").strip() != source_commit:
        raise RuntimeError("CONTROL_IMAGE_IDENTITY_INVALID")


def enumerate_worker() -> bool:
    global worker_id, worker_env_state, worker_valid
    worker_id, worker_env_state, worker_valid = "UNKNOWN", "UNKNOWN", False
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
        worker_id, worker_env_state, worker_valid = ident, env_state, True
        return True
    except (KeyError, TypeError, ValueError, OSError):
        return False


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


def parse_cli(path: Path) -> dict[str, str]:
    allowed = {
        "STATUS_OK", "CONTROL_CHANGED", "CONTROL_NOOP", "CONTROL_REJECTED",
        "CONTROL_ALREADY_ENABLED", "CONTROL_REQUEST_CONFLICT", "CONTROL_STATE_UNAVAILABLE",
        "CONTROL_PRECONDITION_CHANGED", "CONTROL_COMMIT_UNKNOWN", "CONTROL_ATTESTATION_REQUIRED",
        "CONTROL_ATTESTATION_INVALID", "CONTROL_SCHEMA_UNAVAILABLE", "MYSQL_REQUIRED",
        "CONTROL_NOT_ROOT", "CONTROL_REQUEST_INVALID", "SCHEMA_0023_OK",
        "ACTIVATION_PREFLIGHT_OK", "FENCE_READ_OK", "DRAIN_SNAPSHOT_OK",
    }
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key, value = key.strip(), value.strip()
        if key in {"RESULT", "CODE", "FENCE_STATE", "DRAIN_STATE", "DRAIN_OWNER_ATTESTATION"}:
            if key in values:
                raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
            values[key] = value
    if values.get("RESULT") not in {"PASS", "FAIL"} or values.get("CODE") not in allowed:
        raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
    if values.get("FENCE_STATE", "UNKNOWN") not in {"UNKNOWN", "CONFIRMED_TRUE", "CONFIRMED_FALSE"}:
        raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
    if values.get("DRAIN_STATE", "NOT_ATTEMPTED") not in {"NOT_ATTEMPTED", "CONFIRMED", "PENDING", "BLOCKED", "UNKNOWN"}:
        raise RuntimeError("CONTROL_STATE_UNAVAILABLE")
    owner = values.get("DRAIN_OWNER_ATTESTATION", "")
    if owner and not re.fullmatch(r"[0-9a-f]{64}", owner):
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
    rc, output = run_external(15, argv)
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
            drain_state = "UNKNOWN"
            raise RuntimeError("DISABLE_DRAIN_UNKNOWN")
        if kind == "inspect" and mode == "drain":
            drain_state = "UNKNOWN"
            raise RuntimeError("DISABLE_DRAIN_UNKNOWN")
        raise RuntimeError("CONTROL_TIMEOUT")
    if kind != "scheduler":
        parsed = parse_cli(output)
    return rc, output, parsed


def parse_settle(path: Path) -> str:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        mode = payload.get("mode") if isinstance(payload, dict) else None
    except (OSError, ValueError):
        raise RuntimeError("DISABLE_DRAIN_UNKNOWN") from None
    allowed = {"SETTLED_ONLY", "EXIT_CONFIRMATION_REQUIRED", "DATABASE_OR_WORKER_FAILURE", "CONFIGURATION_INVALID"}
    if mode not in allowed:
        raise RuntimeError("DISABLE_DRAIN_UNKNOWN")
    return mode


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


def run_enable() -> None:
    global worker_id, worker_env_state, worker_valid, control_code, fence_state
    global residual_present, drain_state, result
    load_identity()
    if not enumerate_worker():
        raise RuntimeError("CONTROL_WORKER_IDENTITY_UNKNOWN")
    old_worker, old_state = worker_id, worker_env_state
    if old_state not in {"DISABLED", "STOPPED"}:
        raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
    assert_inputs()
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
    if not enumerate_worker() or worker_id != old_worker or worker_env_state != old_state:
        raise RuntimeError("CONTROL_WORKER_IDENTITY_UNKNOWN")
    ensure_gate_directory()
    write_gate("WORKER_RECREATE_STARTED")
    residual_present = True
    assert_inputs()
    rc, _ = run_external(
        100,
        compose_prefix() + ["up", "-d", "--pull", "never", "--no-build", "--no-deps",
                            "--force-recreate", "--wait", "--wait-timeout", "95",
                            "proxmox-refresh-worker"],
        env={"APP_PROXMOX_BACKGROUND_REFRESH_ENABLED": "true"},
    )
    if rc != 0:
        raise RuntimeError("CONTROL_TIMEOUT")
    if not enumerate_worker() or worker_id in {"NONE", old_worker} or worker_env_state != "ENABLED":
        raise RuntimeError("CONTROL_WORKER_IDENTITY_UNKNOWN")
    assert_inputs()
    write_gate("CONTROL_APPLY_STARTED")
    rc, _, values = admin_command("apply", phase="APPLY", previous=old_worker, preflight_ok=True)
    control_code = values.get("CODE", "CONTROL_STATE_UNAVAILABLE")
    fence_state = values.get("FENCE_STATE", "UNKNOWN")
    if rc != 0 or values.get("RESULT") != "PASS":
        raise RuntimeError(control_code)
    if control_code not in {"CONTROL_CHANGED", "CONTROL_NOOP"} or fence_state != "CONFIRMED_TRUE":
        raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
    assert_inputs()
    clear_gate()
    residual_present = False
    set_code("ENABLE_CONFIRMED")
    result = "PASS"


def run_disable() -> None:
    global worker_id, worker_env_state, worker_valid, control_code, fence_state
    global drain_state, residual_present, result
    load_identity()
    known_worker = enumerate_worker()
    if not known_worker:
        worker_id, worker_env_state, worker_valid = "UNKNOWN", "UNKNOWN", False
    assert_inputs()
    rc, _, values = admin_command("inspect", phase="DRAIN", previous="NONE",
                                  preflight_ok=False, mode="schema")
    if rc != 0 or values.get("RESULT") != "PASS" or values.get("CODE") != "SCHEMA_0023_OK":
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
        write_gate("WORKER_STOP_STARTED")
        rc, _ = run_external(10, ["docker", "stop", "--time", "5", worker_before])
        if rc != 0:
            drain_state = "UNKNOWN"
            raise RuntimeError("DISABLE_DRAIN_UNKNOWN")
        if not enumerate_worker() or (worker_id != "NONE" and worker_env_state != "STOPPED"):
            drain_state = "UNKNOWN"
            raise RuntimeError("DISABLE_DRAIN_UNKNOWN")
        assert_inputs()
        if owner and not re.fullmatch(r"[0-9a-f]{64}", owner):
            drain_state = "UNKNOWN"
            raise RuntimeError("DISABLE_DRAIN_UNKNOWN")
    for attempt in range(20):
        assert_inputs()
        write_gate("SETTLE_STARTED")
        rc, output, _ = admin_command("scheduler", owner=owner)
        settle_mode = parse_settle(output)
        if rc != 0 and settle_mode != "EXIT_CONFIRMATION_REQUIRED":
            drain_state = "UNKNOWN"
            raise RuntimeError("DISABLE_DRAIN_UNKNOWN")
        if not enumerate_worker() or (worker_id != "NONE" and worker_env_state != "STOPPED"):
            drain_state = "UNKNOWN"
            raise RuntimeError("DISABLE_DRAIN_UNKNOWN")
        assert_inputs()
        write_gate("DRAIN_INSPECT_STARTED")
        rc, _, drained = admin_command("inspect", phase="DRAIN", previous="NONE",
                                       preflight_ok=False, mode="drain")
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
        if attempt < 19:
            time.sleep(3)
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
    for name in os.listdir(run_dir):
        item = os.lstat(run_dir / name)
        if stat.S_ISREG(item.st_mode) and not stat.S_ISLNK(item.st_mode) and item.st_uid == 0 and item.st_nlink == 1:
            os.unlink(run_dir / name)
    os.rmdir(run_dir)


try:
    if os.geteuid() != 0:
        raise RuntimeError("CONTROL_NOT_ROOT")
    if script_path.is_symlink() or script_path.resolve(strict=True) != root / "scripts/proxmox-refresh-control.sh":
        raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
    if not (root / ".env").is_file() or (root / ".env").is_symlink():
        raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
    compose_path = root / "docker-compose.yml"
    if not compose_path.is_file() or compose_path.is_symlink():
        raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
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
    elif arguments[0] in {"enable", "disable"} and len(arguments) == 3 and arguments[1] == "--reason":
        action, reason = arguments[0], arguments[2]
        deadline = time.monotonic() + 180
        allowed = {"ACTIVATION_BEGIN"} if action == "enable" else {
            "ACTIVATION_STOP", "WINDOW_END", "MAINTENANCE_DISABLE", "EMERGENCY_DISABLE"
        }
        if reason not in allowed:
            raise RuntimeError("CONTROL_REQUEST_INVALID")
    else:
        raise RuntimeError("CONTROL_REQUEST_INVALID")
    fds = os.stat(lock_path), os.stat(f"/proc/{bash_pid}/fd/9")
    if (fds[0].st_dev, fds[0].st_ino) != (fds[1].st_dev, fds[1].st_ino):
        raise RuntimeError("CONTROL_LOCK_LOST")
    try:
        parent = os.lstat(run_dir.parent)
        if not stat.S_ISDIR(parent.st_mode) or stat.S_ISLNK(parent.st_mode) or parent.st_uid != 0 or parent.st_mode & 0o022:
            raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
        os.mkdir(run_dir, 0o700)
        info = os.lstat(run_dir)
        if info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o700 or info.st_nlink != 1:
            raise RuntimeError("CONTROL_PRECONDITION_CHANGED")
    except OSError:
        raise RuntimeError("CONTROL_PRECONDITION_CHANGED") from None
    marker = gate_state()
    residual_present = marker in {"PRESENT", "MALFORMED"}
    if residual_present and action != "status":
        raise RuntimeError("RESIDUAL_GATE_BLOCKED")
    if action == "status":
        input_fingerprint, input_metadata = compute_inputs()
        run_status()
    else:
        input_fingerprint, input_metadata = compute_inputs()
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
    except Exception:
        set_code("CONTROL_LOCK_LOST")
        result = "FAIL"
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
sys.exit(0 if result == "PASS" else 1)
PY
