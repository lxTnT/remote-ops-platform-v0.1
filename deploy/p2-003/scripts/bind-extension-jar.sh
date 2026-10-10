#!/usr/bin/env bash
set -euo pipefail

# Bind the extension from this package only. The command is idempotent and
# rewrites exactly one non-secret .env key; it never prints .env or any path
# outside the current package.
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAYOUT_HELPER="$ROOT_DIR/runtime-layout.py"
LEGACY_R2_SOURCE_COMMIT='1c7833258a9f8a0c96380de3b0ccf28e18a87c6e'

fail() {
  echo "RESULT: FAIL"
  echo "REASON: current package extension JAR binding failed"
  exit 1
}

layout_json="$(python3 "$LAYOUT_HELPER" --allow-legacy "$ROOT_DIR")" || fail
layout_value() {
  python3 - "$1" "$2" <<'PY'
import json
import sys
value = json.loads(sys.argv[2]).get(sys.argv[1])
if value is None:
    raise SystemExit(1)
print(value)
PY
}
CURRENT_PACKAGE_ROOT="$(layout_value root "$layout_json")" || fail
CURRENT_RUNTIME_ROOT="$(layout_value runtime_root "$layout_json")" || fail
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
  previous_layout_json="$(python3 "$LAYOUT_HELPER" --allow-legacy "$package_input")" || fail
  PACKAGE_ROOT="$(layout_value root "$previous_layout_json")" || fail
  RUNTIME_ROOT="$(layout_value runtime_root "$previous_layout_json")" || fail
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
