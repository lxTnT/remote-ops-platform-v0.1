#!/usr/bin/env bash
set -euo pipefail

# Bind the extension from this package only. The command is idempotent and
# rewrites exactly one non-secret .env key; it never prints .env or any path
# outside the current package.
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

fail() {
  echo "RESULT: FAIL"
  echo "REASON: current package extension JAR binding failed"
  exit 1
}

[[ "$#" -le 1 ]] || fail
CURRENT_PACKAGE_ROOT="$(realpath -e "$ROOT_DIR/../..")" || fail
if [[ "$#" -eq 1 ]]; then
  PACKAGE_ROOT="$(realpath -e "$1")" || fail
else
  PACKAGE_ROOT="$CURRENT_PACKAGE_ROOT"
fi
[[ -d "$PACKAGE_ROOT/deploy/p2-003" ]] || fail
EXPECTED_JAR="$PACKAGE_ROOT/extensions/remote-ops-guacamole.jar"
EXPECTED_SIDECAR="$PACKAGE_ROOT/extensions/remote-ops-guacamole.jar.sha256"
EXPECTED_MANIFEST="$PACKAGE_ROOT/MANIFEST-SHA256.txt"
ENV_FILE="$PACKAGE_ROOT/deploy/p2-003/.env"

[[ -f "$ENV_FILE" && -r "$ENV_FILE" && -w "$ENV_FILE" ]] || fail
[[ -f "$EXPECTED_JAR" && -r "$EXPECTED_JAR" ]] || fail
[[ -f "$EXPECTED_SIDECAR" && -r "$EXPECTED_SIDECAR" ]] || fail
[[ -f "$EXPECTED_MANIFEST" && -r "$EXPECTED_MANIFEST" ]] || fail
jar_realpath="$(realpath -e "$EXPECTED_JAR")" || fail
[[ "$jar_realpath" == "$EXPECTED_JAR" ]] || fail
[[ "$(realpath -e "$EXPECTED_SIDECAR")" == "$EXPECTED_SIDECAR" ]] || fail
[[ "$(realpath -e "$EXPECTED_MANIFEST")" == "$EXPECTED_MANIFEST" ]] || fail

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

tmp_env="$(mktemp "$ROOT_DIR/.env.bind.XXXXXX")" || fail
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
