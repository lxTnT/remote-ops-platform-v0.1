#!/usr/bin/env bash
set -euo pipefail

# Bind the extension from this package only. The command is idempotent and
# rewrites exactly one non-secret .env key; it never prints .env or any path
# outside the current package.
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LEGACY_R2_SOURCE_COMMIT='1c7833258a9f8a0c96380de3b0ccf28e18a87c6e'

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

fail() {
  echo "RESULT: FAIL"
  echo "REASON: current package extension JAR binding failed"
  exit 1
}

CURRENT_PACKAGE_ROOT="$LAYOUT_PACKAGE_ROOT"
CURRENT_RUNTIME_ROOT="$LAYOUT_RUNTIME_ROOT"
PACKAGE_ROOT="$CURRENT_PACKAGE_ROOT"
RUNTIME_ROOT="$CURRENT_RUNTIME_ROOT"
EXPECTED_SOURCE_COMMIT=''
if [[ "$#" -ne 0 ]]; then
  if [[ "$#" -eq 2 && "$1" == '--legacy-r2' ]]; then
    EXPECTED_SOURCE_COMMIT="$LEGACY_R2_SOURCE_COMMIT"
    package_input="$2"
  elif [[ "$#" -eq 3 && "$1" == '--approved-fe012-r5' && "$3" =~ ^[0-9a-f]{40}$ ]]; then
    EXPECTED_SOURCE_COMMIT="$3"
    package_input="$2"
  else
    fail
  fi
  previous_layout_json="$(layout_resolve_json "$package_input")" || fail
  PACKAGE_ROOT="$(layout_value_from root "$previous_layout_json")" || fail
  RUNTIME_ROOT="$(layout_value_from runtime_root "$previous_layout_json")" || fail
  [[ "$PACKAGE_ROOT" != "$CURRENT_PACKAGE_ROOT" ]] || fail
  current_parent_dir="$(realpath -e "$CURRENT_PACKAGE_ROOT/..")" || fail
  previous_parent_dir="$(realpath -e "$PACKAGE_ROOT/..")" || fail
  [[ "$previous_parent_dir" == "$current_parent_dir" ]] || fail
fi
[[ -d "$RUNTIME_ROOT/scripts" ]] || fail
EXPECTED_JAR="$PACKAGE_ROOT/extensions/remote-ops-guacamole.jar"
EXPECTED_SIDECAR="$PACKAGE_ROOT/extensions/remote-ops-guacamole.jar.sha256"
EXPECTED_MANIFEST="$PACKAGE_ROOT/MANIFEST-SHA256.txt"
ENV_FILE="$RUNTIME_ROOT/.env"

[[ -f "$ENV_FILE" && -r "$ENV_FILE" && -w "$ENV_FILE" ]] || fail
[[ -f "$EXPECTED_JAR" && -r "$EXPECTED_JAR" ]] || fail
[[ -f "$EXPECTED_SIDECAR" && -r "$EXPECTED_SIDECAR" ]] || fail
[[ -f "$EXPECTED_MANIFEST" && -r "$EXPECTED_MANIFEST" ]] || fail
jar_realpath="$(realpath -e "$EXPECTED_JAR")" || fail
[[ "$jar_realpath" == "$EXPECTED_JAR" ]] || fail
[[ "$(realpath -e "$EXPECTED_SIDECAR")" == "$EXPECTED_SIDECAR" ]] || fail
[[ "$(realpath -e "$EXPECTED_MANIFEST")" == "$EXPECTED_MANIFEST" ]] || fail

if [[ -n "$EXPECTED_SOURCE_COMMIT" ]]; then
  SOURCE_COMMIT_FILE="$PACKAGE_ROOT/SOURCE-COMMIT.txt"
  [[ -f "$SOURCE_COMMIT_FILE" && -r "$SOURCE_COMMIT_FILE" ]] || fail
  [[ "$(realpath -e "$SOURCE_COMMIT_FILE")" == "$SOURCE_COMMIT_FILE" ]] || fail
  source_commit="$(tr -d '[:space:]' < "$SOURCE_COMMIT_FILE")" || fail
  [[ "$source_commit" == "$EXPECTED_SOURCE_COMMIT" ]] || fail
fi

sidecar_sha="$(awk '
  NF {
    count++
    if (count != 1 || $2 != "remote-ops-guacamole.jar") exit 2
    print $1
  }
  END { if (count != 1) exit 2 }
' "$EXPECTED_SIDECAR")" || fail
manifest_sha="$(awk '
  $2 == "extensions/remote-ops-guacamole.jar" {
    count++
    print $1
  }
  END { if (count != 1) exit 2 }
' "$EXPECTED_MANIFEST")" || fail
actual_sha="$(sha256sum "$EXPECTED_JAR" | awk '{print $1}')" || fail
[[ "$sidecar_sha" =~ ^[0-9a-fA-F]{64}$ ]] || fail
[[ "$manifest_sha" =~ ^[0-9a-fA-F]{64}$ ]] || fail
[[ "${actual_sha,,}" == "${sidecar_sha,,}" ]] || fail
[[ "${actual_sha,,}" == "${manifest_sha,,}" ]] || fail

if [[ -n "$EXPECTED_SOURCE_COMMIT" ]]; then
  source_sha="$(sha256sum "$PACKAGE_ROOT/SOURCE-COMMIT.txt" | awk '{print $1}')" || fail
  manifest_source_sha="$(awk '
    $2 == "SOURCE-COMMIT.txt" {
      count++
      print $1
    }
    END { if (count != 1) exit 2 }
  ' "$EXPECTED_MANIFEST")" || fail
  sidecar_file_sha="$(sha256sum "$EXPECTED_SIDECAR" | awk '{print $1}')" || fail
  manifest_sidecar_sha="$(awk '
    $2 == "extensions/remote-ops-guacamole.jar.sha256" {
      count++
      print $1
    }
    END { if (count != 1) exit 2 }
  ' "$EXPECTED_MANIFEST")" || fail
  [[ "$source_sha" == "$manifest_source_sha" ]] || fail
  [[ "$sidecar_file_sha" == "$manifest_sidecar_sha" ]] || fail
fi

tmp_env="$(mktemp "$ENV_FILE.bind.XXXXXX")" || fail
cleanup() { rm -f -- "$tmp_env"; }
trap cleanup EXIT
env_mode="$(stat -c '%a' "$ENV_FILE")" || fail
awk -v replacement="$jar_realpath" '
  BEGIN { found = 0 }
  $0 ~ /^[[:space:]]*GUACAMOLE_EXTENSION_JAR_HOST_PATH=/ {
    print "GUACAMOLE_EXTENSION_JAR_HOST_PATH=" replacement
    found = 1
    next
  }
  { print }
  END {
    if (!found) print "GUACAMOLE_EXTENSION_JAR_HOST_PATH=" replacement
  }
' "$ENV_FILE" > "$tmp_env" || fail
chmod "$env_mode" "$tmp_env" || fail
mv -f -- "$tmp_env" "$ENV_FILE" || fail
trap - EXIT

echo "RESULT: PASS"
echo "ACTION: bind-extension-jar"
