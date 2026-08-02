#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"
COMPOSE=(docker compose --project-directory "$ROOT_DIR" --env-file "$ROOT_DIR/.env" -f "$ROOT_DIR/docker-compose.yml")

[[ -f .env ]] || { echo "RESULT: FAIL"; echo "REASON: .env is missing"; exit 1; }

# Stop/remove containers and networks only. Named volumes are intentionally retained
# so a previous version can be restored without deleting business or audit data.
"${COMPOSE[@]}" down --remove-orphans
echo "RESULT: PASS"
echo "ACTION: rollback"
echo "NOTE: named volumes were retained; restore the previous approved package before restart"
