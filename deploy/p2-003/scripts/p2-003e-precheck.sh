#!/usr/bin/env bash
# Read-only P2-003E company acceptance precheck.
# It deliberately never writes hospital master data, remote environments,
# workspace instances, leases, Guacamole catalog entries, or MySQL records.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

failures=0
fail() { printf 'CHECK: %s=FAIL\n' "$1"; failures=$((failures + 1)); }
pass() { printf 'CHECK: %s=PASS\n' "$1"; }

env_value() {
  local file="$1" key="$2"
  awk -F= -v target="$key" '
    $0 !~ /^[[:space:]]*#/ && $1 == target {
      sub(/^[^=]*=/, "")
      print
      exit
    }
  ' "$file"
}

require_value() {
  local key="$1" value
  value="$(env_value "$FIXTURE_FILE" "$key")"
  if [[ -z "$value" ]]; then
    fail "$key"
    return 1
  fi
  printf '%s' "$value"
}

safe_uuid() { [[ "$1" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]]; }
safe_identifier() { [[ "$1" =~ ^[A-Za-z0-9._:-]{1,255}$ ]]; }
safe_integer() { [[ "$1" =~ ^[0-9]+$ ]]; }

[[ -f "$ROOT_DIR/.env" ]] || { echo 'RESULT: FAIL'; echo 'REASON: .env is missing'; exit 1; }
fixture_path="$(env_value "$ROOT_DIR/.env" P2_003E_FIXTURE_FILE)"
[[ -n "$fixture_path" ]] || { echo 'RESULT: FAIL'; echo 'REASON: P2_003E_FIXTURE_FILE is not configured'; exit 1; }
if [[ "$fixture_path" != /* ]]; then fixture_path="$ROOT_DIR/${fixture_path#./}"; fi
FIXTURE_FILE="$fixture_path"
[[ -f "$FIXTURE_FILE" ]] || { echo 'RESULT: FAIL'; echo 'REASON: P2-003E fixture file is missing'; exit 1; }

fixture_mode="$(stat -c '%a' "$FIXTURE_FILE")"
case "$fixture_mode" in
  400|440|600|640) pass 'FIXTURE_FILE_MODE' ;;
  *) fail 'FIXTURE_FILE_MODE' ;;
esac

compose_project="$(env_value "$ROOT_DIR/.env" COMPOSE_PROJECT_NAME)"
compose_project="${compose_project:-remote-ops-p2-003}"
COMPOSE=(docker compose --project-name "$compose_project" --project-directory "$ROOT_DIR" --env-file "$ROOT_DIR/.env" -f "$ROOT_DIR/docker-compose.yml")

hospital_id="$(require_value P2_003E_TEST_HOSPITAL_ID || true)"
environment_id="$(require_value P2_003E_TEST_REMOTE_ENVIRONMENT_ID || true)"
instance_id="$(require_value P2_003E_TEST_WORKSPACE_INSTANCE_ID || true)"
proxmox_node="$(require_value P2_003E_TEST_PROXMOX_NODE || true)"
proxmox_vm_id="$(require_value P2_003E_TEST_PROXMOX_VM_ID || true)"
guacamole_connection_id="$(require_value P2_003E_TEST_GUACAMOLE_CONNECTION_ID || true)"
operator_username="$(require_value P2_003E_OPERATOR_USERNAME || true)"

for pair in \
  "P2_003E_TEST_HOSPITAL_ID:$hospital_id" \
  "P2_003E_TEST_REMOTE_ENVIRONMENT_ID:$environment_id" \
  "P2_003E_TEST_WORKSPACE_INSTANCE_ID:$instance_id"; do
  key="${pair%%:*}"; value="${pair#*:}"
  safe_uuid "$value" || fail "$key"
done
safe_identifier "$proxmox_node" || fail 'P2_003E_TEST_PROXMOX_NODE'
safe_integer "$proxmox_vm_id" || fail 'P2_003E_TEST_PROXMOX_VM_ID'
safe_identifier "$guacamole_connection_id" || fail 'P2_003E_TEST_GUACAMOLE_CONNECTION_ID'
safe_identifier "$operator_username" || fail 'P2_003E_OPERATOR_USERNAME'

catalog_path="$(env_value "$ROOT_DIR/.env" GUACAMOLE_CONNECTION_CATALOG_HOST_PATH)"
if [[ -z "$catalog_path" || ! -r "$catalog_path" ]]; then
  fail 'FIXTURE_CATALOG'
else
  # A valid entry has an exact opaque connection ID, protocol, and at least
  # one nonempty parameter. Nothing from the catalog is printed.
  if awk -F= -v id="$guacamole_connection_id" '
      $1 == "connection." id ".protocol" && $2 != "" { protocol=1 }
      index($1, "connection." id ".parameter.") == 1 && $2 != "" { parameter=1 }
      END { exit !(protocol && parameter) }
    ' "$catalog_path"; then
    pass 'FIXTURE_CATALOG'
  else
    fail 'FIXTURE_CATALOG'
  fi
fi

if "${COMPOSE[@]}" ps --status running --services | grep -qx 'app-mysql'; then
  pass 'APP_MYSQL_RUNNING'
else
  fail 'APP_MYSQL_RUNNING'
fi

if "${COMPOSE[@]}" exec -T api sh -ec '
  test -s /run/secrets/proxmox_api_token &&
  test -r /run/secrets/proxmox_ca_bundle.crt &&
  test -n "${APP_PROXMOX_API_BASE_URL:-}"
' >/dev/null 2>&1; then
  pass 'PROXMOX_RUNTIME_INPUTS'
else
  fail 'PROXMOX_RUNTIME_INPUTS'
fi

db_name="$(env_value "$ROOT_DIR/.env" APP_MYSQL_DATABASE)"
[[ -n "$db_name" ]] || { echo 'RESULT: FAIL'; echo 'REASON: APP_MYSQL_DATABASE is missing'; exit 1; }
snapshot_max_age="$(env_value "$ROOT_DIR/.env" APP_PROXMOX_SNAPSHOT_MAX_AGE_SECONDS)"
snapshot_max_age="${snapshot_max_age:-900}"
safe_integer "$snapshot_max_age" || { echo 'RESULT: FAIL'; echo 'REASON: APP_PROXMOX_SNAPSHOT_MAX_AGE_SECONDS is invalid'; exit 1; }

mysql_scalar() {
  local sql="$1"
  "${COMPOSE[@]}" exec -T app-mysql sh -ec '
    exec mysql -N -B -uroot -p"$(cat /run/secrets/app_db_root_password)" "$2" -e "$1"
  ' sh "$sql" "$db_name" 2>/dev/null | tr -d '[:space:]'
}
assert_db() {
  local check="$1" sql="$2" value
  if value="$(mysql_scalar "$sql")" && [[ "$value" == '1' ]]; then
    pass "$check"
  else
    fail "$check"
  fi
}

if (( failures == 0 )); then
  assert_db 'FIXTURE_HOSPITAL_SYNCED' "SELECT EXISTS(SELECT 1 FROM hospitals WHERE id=UUID_TO_BIN('$hospital_id') AND enabled=1 AND feishu_record_id IS NOT NULL);"
  assert_db 'FIXTURE_ENVIRONMENT_ENABLED' "SELECT EXISTS(SELECT 1 FROM remote_environments WHERE id=UUID_TO_BIN('$environment_id') AND hospital_id=UUID_TO_BIN('$hospital_id') AND status='ENABLED' AND workspace_policy='DEDICATED' AND workspace_pool_id IS NULL);"
  assert_db 'FIXTURE_INSTANCE_READY' "SELECT EXISTS(SELECT 1 FROM workspace_instances WHERE id=UUID_TO_BIN('$instance_id') AND dedicated_environment_id=UUID_TO_BIN('$environment_id') AND status='AVAILABLE' AND proxmox_node='$proxmox_node' AND proxmox_vm_id=$proxmox_vm_id AND vm_ip IS NOT NULL AND vm_ip<>'' AND guacamole_connection_id='$guacamole_connection_id');"
  assert_db 'FIXTURE_OPERATOR_READY' "SELECT EXISTS(SELECT 1 FROM users u JOIN local_credentials c ON c.user_id=u.id WHERE c.username='$operator_username' AND u.status='ACTIVE' AND u.role='OPERATOR' AND c.password_must_change=0 AND (c.locked_until IS NULL OR c.locked_until<=UTC_TIMESTAMP(6)));"
  snapshot_age="$(mysql_scalar "SELECT COALESCE(TIMESTAMPDIFF(SECOND, proxmox_last_synced_at, UTC_TIMESTAMP(6)), -1) FROM workspace_instances WHERE id=UUID_TO_BIN('$instance_id');" || true)"
  if safe_integer "$snapshot_age" && (( snapshot_age <= snapshot_max_age )) && (( snapshot_age >= 0 )) && [[ "$(mysql_scalar "SELECT EXISTS(SELECT 1 FROM workspace_instances WHERE id=UUID_TO_BIN('$instance_id') AND proxmox_status='RUNNING' AND proxmox_last_synced_at IS NOT NULL AND (proxmox_last_error_at IS NULL OR proxmox_last_error_at<=proxmox_last_synced_at));")" == '1' ]]; then
    pass 'PROXMOX_SAFE_RUNNING_SNAPSHOT'
    printf 'SNAPSHOT_AGE_SECONDS=%s\n' "$snapshot_age"
  else
    fail 'PROXMOX_SAFE_RUNNING_SNAPSHOT'
  fi
else
  echo 'CHECK: DATABASE_FIXTURE_ASSERTIONS=SKIPPED'
fi

if (( failures > 0 )); then
  echo 'RESULT: FAIL'
  echo 'REASON: P2-003E controlled fixture is not ready'
  exit 1
fi
echo 'RESULT: PASS'
echo 'ACTION: p2-003e-precheck'
