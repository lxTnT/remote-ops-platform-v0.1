#!/usr/bin/env bash
set -euo pipefail

# Validate that the runtime extension belongs to this unpacked delivery
# directory. This script intentionally emits no path, environment content or
# secret; callers provide the fixed failure context.
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PACKAGE_ROOT="$(realpath -e "$ROOT_DIR/../..")"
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
  ' "$ROOT_DIR/.env"
}

resolve_path() {
  local value="$1"
  if [[ "$value" = /* ]]; then
    printf '%s' "$value"
  else
    printf '%s/%s' "$ROOT_DIR" "$value"
  fi
}

[[ -r "$ROOT_DIR/.env" ]] || fail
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
