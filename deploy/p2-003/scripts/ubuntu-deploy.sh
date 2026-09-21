#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"
env_value() {
  local key="$1"
  awk -F= -v target="$key" '
    $0 !~ /^[[:space:]]*#/ && $1 == target {
      sub(/^[^=]*=/, "")
      print
      exit
    }
  ' "$ROOT_DIR/.env"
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

fail() { echo "RESULT: FAIL"; echo "REASON: $*"; exit 1; }

deploy_guard_assert_lock() {
  local path_inode fd_inode info parent_inode
  [[ -f "$DEPLOY_LOCK_PATH" && ! -L "$DEPLOY_LOCK_PATH" ]] || return 1
  path_inode="$(stat -c '%d:%i:%u:%a:%h' -- "$DEPLOY_LOCK_PATH" 2>/dev/null)" || return 1
  fd_inode="$(stat -Lc '%d:%i:%u:%a:%h' -- "/proc/$BASHPID/fd/9" 2>/dev/null)" || return 1
  [[ "$path_inode" == "$fd_inode" && "$path_inode" == "$DEPLOY_LOCK_INODE:0:600:1" ]] || return 1
  info="$(cat "/proc/$BASHPID/fdinfo/9" 2>/dev/null)" || return 1
  printf '%s\n' "$info" | grep -Eq '^[[:space:]]*lock:[[:space:]]+[0-9]+:[[:space:]]+FLOCK ADVISORY WRITE([[:space:]]|$)' || return 1
  if (( DEPLOY_GUARD_NESTED == 1 )); then
    parent_inode="$(stat -Lc '%d:%i:%u:%a:%h' -- "/proc/$PPID/fd/9" 2>/dev/null)" || return 1
    [[ "$parent_inode" == "$DEPLOY_LOCK_INODE:0:600:1" ]] || return 1
    info="$(cat "/proc/$PPID/fdinfo/9" 2>/dev/null)" || return 1
    printf '%s\n' "$info" | grep -Eq '^[[:space:]]*lock:[[:space:]]+[0-9]+:[[:space:]]+FLOCK ADVISORY WRITE([[:space:]]|$)' || return 1
  fi
}

