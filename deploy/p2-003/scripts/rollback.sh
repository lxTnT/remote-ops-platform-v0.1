#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAYOUT_HELPER="$SCRIPT_DIR/runtime-layout.py"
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
current_layout_json="$(python3 "$LAYOUT_HELPER" --allow-legacy "$SCRIPT_DIR")" || exit 1
CURRENT_PACKAGE_ROOT="$(layout_value root "$current_layout_json")" || exit 1
ROOT_DIR="$(layout_value runtime_root "$current_layout_json")" || exit 1
cd "$ROOT_DIR"
LEGACY_R2_SOURCE_COMMIT='1c7833258a9f8a0c96380de3b0ccf28e18a87c6e'

fail() {
  echo "RESULT: FAIL"
  if [[ "$#" -gt 0 ]]; then
    echo "REASON: $*"
  else
    echo "REASON: explicit approved previous package with complete JAR evidence is required"
  fi
  exit 1
}

[[ -f .env ]] || fail
[[ -f docker-compose.yml ]] || fail
command -v realpath >/dev/null 2>&1 || fail
command -v sha256sum >/dev/null 2>&1 || fail

env_value() {
  local key="$1" value
  value="$(awk -F= -v key="$key" '$1 == key {sub(/^[^=]*=/, ""); print; exit}' .env)"
  value="${value%$'\r'}"
  printf '%s' "$value"
}

# Rollback uses the same current-package host validator before it can stop or
# replace services.  It must prove both primary schemas and the package/image
# provenance; an old image cannot self-identify a new DB contract safely.
image_revision="$(env_value FE012_21_IMAGE_REVISION)"
provenance="$(env_value FE012_21_PACKAGE_PROVENANCE_FILE)"
capabilities="$(env_value FE012_21_EVENT_CAPABILITIES)"
capabilities="${capabilities:-v1,receipt,manual_hold}"
for role in backend gateway; do
  if [[ "$role" == backend ]]; then
    rollback_database_url="$(env_value FE012_21_HOST_BACKEND_DATABASE_URL)"
  else
    rollback_database_url="$(env_value FE012_21_HOST_GATEWAY_DATABASE_URL)"
  fi
  [[ -n "$rollback_database_url" ]] || fail "FE012_21_HOST_${role^^}_DATABASE_URL is missing"
  [[ -n "$image_revision" ]] || fail "FE012_21_IMAGE_REVISION is missing"
  [[ -r "$provenance" ]] || fail "FE012_21_PACKAGE_PROVENANCE_FILE is missing"
  EVENT_CONTRACT_VERSION=v1 \
    FE012_21_EVENT_CONTRACT_VERSION=v1 \
    FE012_21_EVENT_CAPABILITIES="$capabilities" \
    FE012_21_IMAGE_REVISION="$image_revision" \
    FE012_21_PACKAGE_PROVENANCE_FILE="$provenance" \
    FE012_21_HOST_ROLE="$role" \
    FE012_21_HOST_DATABASE_URL="$rollback_database_url" \
    bash "$ROOT_DIR/scripts/fe012-21-contract-preflight.sh" SERVICE --host-preflight >/dev/null \
    || fail "FE012-21 host schema preflight failed for $role"
done

previous_package_input="${1:-${PREVIOUS_PACKAGE_DIR:-}}"
[[ -n "$previous_package_input" ]] || fail
[[ "$#" -le 1 ]] || fail

previous_layout_json="$(python3 "$LAYOUT_HELPER" --allow-legacy "$previous_package_input")" || fail
previous_package_dir="$(layout_value root "$previous_layout_json")" || fail
previous_root="$(layout_value runtime_root "$previous_layout_json")" || fail
current_package_dir="$CURRENT_PACKAGE_ROOT"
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
  $2 == "scripts/bind-extension-jar.sh" || $2 == "deploy/p2-003/scripts/bind-extension-jar.sh" {
    count++
    print $1
  }
  END { if (count != 1) exit 2 }
' "$current_manifest")" || fail
[[ "$current_binder_sha" =~ ^[0-9a-fA-F]{64}$ ]] || fail
[[ "$current_binder_sha" == "$manifest_binder_sha" ]] || fail

