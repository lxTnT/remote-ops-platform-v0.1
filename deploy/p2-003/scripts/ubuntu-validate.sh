#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"
COMPOSE=(docker compose --project-directory "$ROOT_DIR" --env-file "$ROOT_DIR/.env" -f "$ROOT_DIR/docker-compose.yml")
fail() { echo "RESULT: FAIL"; echo "REASON: $*"; exit 1; }

"${COMPOSE[@]}" config --quiet || fail "Compose configuration is invalid"
"${COMPOSE[@]}" ps -a

for service in app-mysql app-migrate api sync-worker revoke-worker gateway-db gateway-migrate gateway gateway-worker guac-db guac-schema guac-db-init guacd guacamole; do
  id="$("${COMPOSE[@]}" ps -aq "$service")"
  [[ -n "$id" ]] || fail "service has no container: $service"
done

for service in app-mysql api gateway-db gateway guac-db guacd guacamole; do
  id="$("${COMPOSE[@]}" ps -q "$service")"
  [[ -n "$id" ]] || fail "service is not running: $service"
  running="$(docker inspect -f '{{.State.Running}}' "$id")"
  [[ "$running" == true ]] || fail "service is not running: $service"
done

for service in app-migrate gateway-migrate guac-schema guac-db-init; do
  id="$("${COMPOSE[@]}" ps -aq "$service")"
  code="$(docker inspect -f '{{.State.ExitCode}}' "$id")"
  [[ "$code" == 0 ]] || fail "one-shot service failed: $service (exit $code)"
done

# Network invariants are checked from Docker's actual container metadata.
gateway_id="$("${COMPOSE[@]}" ps -q gateway)"
gateway_networks="$(docker inspect -f '{{range $name, $value := .NetworkSettings.Networks}}{{$name}} {{end}}' "$gateway_id")"
echo "$gateway_networks" | grep -q 'remote-ops-control' || fail "Gateway is not on remote-ops-control"
if echo "$gateway_networks" | grep -q 'guac-backend'; then fail "Gateway is on guac-backend"; fi

for service in app-mysql gateway-db guac-db guacd; do
  id="$("${COMPOSE[@]}" ps -q "$service")"
  published="$(docker inspect -f '{{json .NetworkSettings.Ports}}' "$id")"
  [[ "$published" == "{}" || "$published" == "null" ]] || fail "$service has published host ports"
done

echo "RESULT: PASS"
echo "ACTION: validate"