deploy_marker() {
  local mode="$1" state=""
  if (( $# > 1 )); then state="$2"; fi
  python3 - "$mode" "$DEPLOY_GUARD_INVOCATION" "$DEPLOY_GUARD_ACTION" "$state" "$DEPLOY_GATE_PARENT" "$DEPLOY_GATE_DIR" "$DEPLOY_GATE_FILE" <<'PY'
import json, os, stat, sys, uuid
mode, invocation, action, state, parent, directory, marker = sys.argv[1:]
def validate():
    p, d, m = os.lstat(parent), os.lstat(directory), os.lstat(marker)
    if not stat.S_ISDIR(p.st_mode) or stat.S_ISLNK(p.st_mode) or p.st_uid != 0 or p.st_mode & 0o022: raise ValueError
    if not stat.S_ISDIR(d.st_mode) or stat.S_ISLNK(d.st_mode) or d.st_uid != 0 or stat.S_IMODE(d.st_mode) != 0o700: raise ValueError
    if not stat.S_ISREG(m.st_mode) or stat.S_ISLNK(m.st_mode) or m.st_uid != 0 or stat.S_IMODE(m.st_mode) != 0o600 or m.st_nlink != 1: raise ValueError
    payload = json.load(open(marker, encoding="utf-8"))
    if set(payload) != {"version", "invocation_id", "action", "state"} or payload["version"] != 1: raise ValueError
    if payload["invocation_id"] != invocation or payload["action"] != action: raise ValueError
    return payload
try:
    if mode == "check":
        try: p = os.lstat(parent)
        except FileNotFoundError: print("ABSENT"); raise SystemExit(1)
        if not stat.S_ISDIR(p.st_mode) or stat.S_ISLNK(p.st_mode) or p.st_uid != 0 or p.st_mode & 0o022: raise ValueError
        try: d = os.lstat(directory)
        except FileNotFoundError: print("ABSENT"); raise SystemExit(1)
        if not stat.S_ISDIR(d.st_mode) or stat.S_ISLNK(d.st_mode) or d.st_uid != 0 or stat.S_IMODE(d.st_mode) != 0o700: raise ValueError
        try: m = os.lstat(marker)
        except FileNotFoundError: print("ABSENT"); raise SystemExit(1)
        if not stat.S_ISREG(m.st_mode) or stat.S_ISLNK(m.st_mode) or m.st_uid != 0 or stat.S_IMODE(m.st_mode) != 0o600 or m.st_nlink != 1: raise ValueError
        payload = json.load(open(marker, encoding="utf-8"))
        if set(payload) != {"version", "invocation_id", "action", "state"} or payload["version"] != 1: raise ValueError
        if payload["invocation_id"] != invocation or payload["action"] != action: raise ValueError
        print("PRESENT")
    elif mode == "write":
        try: p = os.lstat(parent)
        except FileNotFoundError:
            fd = os.open("/var/lib", os.O_RDONLY | os.O_DIRECTORY)
            os.mkdir(parent, 0o755); os.fsync(fd); os.close(fd); p = os.lstat(parent)
        if not stat.S_ISDIR(p.st_mode) or stat.S_ISLNK(p.st_mode) or p.st_uid != 0 or p.st_mode & 0o022: raise ValueError
        try: d = os.lstat(directory)
        except FileNotFoundError:
            fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
            os.mkdir(directory, 0o700); os.fsync(fd); os.close(fd); d = os.lstat(directory)
        if not stat.S_ISDIR(d.st_mode) or stat.S_ISLNK(d.st_mode) or d.st_uid != 0 or stat.S_IMODE(d.st_mode) != 0o700: raise ValueError
        try: validate()
        except FileNotFoundError: pass
        payload = {"version": 1, "invocation_id": invocation, "action": action, "state": state}
        temporary = marker + ".tmp." + uuid.uuid4().hex
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(fd, 0o600)
            os.fchown(fd, 0, 0)
            with os.fdopen(fd, "w", encoding="utf-8", closefd=False) as out:
                out.write(json.dumps(payload, sort_keys=True, separators=(",", ":")))
                out.flush(); os.fsync(out.fileno())
        finally: os.close(fd)
        os.replace(temporary, marker)
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try: os.fsync(fd)
        finally: os.close(fd)
    elif mode == "clear":
        validate(); os.unlink(marker)
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try: os.fsync(fd)
        finally: os.close(fd)
    else: raise ValueError
except (OSError, ValueError, TypeError):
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
path = sys.argv[1]; parent = os.path.dirname(path)
try:
    info = os.lstat(parent)
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_uid != 0: raise SystemExit(2)
    if info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX: raise SystemExit(2)
    try: fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        item = os.lstat(path)
        if not stat.S_ISREG(item.st_mode) or stat.S_ISLNK(item.st_mode): raise SystemExit(2)
        if item.st_uid != 0 or stat.S_IMODE(item.st_mode) != 0o600 or item.st_nlink != 1: raise SystemExit(2)
        raise SystemExit(0)
    try: os.fchmod(fd, 0o600); os.fchown(fd, 0, 0); os.fsync(fd)
    finally: os.close(fd)
    fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
    try: os.fsync(fd)
    finally: os.close(fd)
except OSError: raise SystemExit(2)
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
  deploy_guard_assert_lock || fail "CONTROL_LOCK_LOST"
  if (( DEPLOY_GUARD_NESTED == 1 )); then deploy_marker check || fail "RESIDUAL_GATE_BLOCKED"
  else deploy_marker write "$1" || fail "CONTROL_PRECONDITION_CHANGED"; fi
  deploy_guard_assert_lock || fail "CONTROL_LOCK_LOST"
}

complete_deploy_guard() {
  deploy_guard_assert_lock || fail "CONTROL_LOCK_LOST"
  if (( DEPLOY_GUARD_NESTED == 1 )); then
    deploy_marker check || fail "RESIDUAL_GATE_BLOCKED"
  else
    marker_state="$(deploy_marker check 2>/dev/null || true)"
    if [[ "$marker_state" == PRESENT ]]; then deploy_marker clear "" || fail "CONTROL_PRECONDITION_CHANGED"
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
  local image_dir="${OFFLINE_IMAGE_DIR:-$ROOT_DIR/offline-images}"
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
  local source_commit
  source_commit="$(tr -d '[:space:]' < "$image_dir/SOURCE-COMMIT.txt")"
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