rollback_mode='legacy-r2'
approved_source_commit="$LEGACY_R2_SOURCE_COMMIT"
approved_manifest_sha="${PREVIOUS_PACKAGE_MANIFEST_SHA256:-}"
approval_json="$current_package_dir/release/APPROVED-ROLLBACK.json"
if [[ -f "$approval_json" ]]; then
  rollback_mode='approved-fe012-r5'
  json_python="$(command -v python3 || command -v python || true)"
  [[ -n "$json_python" ]] || fail
  [[ -r "$approval_json" ]] || fail
  [[ "$(realpath -e "$approval_json")" == "$approval_json" ]] || fail
  approval_sha="$(sha256sum "$approval_json" | awk '{print $1}')" || fail
  manifest_approval_sha="$(awk '
    $2 == "release/APPROVED-ROLLBACK.json" {
      count++
      print $1
    }
    END { if (count != 1) exit 2 }
  ' "$current_manifest")" || fail
  [[ "$approval_sha" == "$manifest_approval_sha" ]] || fail
  mapfile -t approval_fields < <("$json_python" - "$approval_json" <<'PY'
import datetime
import json
import re
import sys

path = sys.argv[1]
with open(path, "r", encoding="utf-8") as stream:
    document = json.load(stream)
required = {
    "schema", "result", "approved_by", "approved_at_utc", "file_name",
    "source_commit", "package_sha256", "manifest_sha256",
}
if not isinstance(document, dict) or set(document) != required:
    raise SystemExit(2)
if document["schema"] != "fe012-approved-rollback-v1":
    raise SystemExit(2)
if document["result"] != "PASS" or document["approved_by"] != "PROJECT_MANAGER":
    raise SystemExit(2)
if document["file_name"] != "FE-012-remote-ops-v0.9.0-r5.zip":
    raise SystemExit(2)
if not re.fullmatch(r"[0-9a-f]{40}", document["source_commit"]):
    raise SystemExit(2)
if not re.fullmatch(r"[0-9a-f]{64}", document["package_sha256"]):
    raise SystemExit(2)
if not re.fullmatch(r"[0-9a-f]{64}", document["manifest_sha256"]):
    raise SystemExit(2)
if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z", document["approved_at_utc"]):
    raise SystemExit(2)
datetime.datetime.fromisoformat(document["approved_at_utc"].replace("Z", "+00:00"))
print(document["file_name"])
print(document["source_commit"])
print(document["package_sha256"])
print(document["manifest_sha256"])
PY
  )
  [[ "${#approval_fields[@]}" -eq 4 ]] || fail
  approved_file_name="${approval_fields[0]%$'\r'}"
  approved_source_commit="${approval_fields[1]%$'\r'}"
  approved_package_sha="${approval_fields[2]%$'\r'}"
  approved_manifest_sha="${approval_fields[3]%$'\r'}"
  previous_package_zip_input="${PREVIOUS_PACKAGE_ZIP:-}"
  [[ -n "$previous_package_zip_input" && -f "$previous_package_zip_input" ]] || fail
  previous_package_zip="$(realpath -e "$previous_package_zip_input")" || fail
  [[ "$(basename "$previous_package_zip")" == "$approved_file_name" ]] || fail
  actual_package_sha="$(sha256sum "$previous_package_zip" | awk '{print $1}')" || fail
  [[ "$actual_package_sha" == "$approved_package_sha" ]] || fail
else
  [[ "${PREVIOUS_PACKAGE_APPROVED:-}" == "YES" ]] || fail
  [[ "$approved_manifest_sha" =~ ^[0-9a-fA-F]{64}$ ]] || fail
fi

[[ -f "$previous_root/scripts/ubuntu-deploy.sh" ]] || fail
previous_env="$previous_root/.env"
previous_source="$previous_package_dir/SOURCE-COMMIT.txt"
[[ -f "$previous_env" && -r "$previous_env" && -w "$previous_env" ]] || fail
[[ "$(realpath -e "$previous_env")" == "$previous_env" ]] || fail
[[ -f "$previous_source" && -r "$previous_source" ]] || fail
[[ "$(realpath -e "$previous_source")" == "$previous_source" ]] || fail
previous_source_commit="$(tr -d '[:space:]' < "$previous_source")" || fail
[[ "$previous_source_commit" == "$approved_source_commit" ]] || fail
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
if [[ "$rollback_mode" == 'approved-fe012-r5' ]]; then
  (cd "$previous_package_dir" && sha256sum --strict --quiet -c MANIFEST-SHA256.txt) || fail
fi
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
  if [[ "$rollback_mode" == 'approved-fe012-r5' ]]; then
    bash "$current_binder" --approved-fe012-r5 "$previous_package_dir" "$approved_source_commit"
  else
    bash "$current_binder" --legacy-r2 "$previous_package_dir"
  fi
  bash ./scripts/ubuntu-deploy.sh deploy
  bash ./scripts/ubuntu-deploy.sh status
  bash ./scripts/ubuntu-deploy.sh validate
)

echo "RESULT: PASS"
echo "ACTION: rollback"
echo "NOTE: named volumes were retained; previous approved package was selected explicitly"
