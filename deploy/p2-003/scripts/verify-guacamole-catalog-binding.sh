#!/usr/bin/env bash
# Verify that the catalog currently loaded by the running Guacamole container
# is byte-for-byte identical to the company-host catalog used by readiness.
# Digests and paths are deliberately never printed.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/layout_common.sh"
ROOT_DIR="$LAYOUT_RUNTIME_ROOT"
cd "$ROOT_DIR"

fail() { echo 'RESULT: FAIL'; echo "REASON: $*"; exit 1; }
env_value() {
  awk -F= -v target="$1" '$0 !~ /^[[:space:]]*#/ && $1 == target { sub(/^[^=]*=/, ""); print; exit }' "$ROOT_DIR/.env"
}

[[ -r "$ROOT_DIR/.env" ]] || fail '.env is missing or unreadable'
catalog_path="$(env_value GUACAMOLE_CONNECTION_CATALOG_HOST_PATH)"
[[ -n "$catalog_path" ]] || fail 'GUACAMOLE_CONNECTION_CATALOG_HOST_PATH is empty in .env'
[[ "$catalog_path" = /* ]] || catalog_path="$ROOT_DIR/${catalog_path#./}"
[[ -r "$catalog_path" ]] || fail 'Guacamole catalog is missing or unreadable'

project_name="$(env_value COMPOSE_PROJECT_NAME)"
project_name="${project_name:-remote-ops-p2-003}"
COMPOSE=(docker compose --project-name "$project_name" --project-directory "$ROOT_DIR" --env-file "$ROOT_DIR/.env" -f "$ROOT_DIR/docker-compose.yml")
"${COMPOSE[@]}" config --quiet >/dev/null || fail 'Compose configuration is invalid'
"${COMPOSE[@]}" ps --status running --services guacamole | grep -Fxq guacamole \
  || fail 'Guacamole must be running before readiness validation'

host_digest="$(sha256sum "$catalog_path" | awk '{print $1}')"
container_digest=''
if ! container_digest="$("${COMPOSE[@]}" exec -T guacamole sh -eu -c \
  'test -n "${REMOTE_OPS_CONNECTION_CATALOG_FILE:-}"; test -r "$REMOTE_OPS_CONNECTION_CATALOG_FILE"; sha256sum "$REMOTE_OPS_CONNECTION_CATALOG_FILE"' \
  2>/dev/null | awk 'NR == 1 { print $1 }')"; then
  fail 'running Guacamole catalog cannot be verified'
fi

[[ "$host_digest" =~ ^[0-9a-f]{64}$ ]] || fail 'host catalog digest cannot be calculated'
[[ "$container_digest" =~ ^[0-9a-f]{64}$ ]] || fail 'running Guacamole catalog digest is invalid'
[[ "$host_digest" == "$container_digest" ]] || \
  fail 'catalog changed after Guacamole start; run reload-guacamole-catalog, then create a fresh readiness gate and launch'

echo 'RESULT: PASS'
echo 'CHECK: guacamole-running-catalog-matches-host'
