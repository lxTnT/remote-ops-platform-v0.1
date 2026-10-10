#!/usr/bin/env bash
set -euo pipefail

# Validate that the runtime extension belongs to this unpacked delivery
# directory. This script intentionally emits no path, environment content or
# secret; callers provide the fixed failure context.
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
layout_bootstrap_python=/usr/bin/python3
if [[ ! -x "$layout_bootstrap_python" ]]; then layout_bootstrap_python=/usr/local/bin/python3; fi
if [[ ! -x "$layout_bootstrap_python" ]]; then echo 'RUNTIME_LAYOUT_ERROR=BOOTSTRAP_UNAVAILABLE' >&2; exit 1; fi
"$layout_bootstrap_python" -I -B - "$ROOT_DIR" <<'PY'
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
source "$ROOT_DIR/layout_common.sh" || exit 1
PACKAGE_ROOT="$LAYOUT_PACKAGE_ROOT"
RUNTIME_ROOT="$LAYOUT_RUNTIME_ROOT"
ENV_FILE="$RUNTIME_ROOT/.env"
EXPECTED_JAR="$PACKAGE_ROOT/extensions/remote-ops-guacamole.jar"
EXPECTED_SIDECAR="$PACKAGE_ROOT/extensions/remote-ops-guacamole.jar.sha256"
EXPECTED_MANIFEST="$PACKAGE_ROOT/MANIFEST-SHA256.txt"

fail() {
  exit 1
}

env_value() {
  local key="$1"
  awk -F= -v target="$key" '
    $0 !~ /^[[:space:]]*#/ && $1 == target {
      sub(/^[^=]*=/, "")
      print
      exit
    }
  ' "$ENV_FILE"
}

resolve_path() {
  local value="$1"
  if [[ "$value" = /* ]]; then
    printf '%s' "$value"
  else
    printf '%s/%s' "$RUNTIME_ROOT" "$value"
  fi
}

[[ -r "$ENV_FILE" ]] || fail
[[ -f "$EXPECTED_JAR" && -r "$EXPECTED_JAR" ]] || fail
[[ -f "$EXPECTED_SIDECAR" && -r "$EXPECTED_SIDECAR" ]] || fail
[[ -f "$EXPECTED_MANIFEST" && -r "$EXPECTED_MANIFEST" ]] || fail
[[ "$(realpath -e "$EXPECTED_SIDECAR")" == "$EXPECTED_SIDECAR" ]] || fail
[[ "$(realpath -e "$EXPECTED_MANIFEST")" == "$EXPECTED_MANIFEST" ]] || fail

configured_jar="$(env_value GUACAMOLE_EXTENSION_JAR_HOST_PATH)"
[[ -n "$configured_jar" ]] || fail
configured_realpath="$(realpath -e "$(resolve_path "$configured_jar")")" || fail
[[ "$configured_realpath" == "$EXPECTED_JAR" ]] || fail
configured_sha="$(env_value GUACAMOLE_EXTENSION_JAR_SHA256)"
[[ "$configured_sha" =~ ^[0-9a-fA-F]{64}$ ]] || fail

sidecar_sha="$(awk '
  NF {
    count++
    if (count != 1 || $2 != "remote-ops-guacamole.jar") exit 2
    print $1
  }
  END { if (count != 1) exit 2 }
' "$EXPECTED_SIDECAR")" || fail
[[ "$sidecar_sha" =~ ^[0-9a-fA-F]{64}$ ]] || fail

manifest_sha="$(awk '
  $2 == "extensions/remote-ops-guacamole.jar" {
    count++
    print $1
  }
  END { if (count != 1) exit 2 }
' "$EXPECTED_MANIFEST")" || fail
[[ "$manifest_sha" =~ ^[0-9a-fA-F]{64}$ ]] || fail

actual_sha="$(sha256sum "$EXPECTED_JAR" | awk '{print $1}')" || fail
[[ "$actual_sha" =~ ^[0-9a-fA-F]{64}$ ]] || fail
[[ "${actual_sha,,}" == "${sidecar_sha,,}" ]] || fail
[[ "${actual_sha,,}" == "${manifest_sha,,}" ]] || fail
[[ "${actual_sha,,}" == "${configured_sha,,}" ]] || fail

exit 0
