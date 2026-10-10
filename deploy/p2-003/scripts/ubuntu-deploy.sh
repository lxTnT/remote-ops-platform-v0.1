#!/usr/bin/env bash
set -euo pipefail

layout_bootstrap_script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
layout_bootstrap_python=/usr/bin/python3
if [[ ! -x "$layout_bootstrap_python" ]]; then layout_bootstrap_python=/usr/local/bin/python3; fi
if [[ ! -x "$layout_bootstrap_python" ]]; then echo 'RUNTIME_LAYOUT_ERROR=BOOTSTRAP_UNAVAILABLE' >&2; exit 1; fi
"$layout_bootstrap_python" -I -B - "$layout_bootstrap_script_dir" <<'PY'
import hashlib, os, re, stat, sys
from pathlib import Path
def fail(code): print(f"RUNTIME_LAYOUT_ERROR={code}", file=sys.stderr); raise SystemExit(1)
scripts = Path(sys.argv[1]); runtime = scripts.parent
legacy = runtime.name == "p2-003" and runtime.parent.name == "deploy"
package = runtime.parent.parent if legacy else runtime
common_rel = "deploy/p2-003/scripts/layout_common.sh" if legacy else "scripts/layout_common.sh"
helper_rel = "deploy/p2-003/scripts/runtime-layout.py" if legacy else "scripts/runtime-layout.py"
if scripts != (package / "deploy/p2-003/scripts" if legacy else package / "scripts"): fail("LAYOUT_PARENT_INVALID")
def directory(path):
    try: info = path.lstat()
    except OSError: fail("HELPER_TRUST_INVALID")
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode): fail("HELPER_TRUST_INVALID")
    if os.name == "posix" and info.st_uid != 0: fail("HELPER_OWNER_INVALID")
    if stat.S_IMODE(info.st_mode) & 0o022: fail("HELPER_PERMISSIONS_INVALID")
def regular(path, executable=False):
    try: info = path.lstat()
    except OSError: fail("HELPER_TRUST_INVALID")
    if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_nlink != 1: fail("HELPER_TRUST_INVALID")
    if os.name == "posix" and info.st_uid != 0: fail("HELPER_OWNER_INVALID")
    mode = stat.S_IMODE(info.st_mode)
    if executable and mode != 0o755 or not executable and mode & 0o022: fail("HELPER_PERMISSIONS_INVALID")
directory(package)
if legacy: directory(package / "deploy"); directory(runtime)
directory(scripts)
manifest = package / "MANIFEST-SHA256.txt"; common = package / common_rel; helper = package / helper_rel
regular(manifest); regular(common, executable=True); regular(helper, executable=True)
try: text = manifest.read_bytes().decode("ascii")
except (OSError, UnicodeDecodeError): fail("MANIFEST_INVALID")
if "\r" in text: fail("MANIFEST_INVALID")
entries = {}
for line in text.splitlines():
    if not line: continue
    match = re.fullmatch(r"([0-9a-f]{64})  ([^/].*)", line)
    if match is None: fail("MANIFEST_INVALID")
    digest, relative = match.groups(); parts = relative.split("/")
    if relative in entries or relative == "MANIFEST-SHA256.txt" or any(part in {"", ".", ".."} for part in parts): fail("MANIFEST_INVALID")
    entries[relative] = digest
for relative, path in ((common_rel, common), (helper_rel, helper)):
    expected = entries.get(relative)
    if expected is None: fail("MANIFEST_HASH_MISMATCH")
    try: actual = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError: fail("HELPER_TRUST_INVALID")
    if actual != expected: fail("MANIFEST_HASH_MISMATCH")
PY
SCRIPT_DIR="$layout_bootstrap_script_dir"
source "$SCRIPT_DIR/layout_common.sh"
ROOT_DIR="$LAYOUT_RUNTIME_ROOT"
cd "$ROOT_DIR"
env_value() {
  local key="$1"
  python3 - "$ROOT_DIR" "$key" <<'PY'
import os, stat, sys
root, key = sys.argv[1:]
directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
def check_directory(info):
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0:
        raise ValueError
    if info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX:
        raise ValueError
def open_directory(path):
    fd = os.open("/", directory_flags)
    check_directory(os.fstat(fd))
    try:
        for part in path.strip("/").split("/"):
            if not part:
                continue
            child = os.open(part, directory_flags, dir_fd=fd)
            check_directory(os.fstat(child))
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise
parent = open_directory(os.path.dirname(os.path.join(root, ".env")))
try:
    fd = os.open(".env", os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=parent)
finally:
    os.close(parent)
try:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1 or info.st_mode & 0o022:
        raise ValueError
    chunks = []
    while True:
        chunk = os.read(fd, 65536)
        if not chunk:
            break
        chunks.append(chunk)
finally:
    os.close(fd)
matches = [
    line.partition("=")[2]
    for line in b"".join(chunks).decode("utf-8").splitlines()
    if line and not line.lstrip().startswith("#") and line.partition("=")[0] == key
]
if len(matches) > 1:
    raise SystemExit(2)
if matches:
    print(matches[0])
PY
}
project_name="$(env_value COMPOSE_PROJECT_NAME)"
project_name="${project_name:-remote-ops-p2-003}"
COMPOSE=(docker compose --project-name "$project_name" --project-directory "$ROOT_DIR" --env-file "$ROOT_DIR/.env" -f "$ROOT_DIR/docker-compose.yml")

