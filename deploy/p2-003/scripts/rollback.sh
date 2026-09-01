#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"
LEGACY_R2_SOURCE_COMMIT='1c7833258a9f8a0c96380de3b0ccf28e18a87c6e'

fail() {
  echo "RESULT: FAIL"
  echo "REASON: explicit approved previous package with complete JAR evidence is required"
  exit 1
}

[[ -f .env ]] || fail
command -v realpath >/dev/null 2>&1 || fail
command -v sha256sum >/dev/null 2>&1 || fail

previous_package_input="${1:-${PREVIOUS_PACKAGE_DIR:-}}"
[[ -n "$previous_package_input" ]] || fail
[[ "${PREVIOUS_PACKAGE_APPROVED:-}" == "YES" ]] || fail
approved_manifest_sha="${PREVIOUS_PACKAGE_MANIFEST_SHA256:-}"
[[ "$approved_manifest_sha" =~ ^[0-9a-fA-F]{64}$ ]] || fail
[[ "$#" -le 1 ]] || fail

previous_package_dir="$(cd "$previous_package_input" 2>/dev/null && pwd -P)" || fail
current_package_dir="$(realpath -e "$ROOT_DIR/../..")" || fail
[[ "$previous_package_dir" != "$current_package_dir" ]] || fail
current_parent_dir="$(realpath -e "$current_package_dir/..")" || fail
previous_parent_dir="$(realpath -e "$previous_package_dir/..")" || fail
[[ "$previous_parent_dir" == "$current_parent_dir" ]] || fail

current_binder="$ROOT_DIR/scripts/bind-extension-jar.sh"
current_manifest="$current_package_dir/MANIFEST-SHA256.txt"
[[ -f "$current_binder" && -r "$current_binder" ]] || fail
[[ -f "$current_manifest" && -r "$current_manifest" ]] || fail
current_binder_sha="$(sha256sum "$current_binder" | awk '{print $1}')" || fail
manifest_binder_sha="$(awk '
  $2 == "deploy/p2-003/scripts/bind-extension-jar.sh" {
    count++
    print $1
  }
  END { if (count != 1) exit 2 }
' "$current_manifest")" || fail
[[ "$current_binder_sha" =~ ^[0-9a-fA-F]{64}$ ]] || fail
[[ "$current_binder_sha" == "$manifest_binder_sha" ]] || fail

previous_root="$previous_package_dir/deploy/p2-003"
[[ -d "$previous_root" ]] || fail
[[ -f "$previous_root/scripts/ubuntu-deploy.sh" ]] || fail
previous_env="$previous_root/.env"
previous_source="$previous_package_dir/SOURCE-COMMIT.txt"
[[ -f "$previous_env" && -r "$previous_env" && -w "$previous_env" ]] || fail
[[ "$(realpath -e "$previous_env")" == "$previous_env" ]] || fail
[[ -f "$previous_source" && -r "$previous_source" ]] || fail
[[ "$(realpath -e "$previous_source")" == "$previous_source" ]] || fail
previous_source_commit="$(tr -d '[:space:]' < "$previous_source")" || fail
[[ "$previous_source_commit" == "$LEGACY_R2_SOURCE_COMMIT" ]] || fail
previous_jar="$previous_package_dir/extensions/remote-ops-guacamole.jar"
previous_sidecar="$previous_package_dir/extensions/remote-ops-guacamole.jar.sha256"
previous_manifest="$previous_package_dir/MANIFEST-SHA256.txt"
[[ -f "$previous_jar" && -r "$previous_jar" ]] || fail
[[ -f "$previous_sidecar" && -r "$previous_sidecar" ]] || fail
[[ -f "$previous_manifest" && -r "$previous_manifest" ]] || fail
[[ "$(realpath -e "$previous_jar")" == "$previous_jar" ]] || fail
[[ "$(realpath -e "$previous_sidecar")" == "$previous_sidecar" ]] || fail
[[ "$(realpath -e "$previous_manifest")" == "$previous_manifest" ]] || fail
actual_manifest_sha="$(sha256sum "$previous_manifest" | awk '{print $1}')" || fail
[[ "$actual_manifest_sha" == "$approved_manifest_sha" ]] || fail
sidecar_sha="$(awk '
  NF {
    count++
    if (count != 1 || $2 != "remote-ops-guacamole.jar") exit 2
    print $1
  }
  END { if (count != 1) exit 2 }
