#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

fail() {
  echo 'RESULT: FAIL'
  echo "REASON_CODE: $1"
  exit 1
}

hash_value() {
  printf '%s' "$1" | sha256sum | awk '{print substr($1,1,16)}'
}

drive_path="${1:-}"
[[ "$drive_path" =~ ^/transfer/[A-Za-z0-9_-]{24,64}$ ]] || fail 'DRIVE_PATH_ARGUMENT_INVALID'
lease_id="${2:-}"
[[ "$lease_id" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]] || fail 'LEASE_ID_ARGUMENT_INVALID'
connection_generation="${3:-}"
[[ "$connection_generation" =~ ^[0-9a-f]{16}$ ]] || fail 'CONNECTION_GENERATION_ARGUMENT_INVALID'
lease_dir="${drive_path#/transfer/}"
[[ -f "$ROOT_DIR/.env" ]] || fail 'ENV_FILE_MISSING'
probe_script="$ROOT_DIR/scripts/fe012-16a-guacd-probe.sh"
[[ -f "$probe_script" ]] || fail 'GUACD_PROBE_SCRIPT_MISSING'

project_name="$(awk -F= '$0 !~ /^[[:space:]]*#/ && $1 == "COMPOSE_PROJECT_NAME" {sub(/^[^=]*=/, ""); print; exit}' "$ROOT_DIR/.env")"
project_name="${project_name:-remote-ops-p2-003}"
compose=(docker compose --project-name "$project_name" --project-directory "$ROOT_DIR" --env-file "$ROOT_DIR/.env" -f "$ROOT_DIR/docker-compose.yml")

guacd_id="$("${compose[@]}" ps -q guacd 2>/dev/null)"
[[ "$guacd_id" =~ ^[0-9a-f]{64}$ ]] || fail 'GUACD_CONTAINER_NOT_RUNNING'
configured_user="$(docker inspect --format '{{.Config.User}}' "$guacd_id" 2>/dev/null)"
[[ "$configured_user" == '1000:1000' ]] || fail 'GUACD_CONFIG_IDENTITY_MISMATCH'

mount_records="$(docker inspect --format '{{range .Mounts}}{{printf "%s|%s|%t|%s\n" .Destination .Type .RW .Source}}{{end}}' "$guacd_id" 2>/dev/null)"
[[ "$(printf '%s\n' "$mount_records" | sed '/^$/d' | wc -l)" -eq 1 ]] || fail 'GUACD_EXTRA_MOUNT_REJECTED'
mount_record="$(printf '%s\n' "$mount_records" | sed '/^$/d')"
[[ "$mount_record" == /transfer\|volume\|true\|* ]] || fail 'TRANSFER_MOUNT_CONTRACT_MISMATCH'
mount_source="${mount_record#/transfer|volume|true|}"
[[ -n "$mount_source" ]] || fail 'TRANSFER_MOUNT_SOURCE_MISSING'

runtime_identity="$(docker exec "$guacd_id" sh -ec 'printf "%s:%s" "$(id -u)" "$(id -g)"' 2>/dev/null)"
[[ "$runtime_identity" == '1000:1000' ]] || fail 'GUACD_RUNTIME_IDENTITY_MISMATCH'

probe_output="$(docker exec -i "$guacd_id" sh -s -- "$lease_dir" /transfer < "$probe_script" 2>/dev/null)" || {
  reason="$(printf '%s\n' "$probe_output" | awk -F= '$1 == "PROBE_REASON" {print $2; exit}')"
  fail "${reason:-TRANSFER_RUNTIME_PROBE_FAILED}"
}

lease_stat="$(printf '%s\n' "$probe_output" | awk -F= '$1 == "LEASE_STAT" {print $2; exit}')"
download_stat="$(printf '%s\n' "$probe_output" | awk -F= '$1 == "DOWNLOAD_STAT" {print $2; exit}')"
[[ "$lease_stat" =~ ^[0-9]+:[0-9]+:[0-7]{3,4}$ ]] || fail 'LEASE_STAT_INVALID'
[[ "$download_stat" =~ ^[0-9]+:[0-9]+:[0-7]{3,4}$ ]] || fail 'DOWNLOAD_STAT_INVALID'
[[ "$lease_stat" == '0:1000:770' ]] || fail 'LEASE_NUMERIC_PERMISSION_MISMATCH'
[[ "$download_stat" == '0:1000:770' ]] || fail 'DOWNLOAD_NUMERIC_PERMISSION_MISMATCH'

echo 'RESULT: PASS'
echo 'CHECK: FE012_16A_TRANSFER_BOUNDARY'
echo "LEASE_ID_DIGEST: $(hash_value "value:${lease_id,,}")"
echo "CONNECTION_GENERATION: $connection_generation"
echo "DIRECTORY_DIGEST: $(hash_value "$lease_dir")"
echo "DRIVE_PATH_DIGEST: $(hash_value "$drive_path")"
echo "GUACD_CONTAINER_DIGEST: $(hash_value "$guacd_id")"
echo 'GUACD_IDENTITY: 1000:1000'
echo "TRANSFER_MOUNT_SOURCE_DIGEST: $(hash_value "$mount_source")"
echo 'TRANSFER_MOUNT: volume:rw:/transfer'
echo "LEASE_NUMERIC_STAT: $lease_stat"
echo "DOWNLOAD_NUMERIC_STAT: $download_stat"
echo 'RUNTIME_PROBE: create/open/write/close/delete=PASS'