DEPLOY_LOCK_PATH="/run/lock/remote-ops-p2-003-proxmox-refresh-control.lock"
DEPLOY_GATE_PARENT="/var/lib/remote-ops"
DEPLOY_GATE_DIR="/var/lib/remote-ops/proxmox-refresh-control"
DEPLOY_GATE_FILE="/var/lib/remote-ops/proxmox-refresh-control/inflight.json"
DEPLOY_GUARD_ACTIVE=0
DEPLOY_GUARD_NESTED=0
DEPLOY_LOCK_OWNED=0
DEPLOY_LOCK_INODE=""
DEPLOY_GUARD_ACTION=""
DEPLOY_GUARD_INVOCATION=""
DEPLOY_GUARD_DEADLINE_NS=""
DEPLOY_GUARD_PHASE=""
DEPLOY_GUARD_RESULT_CODE="DEPLOY_OPERATION_IN_PROGRESS"
DEPLOY_SOURCE_COMMIT="UNKNOWN"
DEPLOY_IMAGE="UNKNOWN"
DEPLOY_IMAGE_ID="UNKNOWN"
DEPLOY_COMPOSE_PROJECT="$project_name"
DEPLOY_SERVICE="compose-up"
DEPLOY_CONTAINER_ID="UNKNOWN"

fail() { echo "RESULT: FAIL"; echo "REASON: $*"; exit 1; }

