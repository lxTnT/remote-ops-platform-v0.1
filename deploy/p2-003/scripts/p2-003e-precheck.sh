#!/usr/bin/env bash
# P2-003E read-only readiness entrypoint.  Business checks live in the
# application CLI; this Shell wrapper only resolves the exact Compose project.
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
fixture_file="$(env_value P2_003E_FIXTURE_FILE)"
[[ -n "$fixture_file" ]] || fail 'P2_003E_FIXTURE_FILE is empty in .env'
[[ "$fixture_file" = /* ]] || fixture_file="$ROOT_DIR/${fixture_file#./}"
[[ -r "$fixture_file" ]] || fail 'P2-003E fixture file is missing or unreadable'

project_name="$(env_value COMPOSE_PROJECT_NAME)"
project_name="${project_name:-remote-ops-p2-003}"
COMPOSE=(docker compose --project-name "$project_name" --project-directory "$ROOT_DIR" --env-file "$ROOT_DIR/.env" -f "$ROOT_DIR/docker-compose.yml" --profile acceptance)
"${COMPOSE[@]}" config --quiet || fail 'Compose configuration is invalid'
bash "$ROOT_DIR/scripts/verify-guacamole-catalog-binding.sh"
"${COMPOSE[@]}" run --rm --no-deps p2-003e-readiness
