#!/usr/bin/env bash
set -euo pipefail

# Validate that the runtime extension belongs to this unpacked delivery
# directory. This script intentionally emits no path, environment content or
# secret; callers provide the fixed failure context.
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAYOUT_HELPER="$ROOT_DIR/runtime-layout.py"
[[ -r "$LAYOUT_HELPER" ]] || exit 1
layout_json="$(python3 "$LAYOUT_HELPER" --allow-legacy "$ROOT_DIR")" || exit 1
layout_value() {
  python3 - "$layout_json" "$1" <<'PY'
import json
import sys
value = json.loads(sys.argv[1]).get(sys.argv[2])
if value is None:
    raise SystemExit(1)
print(value)
PY
}
PACKAGE_ROOT="$(layout_value root)" || exit 1
RUNTIME_ROOT="$(layout_value runtime_root)" || exit 1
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
