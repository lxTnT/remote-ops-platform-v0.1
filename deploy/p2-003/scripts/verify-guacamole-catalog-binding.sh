#!/usr/bin/env bash
# Verify the file referenced by the unique actual Java process, rather than
# docker exec's original Compose ENV. This is not a Java-memory attestation.
# Digests and paths are deliberately never printed.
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

fail() { echo 'RESULT: FAIL'; echo "REASON: $*"; exit 1; }
env_value() {
  layout_env_value "$1"
}

[[ -r "$ROOT_DIR/.env" ]] || fail '.env is missing or unreadable'
catalog_path="$(env_value GUACAMOLE_CONNECTION_CATALOG_HOST_PATH)"
[[ -n "$catalog_path" ]] || fail 'GUACAMOLE_CONNECTION_CATALOG_HOST_PATH is empty in .env'
[[ "$catalog_path" = /* ]] || catalog_path="$ROOT_DIR/${catalog_path#./}"
[[ -r "$catalog_path" ]] || fail 'Guacamole catalog is missing or unreadable'

project_name="$(env_value COMPOSE_PROJECT_NAME)"
project_name="${project_name:-remote-ops-p2-003}"
COMPOSE=(docker compose --project-name "$project_name" --project-directory "$ROOT_DIR" --env-file "$ROOT_DIR/.env" -f "$ROOT_DIR/docker-compose.yml")
"${COMPOSE[@]}" config --quiet >/dev/null || fail 'Compose configuration is invalid'
"${COMPOSE[@]}" ps --status running --services guacamole | grep -Fxq guacamole \
  || fail 'Guacamole must be running before readiness validation'

host_digest="$(sha256sum "$catalog_path" | awk '{print $1}')"
container_digest=''
guacamole_id="$("${COMPOSE[@]}" ps --status running -q --no-trunc guacamole)"
[[ "$guacamole_id" =~ ^[0-9a-f]{64}$ ]] || fail 'Guacamole identity is not unique'
identity_before="$(docker inspect --format '{{.Id}} {{.Image}} {{.State.StartedAt}} {{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}}' "$guacamole_id")"
loaded_catalog_reader="$(cat <<'REMOTEOPS_LOADED_CATALOG_READER'
set -eu
count=0
selected=''
selected_start=''
selected_executable=''
value=''
for process in /proc/[0-9]*; do
  executable=$(readlink "$process/exe" 2>/dev/null || true)
  case "$executable" in */java) ;; *) continue ;; esac
  started=$(awk '{print $22}' "$process/stat")
  current=$(grep -az '^REMOTE_OPS_CONNECTION_CATALOG_FILE=' "$process/environ" | tr '\000' '\n')
  case "$current" in *'
'*) exit 78 ;; esac
  current=${current#REMOTE_OPS_CONNECTION_CATALOG_FILE=}
  test -n "$current" || continue
  count=$((count + 1)); value=$current; selected=$process
  selected_start=$started; selected_executable=$executable
done
test "$count" = 1
start=$selected_start
test -n "$start"
case "$value" in /tmp/remote-ops-guacamole-secrets.*/connection_catalog) ;; *) exit 78 ;; esac
printf '%s\n' "$value" | LC_ALL=C grep -Eq '^/tmp/remote-ops-guacamole-secrets\.[A-Za-z0-9]{10}/connection_catalog$'
test ! -L "$value"; test -f "$value"
test ! -L "$(dirname "$value")"
test "$(stat -c '%u:%a' "$value")" = '1001:400'
test "$(stat -c '%u:%a' "$(dirname "$value")")" = '1001:700'
file_identity=$(stat -c '%d:%i:%s:%u:%a:%Y:%Z' "$value")
digest=$(sha256sum "$value")
test ! -L "$value"; test ! -L "$(dirname "$value")"
test "$(stat -c '%d:%i:%s:%u:%a:%Y:%Z' "$value")" = "$file_identity"
test "$(awk '{print $22}' "$selected/stat")" = "$start"
again=$(grep -az '^REMOTE_OPS_CONNECTION_CATALOG_FILE=' "$selected/environ" | tr '\000' '\n')
case "$again" in *'
'*) exit 78 ;; esac
again=${again#REMOTE_OPS_CONNECTION_CATALOG_FILE=}
test "$again" = "$value"
test "$(readlink "$selected/exe")" = "$selected_executable"
again_count=0
for process in /proc/[0-9]*; do
  executable=$(readlink "$process/exe" 2>/dev/null || true)
  case "$executable" in */java) again_count=$((again_count + 1)); test "$process" = "$selected" ;; esac
done
test "$again_count" = 1
printf '%s\n' "$digest"
REMOTEOPS_LOADED_CATALOG_READER
)"
if ! container_digest="$(docker exec --user 1001:1001 "$guacamole_id" sh -eu -c "$loaded_catalog_reader" 2>/dev/null | awk 'NR == 1 { print $1 }')"; then
  fail 'running Guacamole Java catalog file cannot be verified'
fi
identity_after="$(docker inspect --format '{{.Id}} {{.Image}} {{.State.StartedAt}} {{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}}' "$guacamole_id")"
[[ "$identity_before" == "$identity_after" && "$identity_after" == *" $project_name guacamole" ]] || fail 'Guacamole identity changed during validation'

[[ "$host_digest" =~ ^[0-9a-f]{64}$ ]] || fail 'host catalog digest cannot be calculated'
[[ "$container_digest" =~ ^[0-9a-f]{64}$ ]] || fail 'running Guacamole catalog digest is invalid'
[[ "$host_digest" == "$container_digest" ]] || \
  fail 'catalog changed after Guacamole start; run reload-guacamole-catalog, then create a fresh readiness gate and launch'

echo 'RESULT: PASS'
echo 'CHECK: guacamole-running-catalog-matches-host'
