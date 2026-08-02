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
guacamole_id="$("${COMPOSE[@]}" ps -q guacamole)"

network_suffixes() {
  docker inspect -f '{{range $name, $value := .NetworkSettings.Networks}}{{printf "%s\n" $name}}{{end}}' "$1" \
    | sed -E 's/^[^_]+_//' | sort -u
}

assert_network_set() {
  local service="$1" id expected actual
  shift
  id="$("${COMPOSE[@]}" ps -q "$service")"
  [[ -n "$id" ]] || fail "service has no running container: $service"
  expected="$(printf '%s\n' "$@" | sort)"
  actual="$(network_suffixes "$id")"
  [[ "$actual" == "$expected" ]] || fail "$service network set mismatch (expected: $expected; actual: $actual)"
}

assert_network_set gateway gateway-db guac-extension-control remote-ops-control
assert_network_set guacamole guac-backend guac-extension-control operator-ingress
assert_network_set gateway-migrate gateway-db

extension_network="$(docker network ls --filter label=com.docker.compose.network=guac-extension-control --format '{{.Name}}' | head -n 1)"
[[ -n "$extension_network" ]] || fail "guac-extension-control network is missing"
extension_members="$(docker network inspect -f '{{range $id, $container := .Containers}}{{printf "%s\n" $id}}{{end}}' "$extension_network" | sort)"
expected_members="$(printf '%s\n' "$gateway_id" "$guacamole_id" | sort)"
[[ "$extension_members" == "$expected_members" ]] || fail "extension control network has unexpected members"

for service in app-mysql gateway-db guac-db guacd; do
  id="$("${COMPOSE[@]}" ps -q "$service")"
  published="$(docker inspect -f '{{json .NetworkSettings.Ports}}' "$id")"
  [[ "$published" == "{}" || "$published" == "null" ]] || fail "$service has published host ports"
done

echo "RESULT: PASS"
echo "ACTION: validate"