load_deploy_identity() {
  local source_and_id
  DEPLOY_IMAGE="$(env_value API_IMAGE 2>/dev/null || true)"
  [[ -n "$DEPLOY_IMAGE" ]] || DEPLOY_IMAGE="UNKNOWN"
  source_and_id="$(python3 - "$ROOT_DIR" "$DEPLOY_IMAGE" <<'PY'
import json, os, re, stat, sys
root, image = sys.argv[1:]
directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
def check_directory(info):
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0:
        raise ValueError
    if info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX:
        raise ValueError
def read_safe(relative):
    full = os.path.join(root, relative)
    parent = os.path.dirname(full)
    fd = os.open("/", directory_flags)
    try:
        check_directory(os.fstat(fd))
        for part in parent.strip("/").split("/"):
            if not part:
                continue
            child = os.open(part, directory_flags, dir_fd=fd)
            check_directory(os.fstat(child))
            os.close(fd)
            fd = child
        file_fd = os.open(os.path.basename(full), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=fd)
    finally:
        os.close(fd)
    try:
        info = os.fstat(file_fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1 or info.st_mode & 0o022:
            raise ValueError
        chunks = []
        while True:
            chunk = os.read(file_fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(file_fd)
try:
    source = read_safe("offline-images/SOURCE-COMMIT.txt").decode("ascii").strip()
    manifest = json.loads(read_safe("offline-images/MANIFEST.json").decode("utf-8"))
    matches = [row for row in manifest if isinstance(row, dict) and row.get("image") == image]
    if not re.fullmatch(r"[0-9a-f]{40}", source) or len(matches) != 1:
        raise ValueError
    image_id = matches[0].get("image_id")
    if matches[0].get("source_commit") != source or not re.fullmatch(r"sha256:[0-9a-f]{64}", str(image_id)):
        raise ValueError
    print(source + "\t" + image_id)
except (OSError, UnicodeError, ValueError, TypeError, KeyError):
    raise SystemExit(1)
PY
)" || source_and_id=""
  if [[ "$source_and_id" == *$'\t'* ]]; then
    IFS=$'\t' read -r DEPLOY_SOURCE_COMMIT DEPLOY_IMAGE_ID <<< "$source_and_id"
  fi
}

deploy_guard_assert_lock() {
  local path_inode fd_inode info parent_inode
  [[ -f "$DEPLOY_LOCK_PATH" && ! -L "$DEPLOY_LOCK_PATH" ]] || return 1
  path_inode="$(stat -c '%d:%i:%u:%a:%h' -- "$DEPLOY_LOCK_PATH" 2>/dev/null)" || return 1
  fd_inode="$(stat -Lc '%d:%i:%u:%a:%h' -- "/proc/$BASHPID/fd/9" 2>/dev/null)" || return 1
  [[ "$path_inode" == "$fd_inode" && "$path_inode" == "$DEPLOY_LOCK_INODE:0:600:1" ]] || return 1
  info="$(cat "/proc/$BASHPID/fdinfo/9" 2>/dev/null)" || return 1
  printf '%s\n' "$info" | grep -Eq '^[[:space:]]*lock:[[:space:]]+[0-9]+:[[:space:]]+FLOCK[[:space:]]+ADVISORY[[:space:]]+WRITE([[:space:]]|$)' || return 1
  if (( DEPLOY_GUARD_NESTED == 1 )); then
    parent_inode="$(stat -Lc '%d:%i:%u:%a:%h' -- "/proc/$PPID/fd/9" 2>/dev/null)" || return 1
    [[ "$parent_inode" == "$DEPLOY_LOCK_INODE:0:600:1" ]] || return 1
    info="$(cat "/proc/$PPID/fdinfo/9" 2>/dev/null)" || return 1
    printf '%s\n' "$info" | grep -Eq '^[[:space:]]*lock:[[:space:]]+[0-9]+:[[:space:]]+FLOCK[[:space:]]+ADVISORY[[:space:]]+WRITE([[:space:]]|$)' || return 1
  fi
}

deploy_marker() {
  local mode="$1" phase="" result_code="" service="" container_id=""
  if (( $# > 1 )); then phase="$2"; else phase="$DEPLOY_GUARD_PHASE"; fi
  if (( $# > 2 )); then result_code="$3"; else result_code="$DEPLOY_GUARD_RESULT_CODE"; fi
  if (( $# > 3 )); then service="$4"; else service="$DEPLOY_SERVICE"; fi
  if (( $# > 4 )); then container_id="$5"; else container_id="$DEPLOY_CONTAINER_ID"; fi
  python3 - "$mode" "$DEPLOY_GUARD_INVOCATION" "$DEPLOY_GUARD_ACTION" "$phase" "$result_code" "$DEPLOY_GATE_PARENT" "$DEPLOY_GATE_DIR" "$DEPLOY_GATE_FILE" "$DEPLOY_SOURCE_COMMIT" "$DEPLOY_IMAGE" "$DEPLOY_IMAGE_ID" "$DEPLOY_COMPOSE_PROJECT" "$service" "$container_id" <<'PY'
import json, os, re, stat, sys, uuid
(
    mode, invocation, action, phase, result_code, parent, directory, marker,
    source_commit, image, image_id, compose_project, service, container_id,
) = sys.argv[1:]


def make_inflight_payload(
    invocation, action, source_commit, image, image_id, compose_project,
    service, container_id, phase, result_code,
):
    return {
        "version": 2,
        "invocation_id": invocation,
        "action": action,
        "source_commit": source_commit,
        "image": image,
        "image_id": image_id,
        "compose_project": compose_project,
        "service": service,
        "container_id": container_id,
        "phase": phase,
        "result_code": result_code,
    }


def check_directory(info):
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0:
        raise ValueError
    if info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX:
        raise ValueError


def open_directory(path):
    if not os.path.isabs(path):
        raise ValueError
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open("/", flags)
    try:
        check_directory(os.fstat(fd))
        for part in path.strip("/").split("/"):
            if not part:
                continue
            child = os.open(part, flags, dir_fd=fd)
            check_directory(os.fstat(child))
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def open_gate_directory(create=False):
    parent_fd = open_directory("/var/lib")
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        try:
            next_fd = os.open("remote-ops", flags, dir_fd=parent_fd)
        except FileNotFoundError:
            if not create:
                raise
            os.mkdir("remote-ops", 0o755, dir_fd=parent_fd)
            os.fsync(parent_fd)
            next_fd = os.open("remote-ops", flags, dir_fd=parent_fd)
        check_directory(os.fstat(next_fd))
        os.close(parent_fd)
        parent_fd = next_fd
        try:
            directory_fd = os.open("proxmox-refresh-control", flags, dir_fd=parent_fd)
        except FileNotFoundError:
            if not create:
                raise
            os.mkdir("proxmox-refresh-control", 0o700, dir_fd=parent_fd)
            os.fsync(parent_fd)
            directory_fd = os.open("proxmox-refresh-control", flags, dir_fd=parent_fd)
        directory_info = os.fstat(directory_fd)
        check_directory(directory_info)
        if stat.S_IMODE(directory_info.st_mode) != 0o700:
            os.close(directory_fd)
            raise ValueError
        return directory_fd
    finally:
        os.close(parent_fd)


def valid_payload(payload):
    expected = {
        "version", "invocation_id", "action", "source_commit", "image",
        "image_id", "compose_project", "service", "container_id", "phase",
        "result_code",
    }
    if not isinstance(payload, dict) or set(payload) != expected:
        return False
    source = payload.get("source_commit")
    image_value = payload.get("image")
    image_id_value = payload.get("image_id")
    project = payload.get("compose_project")
    container = payload.get("container_id")
    return (
        type(payload.get("version")) is int
        and payload["version"] == 2
        and isinstance(payload.get("invocation_id"), str)
        and bool(re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", payload["invocation_id"]))
        and payload.get("action") in {"deploy", "rollback", "load-images"}
        and isinstance(source, str)
        and (source == "UNKNOWN" or bool(re.fullmatch(r"[0-9a-f]{40}", source)))
        and isinstance(image_value, str)
        and (image_value == "UNKNOWN" or bool(re.fullmatch(r"remote-ops/api:[A-Za-z0-9][A-Za-z0-9._-]{0,127}", image_value)))
        and isinstance(image_id_value, str)
        and (image_id_value == "UNKNOWN" or bool(re.fullmatch(r"sha256:[0-9a-f]{64}", image_id_value)))
        and isinstance(project, str)
        and (project == "UNKNOWN" or bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}", project)))
        and payload.get("service") in {"docker-load", "compose-up", "rollback"}
        and isinstance(container, str)
        and (container in {"UNKNOWN", "NONE"} or bool(re.fullmatch(r"[0-9a-f]{12,64}", container)))
        and payload.get("phase") in {"LOAD_IMAGE_STARTED", "DEPLOY_UP_STARTED", "ROLLBACK_STARTED"}
        and payload.get("result_code") in {"DEPLOY_OPERATION_IN_PROGRESS", "DEPLOY_OPERATION_UNKNOWN"}
    )


def read_payload(directory_fd):
    fd = os.open(marker.split("/")[-1], os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=directory_fd)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1:
            raise ValueError
        chunks = []
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
        payload = json.loads(b"".join(chunks).decode("utf-8"))
        if not valid_payload(payload):
            raise ValueError
        if payload.get("invocation_id") != invocation or payload.get("action") != action:
            raise ValueError
        return payload
    finally:
        os.close(fd)


try:
    if os.path.dirname(parent) != "/var/lib" or os.path.dirname(directory) != parent or os.path.dirname(marker) != directory:
        raise ValueError
    if mode == "check":
        try:
            directory_fd = open_gate_directory()
        except FileNotFoundError:
            print("ABSENT")
            raise SystemExit(1)
        try:
            read_payload(directory_fd)
        except FileNotFoundError:
            print("ABSENT")
            raise SystemExit(1)
        finally:
            os.close(directory_fd)
        print("PRESENT")
    elif mode in {"write", "failure"}:
        directory_fd = open_gate_directory(create=True)
        try:
            try:
                read_payload(directory_fd)
            except FileNotFoundError:
                pass
            payload = make_inflight_payload(
                invocation=invocation,
                action=action,
                source_commit=source_commit,
                image=image,
                image_id=image_id,
                compose_project=compose_project,
                service=service,
                container_id=container_id,
                phase=phase,
                result_code=result_code,
            )
            if not valid_payload(payload):
                raise ValueError
            temporary = ".inflight." + uuid.uuid4().hex
            fd = os.open(
                temporary,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                0o600,
                dir_fd=directory_fd,
            )
            try:
                os.fchmod(fd, 0o600)
                os.fchown(fd, 0, 0)
                with os.fdopen(fd, "w", encoding="utf-8", closefd=False) as out:
                    out.write(json.dumps(payload, sort_keys=True, separators=(",", ":")))
                    out.flush()
                    os.fsync(out.fileno())
            finally:
                os.close(fd)
            os.replace(
                temporary,
                marker.split("/")[-1],
                src_dir_fd=directory_fd,
                dst_dir_fd=directory_fd,
            )
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    elif mode == "clear":
        directory_fd = open_gate_directory()
        try:
            read_payload(directory_fd)
            info = os.stat(marker.split("/")[-1], dir_fd=directory_fd, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1:
                raise ValueError
            os.unlink(marker.split("/")[-1], dir_fd=directory_fd)
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    else:
        raise ValueError
except (OSError, UnicodeError, ValueError, TypeError):
    raise SystemExit(1)
PY
}

deploy_guard_exit() {
  local rc=$?
  if (( DEPLOY_GUARD_ACTIVE == 1 && DEPLOY_LOCK_OWNED == 1 )); then
    if ! deploy_guard_assert_lock; then
      echo "RESULT: FAIL"
      echo "CODE: CONTROL_LOCK_LOST"
      rc=1
    elif (( rc != 0 )) && [[ -n "$DEPLOY_GUARD_PHASE" ]]; then
      DEPLOY_GUARD_RESULT_CODE="DEPLOY_OPERATION_UNKNOWN"
      if ! deploy_marker failure "$DEPLOY_GUARD_PHASE" "$DEPLOY_GUARD_RESULT_CODE" "$DEPLOY_SERVICE" "$DEPLOY_CONTAINER_ID"; then
        echo "RESULT: FAIL"
        echo "CODE: CONTROL_PRECONDITION_CHANGED"
        rc=1
      fi
    fi
    if ! flock -u 9; then
      echo "RESULT: FAIL"
      echo "CODE: CONTROL_LOCK_LOST"
      rc=1
    fi
    DEPLOY_LOCK_OWNED=0
  fi
  return "$rc"
}

begin_deploy_guard() {
  local requested_action="$1" name marker_state
  DEPLOY_GUARD_ACTIVE=1
  if [[ -v REMOTE_OPS_DEPLOY_INVOCATION_ID ]]; then
    DEPLOY_GUARD_NESTED=1
    [[ -v REMOTE_OPS_DEPLOY_PARENT_ACTION && -v REMOTE_OPS_DEPLOY_DEADLINE_NS ]] || fail "CONTROL_PRECONDITION_CHANGED"
    DEPLOY_GUARD_INVOCATION="$REMOTE_OPS_DEPLOY_INVOCATION_ID"
    DEPLOY_GUARD_ACTION="$REMOTE_OPS_DEPLOY_PARENT_ACTION"
    DEPLOY_GUARD_DEADLINE_NS="$REMOTE_OPS_DEPLOY_DEADLINE_NS"
    [[ "$DEPLOY_GUARD_INVOCATION" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] || fail "CONTROL_PRECONDITION_CHANGED"
    [[ "$DEPLOY_GUARD_ACTION" == rollback && "$requested_action" == deploy && "$DEPLOY_GUARD_DEADLINE_NS" =~ ^[0-9]+$ ]] || fail "CONTROL_PRECONDITION_CHANGED"
    DEPLOY_LOCK_INODE="$(stat -c '%d:%i' -- "$DEPLOY_LOCK_PATH" 2>/dev/null)" || fail "CONTROL_LOCK_LOST"
    deploy_guard_assert_lock || fail "CONTROL_LOCK_LOST"
    deploy_marker check || fail "RESIDUAL_GATE_BLOCKED"
    return 0
  fi
  for name in DOCKER_HOST DOCKER_CONTEXT COMPOSE_FILE COMPOSE_PROFILES COMPOSE_PATH_SEPARATOR API_IMAGE OFFLINE_IMAGE_DIR APP_DATABASE_URL APP_PROXMOX_API_TOKEN APP_PROXMOX_CA_CERT_FILE APP_PROXMOX_BACKGROUND_REFRESH_ENABLED; do
    [[ ! -v "$name" ]] || fail "CONTROL_PRECONDITION_CHANGED"
  done
  DEPLOY_GUARD_ACTION="$requested_action"
  DEPLOY_GUARD_INVOCATION="$(python3 -c 'import uuid; print(uuid.uuid4())')" || fail "CONTROL_PRECONDITION_CHANGED"
  DEPLOY_GUARD_DEADLINE_NS="$(python3 -c 'import time; print(time.monotonic_ns()+1800_000_000_000)')" || fail "CONTROL_PRECONDITION_CHANGED"
  export REMOTE_OPS_DEPLOY_INVOCATION_ID="$DEPLOY_GUARD_INVOCATION"
  export REMOTE_OPS_DEPLOY_PARENT_ACTION="$DEPLOY_GUARD_ACTION"
  export REMOTE_OPS_DEPLOY_DEADLINE_NS="$DEPLOY_GUARD_DEADLINE_NS"
  if ! python3 - "$DEPLOY_LOCK_PATH" <<'PY'
import os, stat, sys
path = sys.argv[1]
parent = os.path.dirname(path)
directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
parent_fd = -1
lock_fd = -1
try:
    parent_fd = os.open("/", directory_flags)
    root_info = os.fstat(parent_fd)
    if not stat.S_ISDIR(root_info.st_mode) or root_info.st_uid != 0: raise SystemExit(2)
    for part in parent.split("/"):
        if not part: continue
        child_fd = os.open(part, directory_flags, dir_fd=parent_fd)
        info = os.fstat(child_fd)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0:
            os.close(child_fd)
            raise SystemExit(2)
        if info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX:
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
    if not stat.S_ISREG(item.st_mode) or item.st_uid != 0 or stat.S_IMODE(item.st_mode) != 0o600 or item.st_nlink != 1:
        raise SystemExit(2)
    if created:
        os.fchown(lock_fd, 0, 0)
        os.fsync(lock_fd)
    os.fsync(parent_fd)
except OSError: raise SystemExit(2)
finally:
    if lock_fd >= 0: os.close(lock_fd)
    if parent_fd >= 0: os.close(parent_fd)
PY
  then
    fail "CONTROL_LOCK_LOST"
  fi
  exec 9<>"$DEPLOY_LOCK_PATH" || fail "CONTROL_LOCK_LOST"
  flock -n 9 || fail "CONTROL_LOCK_BUSY"
  DEPLOY_LOCK_OWNED=1
  DEPLOY_LOCK_INODE="$(stat -c '%d:%i' -- "$DEPLOY_LOCK_PATH" 2>/dev/null)" || fail "CONTROL_LOCK_LOST"
  [[ "$DEPLOY_LOCK_INODE" =~ ^[0-9]+:[0-9]+$ ]] || fail "CONTROL_LOCK_LOST"
  trap deploy_guard_exit EXIT
  deploy_guard_assert_lock || fail "CONTROL_LOCK_LOST"
  marker_state="$(deploy_marker check 2>/dev/null || true)"
  [[ "$marker_state" == ABSENT ]] || fail "RESIDUAL_GATE_BLOCKED"
}

deploy_guard_update() {
  load_deploy_identity
  DEPLOY_GUARD_PHASE="$1"
  DEPLOY_GUARD_RESULT_CODE="DEPLOY_OPERATION_IN_PROGRESS"
  case "$DEPLOY_GUARD_PHASE" in
    LOAD_IMAGE_STARTED) DEPLOY_SERVICE="docker-load" ;;
    DEPLOY_UP_STARTED) DEPLOY_SERVICE="compose-up" ;;
    ROLLBACK_STARTED)
      DEPLOY_SERVICE="rollback"
      DEPLOY_SOURCE_COMMIT="UNKNOWN"
      DEPLOY_IMAGE="UNKNOWN"
      DEPLOY_IMAGE_ID="UNKNOWN"
      ;;
    *) fail "CONTROL_PRECONDITION_CHANGED" ;;
  esac
  DEPLOY_CONTAINER_ID="UNKNOWN"
  deploy_guard_assert_lock || fail "CONTROL_LOCK_LOST"
  if (( DEPLOY_GUARD_NESTED == 1 )); then deploy_marker check || fail "RESIDUAL_GATE_BLOCKED"
  else deploy_marker write "$DEPLOY_GUARD_PHASE" "$DEPLOY_GUARD_RESULT_CODE" "$DEPLOY_SERVICE" "$DEPLOY_CONTAINER_ID" || fail "CONTROL_PRECONDITION_CHANGED"; fi
  deploy_guard_assert_lock || fail "CONTROL_LOCK_LOST"
}

complete_deploy_guard() {
  deploy_guard_assert_lock || fail "CONTROL_LOCK_LOST"
  if (( DEPLOY_GUARD_NESTED == 1 )); then
    deploy_marker check || fail "RESIDUAL_GATE_BLOCKED"
  else
    marker_state="$(deploy_marker check 2>/dev/null || true)"
    if [[ "$marker_state" == PRESENT ]]; then deploy_marker clear || fail "CONTROL_PRECONDITION_CHANGED"
    elif [[ "$marker_state" != ABSENT ]]; then fail "RESIDUAL_GATE_BLOCKED"; fi
    deploy_guard_assert_lock || fail "CONTROL_LOCK_LOST"
    flock -u 9 || fail "CONTROL_LOCK_LOST"
    DEPLOY_LOCK_OWNED=0
  fi
  DEPLOY_GUARD_ACTIVE=0
}

run_bounded() {
  local cap="$1" rc
  shift
  deploy_guard_assert_lock || fail "CONTROL_LOCK_LOST"
  if python3 - "$DEPLOY_GUARD_DEADLINE_NS" "$cap" "$@" <<'PY'
import os, signal, subprocess, sys, time
deadline, cap, argv = int(sys.argv[1]), float(sys.argv[2]), sys.argv[3:]
limit = min(cap, (deadline-time.monotonic_ns())/1_000_000_000)
if limit <= 0 or not argv: raise SystemExit(124)
kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "start_new_session": True}
if argv[0] == "bash": kwargs["pass_fds"] = (9,)
try:
    child = subprocess.Popen(argv, **kwargs)
    try: code = child.wait(timeout=limit)
    except subprocess.TimeoutExpired:
        try: os.killpg(child.pid, signal.SIGTERM)
        except ProcessLookupError: pass
        try: child.wait(timeout=2)
        except subprocess.TimeoutExpired:
            try: os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError: pass
            try: child.wait(timeout=3)
            except subprocess.TimeoutExpired: pass
        raise SystemExit(124)
except OSError: raise SystemExit(127)
raise SystemExit(code if code >= 0 else 128-code)
PY
  then rc=0; else rc=$?; fi
  deploy_guard_assert_lock || fail "CONTROL_LOCK_LOST"
  return "$rc"
}

run_preflight() {
  if (( DEPLOY_GUARD_ACTIVE == 1 )); then run_bounded 300 bash "$ROOT_DIR/scripts/ubuntu-preflight.sh"
  else bash "$ROOT_DIR/scripts/ubuntu-preflight.sh"; fi
}

require_interactive_tty() {
  if [[ ! -t 0 || ! -t 1 ]]; then
    fail 'bootstrap-admin requires a real interactive TTY on stdin and stdout; run it manually from a company Ubuntu terminal; AI/automation may only run preflight or display this instruction and must not provide or enter a password'
  fi
}

reload_guacamole_catalog() {
  local guacamole_port
  guacamole_port="$(env_value GUACAMOLE_BIND_PORT)"
  guacamole_port="${guacamole_port:-8180}"

  # Recreate only Guacamole so its extension reloads the atomically replaced
  # catalog.  Never pull, build, recreate dependencies, or print catalog data.
  "${COMPOSE[@]}" up -d --pull never --no-build --no-deps --force-recreate guacamole

  local attempt
  for attempt in $(seq 1 60); do
    if "${COMPOSE[@]}" ps --status running --services guacamole | grep -Fxq guacamole && \
      http_proxy= https_proxy= all_proxy= HTTP_PROXY= HTTPS_PROXY= ALL_PROXY= \
      curl --noproxy '*' --silent --show-error --fail --max-time 3 \
        "http://127.0.0.1:${guacamole_port}/guacamole/" >/dev/null 2>&1; then
      echo "RESULT: PASS"
      echo "ACTION: reload-guacamole-catalog"
      echo "CHECK: guacamole-catalog-reloaded"
      return 0
    fi
    sleep 1
  done
  fail "Guacamole did not become healthy after catalog reload"
}

cleanup_empty_database_probe() {
  "${COMPOSE[@]}" --profile validation rm -sf \
    p2-003e-empty-validator p2-003e-empty-mysql >/dev/null 2>&1 || true
}

run_empty_database_probe() {
  cleanup_empty_database_probe
  if ! "${COMPOSE[@]}" --profile validation up -d --pull never --no-build \
    --no-deps --wait --wait-timeout 120 p2-003e-empty-mysql; then
    cleanup_empty_database_probe
    fail "disposable P2-003E MySQL 8.4 did not become healthy"
  fi
  local result=0
  "${COMPOSE[@]}" --profile validation run --rm --no-deps --pull never \
    p2-003e-empty-validator || result=$?
  cleanup_empty_database_probe
  (( result == 0 )) || fail "disposable migrated MySQL 8.4 empty-data probe failed"
  echo "RESULT: PASS"
  echo "CHECK: p2-003e-empty-mysql84-fail-closed"
}

load_images() {
  load_deploy_identity
  local image_dir="${OFFLINE_IMAGE_DIR:-$LAYOUT_IMAGE_DIR}"
  [[ -d "$image_dir" ]] || fail "offline image directory is missing"
  shopt -s nullglob
  local archives=("$image_dir"/*.tar)
  (( ${#archives[@]} > 0 )) || fail "no offline image TAR files found"
  for archive in "${archives[@]}"; do
    echo "Loading offline image archive: $(basename "$archive")"
    if (( DEPLOY_GUARD_ACTIVE == 1 )); then
      deploy_guard_update "LOAD_IMAGE_STARTED"
      run_bounded 300 docker load --input "$archive" || fail "docker load failed"
    else
      docker load --input "$archive" >/dev/null || fail "docker load failed"
    fi
  done
  local source_commit="$DEPLOY_SOURCE_COMMIT"
  [[ "$source_commit" =~ ^[0-9a-f]{40}$ ]] || fail "CONTROL_PRECONDITION_CHANGED"
  if (( DEPLOY_GUARD_ACTIVE == 1 )); then
    run_bounded 30 bash "$ROOT_DIR/scripts/validate-image-provenance.sh" loaded "$image_dir/MANIFEST.json" "$source_commit" || fail "loaded image provenance contract was rejected"
  else
    bash "$ROOT_DIR/scripts/validate-image-provenance.sh" loaded "$image_dir/MANIFEST.json" "$source_commit" || fail "loaded image provenance contract was rejected"
  fi
}

case "${1:-}" in
  bind-extension-jar)
    bash "$ROOT_DIR/scripts/bind-extension-jar.sh"
    ;;
  preflight) run_preflight ;;
  config) run_preflight; "${COMPOSE[@]}" config >/dev/null; echo "RESULT: PASS"; echo "ACTION: config" ;;
  load-images)
    begin_deploy_guard "load-images"
    run_preflight
    load_images
    complete_deploy_guard
    echo "RESULT: PASS"; echo "ACTION: load-images"
    ;;
  deploy)
    begin_deploy_guard "deploy"
    run_preflight
    load_images
    deploy_guard_update "DEPLOY_UP_STARTED"
    run_bounded 180 docker compose --project-name "$project_name" --project-directory "$ROOT_DIR" --env-file "$ROOT_DIR/.env" -f "$ROOT_DIR/docker-compose.yml" up -d --no-build --remove-orphans
    complete_deploy_guard
    echo "RESULT: PASS"; echo "ACTION: deploy"
    ;;
  status)
    run_preflight
    "${COMPOSE[@]}" ps -a
    echo "RESULT: PASS"; echo "ACTION: status"
    ;;
  logs)
    run_preflight
    "${COMPOSE[@]}" logs --tail="${2:-100}" --no-color
    ;;
  validate)
    run_preflight
    bash "$ROOT_DIR/scripts/ubuntu-validate.sh"
    run_empty_database_probe
    ;;
  p2-003e-empty-db-test)
    run_preflight
    run_empty_database_probe
    ;;
  p2-003e-precheck)
    run_preflight
    bash "$ROOT_DIR/scripts/p2-003e-precheck.sh"
    ;;
  p2-003e-record-readiness)
    run_preflight
    bash "$ROOT_DIR/scripts/p2-003e-record-readiness.sh"
    ;;
  reload-guacamole-catalog)
    run_preflight
    reload_guacamole_catalog
    ;;
  bootstrap-admin)
    require_interactive_tty
    run_preflight
    "${COMPOSE[@]}" --profile admin run --rm --interactive --tty admin-cli
    ;;
  sync-now)
    run_preflight
    # Recreate the sole Feishu-egress member so all current .env values are in
    # force before the controlled run.  The command executes inside that same
    # persistent container; no second network member is created.
    "${COMPOSE[@]}" up -d --pull never --no-build --no-deps --force-recreate sync-worker
    "${COMPOSE[@]}" exec -T sync-worker /usr/local/bin/remote-ops-runtime-env \
      python -m app.tasks.feishu_sync
    ;;
  rollback)
    begin_deploy_guard "rollback"
    deploy_guard_update "ROLLBACK_STARTED"
    previous=""
    if (( $# > 1 )); then
      previous="$2"
    elif [[ -v PREVIOUS_PACKAGE_DIR ]]; then
      previous="$PREVIOUS_PACKAGE_DIR"
    fi
    run_bounded 1800 bash "$ROOT_DIR/scripts/rollback.sh" "$previous" || fail "rollback operation failed"
    complete_deploy_guard
    echo "RESULT: PASS"; echo "ACTION: rollback"
    ;;
  *)
    echo "Usage: $0 {bind-extension-jar|preflight|config|load-images|deploy|status|logs [N]|validate|p2-003e-empty-db-test|reload-guacamole-catalog|p2-003e-precheck|p2-003e-record-readiness|bootstrap-admin|sync-now|rollback [PREVIOUS_PACKAGE_DIR]}"
    exit 2
    ;;
esac