' "$previous_sidecar")" || fail
manifest_jar_sha="$(awk '
  $2 == "extensions/remote-ops-guacamole.jar" {
    count++
    print $1
  }
  END { if (count != 1) exit 2 }
' "$previous_manifest")" || fail
actual_jar_sha="$(sha256sum "$previous_jar" | awk '{print $1}')" || fail
[[ "$sidecar_sha" =~ ^[0-9a-fA-F]{64}$ ]] || fail
[[ "$manifest_jar_sha" =~ ^[0-9a-fA-F]{64}$ ]] || fail
[[ "$actual_jar_sha" =~ ^[0-9a-fA-F]{64}$ ]] || fail
[[ "${actual_jar_sha,,}" == "${sidecar_sha,,}" ]] || fail
[[ "${actual_jar_sha,,}" == "${manifest_jar_sha,,}" ]] || fail
source_sha="$(sha256sum "$previous_source" | awk '{print $1}')" || fail
manifest_source_sha="$(awk '
  $2 == "SOURCE-COMMIT.txt" {
    count++
    print $1
  }
  END { if (count != 1) exit 2 }
' "$previous_manifest")" || fail
sidecar_file_sha="$(sha256sum "$previous_sidecar" | awk '{print $1}')" || fail
manifest_sidecar_sha="$(awk '
  $2 == "extensions/remote-ops-guacamole.jar.sha256" {
    count++
    print $1
  }
  END { if (count != 1) exit 2 }
' "$previous_manifest")" || fail
[[ "$source_sha" =~ ^[0-9a-fA-F]{64}$ ]] || fail
[[ "$manifest_source_sha" =~ ^[0-9a-fA-F]{64}$ ]] || fail
[[ "$sidecar_file_sha" =~ ^[0-9a-fA-F]{64}$ ]] || fail
[[ "$manifest_sidecar_sha" =~ ^[0-9a-fA-F]{64}$ ]] || fail
[[ "$source_sha" == "$manifest_source_sha" ]] || fail
[[ "$sidecar_file_sha" == "$manifest_sidecar_sha" ]] || fail

# Stop the current package before entering the explicitly selected approved
# package. Named volumes are intentionally retained for database, audit,
# outbox, release-fence and retry state.
COMPOSE=(docker compose --project-directory "$ROOT_DIR" --env-file "$ROOT_DIR/.env" -f "$ROOT_DIR/docker-compose.yml")

enable_file_transfer_kill_switch() {
  # Fence active protocol streams before containers are stopped. The command
  # emits only redacted RESULT/KILL_SWITCH_ENABLED/CANCELLED_COUNT fields;
  # unavailable state is a hard rollback failure rather than permission to
  # proceed.
  "${COMPOSE[@]}" --profile admin run --rm --no-deps --pull never -T admin-cli \
    python -m app.cli file-transfer-kill-switch --enabled || fail
}

enable_file_transfer_kill_switch
"${COMPOSE[@]}" down --remove-orphans

(
  cd "$previous_root"
  bash "$current_binder" --legacy-r2 "$previous_package_dir"
  bash ./scripts/ubuntu-deploy.sh deploy
  bash ./scripts/ubuntu-deploy.sh status
  bash ./scripts/ubuntu-deploy.sh validate
)

echo "RESULT: PASS"
echo "ACTION: rollback"
echo "NOTE: named volumes were retained; previous approved package was selected explicitly"
