#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"
COMPOSE=(docker compose --project-directory "$ROOT_DIR" --env-file "$ROOT_DIR/.env" -f "$ROOT_DIR/docker-compose.yml")
fail() { echo "RESULT: FAIL"; echo "REASON: $*"; exit 1; }

env_value() {
  local key="$1" value
  value="$(awk -F= -v key="$key" '$1 == key {sub(/^[^=]*=/, ""); print; exit}' .env)"
  value="${value%$'\r'}"
  printf '%s' "$value"
}

resolve_path() {
  local value="$1"
  if [[ "$value" = /* ]]; then printf '%s' "$value"; else printf '%s/%s' "$ROOT_DIR" "$value"; fi
}

project_name="$(env_value COMPOSE_PROJECT_NAME)"
project_name="${project_name:-$(basename "$ROOT_DIR")}"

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

schema_id="$("${COMPOSE[@]}" ps -aq guac-schema)"
schema_network_mode="$(docker inspect -f '{{.HostConfig.NetworkMode}}' "$schema_id" | tr -d '\r')"
[[ "$schema_network_mode" == "none" ]] || fail "guac-schema must run with network_mode=none, got $schema_network_mode"
schema_networks="$(docker inspect -f '{{range $name, $value := .NetworkSettings.Networks}}{{printf "%s\n" $name}}{{end}}' "$schema_id" | sed 's/\r$//' | sed '/^[[:space:]]*$/d')"
# Docker records the implicit built-in `none` network in NetworkSettings even
# when network_mode=none is correctly applied.  Accept an empty value or that
# one implicit key, but reject every project bridge/custom network.
case "$schema_networks" in
  ""|none) ;;
  *) fail "guac-schema unexpectedly has Docker networks: $schema_networks" ;;
esac
schema_volume="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/schema"}}{{.Name}}{{end}}{{end}}' "$schema_id" | tr -d '\r')"
[[ -n "$schema_volume" ]] || fail "guac-schema schema volume is missing"
docker run --rm --network none -v "${schema_volume}:/schema:ro" --entrypoint sh guacamole/guacamole:1.6.0 \
  -ec 'test -s /schema/initdb.sql' \
  || fail "guac-schema initdb.sql is missing or empty"
# Restart the completed one-shot container to prove the existing valid schema
# path is idempotent, rather than only proving an empty-volume initialization.
docker start -a "$schema_id" >/dev/null \
  || fail "guac-schema did not exit successfully on an existing schema volume"
schema_exit_code="$(docker inspect -f '{{.State.ExitCode}}' "$schema_id")"
[[ "$schema_exit_code" == 0 ]] || fail "guac-schema rerun failed (exit $schema_exit_code)"
docker run --rm --network none -v "${schema_volume}:/schema:ro" --entrypoint sh guacamole/guacamole:1.6.0 \
  -ec 'test -s /schema/initdb.sql' \
  || fail "guac-schema initdb.sql became empty after idempotent rerun"

# Network invariants are checked from Docker's actual container metadata.
api_id="$("${COMPOSE[@]}" ps -q api)"
gateway_id="$("${COMPOSE[@]}" ps -q gateway)"
guacamole_id="$("${COMPOSE[@]}" ps -q guacamole)"

network_suffixes() {
  local network
  while IFS= read -r network; do
    network="${network%$'\r'}"
    [[ -n "$network" ]] || continue
    if [[ "$network" == "${project_name}_"* ]]; then
      printf '%s\n' "${network#${project_name}_}"
    else
      printf '%s\n' "$network"
    fi
  done < <(docker inspect -f '{{range $name, $value := .NetworkSettings.Networks}}{{printf "%s\n" $name}}{{end}}' "$1") | sort -u
}

assert_network_set() {
  local service="$1" id expected actual
  shift
  id="$("${COMPOSE[@]}" ps -aq "$service" | head -n 1)"
  [[ -n "$id" ]] || fail "service has no container: $service"
  expected="$(printf '%s\n' "$@" | sed 's/\r$//' | sed '/^[[:space:]]*$/d' | sort -u)"
  actual="$(network_suffixes "$id")"
  [[ "$actual" == "$expected" ]] || fail "$service network set mismatch (expected: $expected; actual: $actual)"
}

assert_network_set api app-db api-ingress remote-ops-control
assert_network_set gateway gateway-db gateway-ingress guac-extension-control remote-ops-control
assert_network_set guacamole guac-backend guac-extension-control operator-ingress
assert_network_set gateway-migrate gateway-db

# Scope network discovery to this Compose project.  P0 and P2-003 intentionally
# use the same logical network labels, so a global label lookup can select the
# wrong project's network and report a false validation failure.
extension_network="$(docker network ls \
  --filter "label=com.docker.compose.project=${project_name}" \
  --filter "label=com.docker.compose.network=guac-extension-control" \
  --format '{{.Name}}' | head -n 1)"
[[ -n "$extension_network" ]] || fail "guac-extension-control network is missing"
extension_members="$(docker network inspect -f '{{range $id, $container := .Containers}}{{printf "%s\n" $id}}{{end}}' "$extension_network" | sed 's/\r$//' | sed '/^[[:space:]]*$/d' | sort -u)"
expected_members="$(printf '%s\n' "$gateway_id" "$guacamole_id" | sed 's/\r$//' | sed '/^[[:space:]]*$/d' | sort -u)"
[[ "$extension_members" == "$expected_members" ]] || fail "extension control network has unexpected members"

assert_ingress_network() {
  local network_key="$1" service="$2" expected_id="$3" network_name option_value members
  network_name="$(docker network ls \
    --filter "label=com.docker.compose.project=${project_name}" \
    --filter "label=com.docker.compose.network=${network_key}" \
    --format '{{.Name}}' | head -n 1)"
  [[ -n "$network_name" ]] || fail "${network_key} network is missing"
  for option in com.docker.network.bridge.enable_ip_masquerade com.docker.network.bridge.enable_icc; do
    option_value="$(docker network inspect -f "{{index .Options \"${option}\"}}" "$network_name" | tr -d '\r')"
    [[ "$option_value" == false ]] || fail "${network_key} ${option} must be false, got ${option_value:-unset}"
  done
  members="$(docker network inspect -f '{{range $id, $container := .Containers}}{{printf "%s\n" $id}}{{end}}' "$network_name" | sed 's/\r$//' | sed '/^[[:space:]]*$/d' | sort)"
  [[ "$members" == "$expected_id" ]] || fail "${network_key} must contain only ${service}; actual members: ${members:-none}"
}

assert_ingress_network api-ingress api "$api_id"
assert_ingress_network gateway-ingress gateway "$gateway_id"
assert_ingress_network operator-ingress guacamole "$guacamole_id"

for service in app-mysql gateway-db guac-db guacd; do
  id="$("${COMPOSE[@]}" ps -q "$service")"
  published="$(docker inspect -f '{{json .NetworkSettings.Ports}}' "$id")"
  [[ "$published" == "{}" || "$published" == "null" ]] || fail "$service has published host ports"
done

assert_loopback_port() {
  local service="$1" container_port="$2" host_port="$3" id binding host_binding published
  id="$("${COMPOSE[@]}" ps -q "$service")"
  [[ -n "$id" ]] || fail "service has no running container: $service"
  binding="$(docker inspect -f "{{range \$p, \$bindings := .NetworkSettings.Ports}}{{if eq \$p \"${container_port}/tcp\"}}{{range \$bindings}}{{printf \"%s:%s\\n\" .HostIp .HostPort}}{{end}}{{end}}{{end}}" "$id" | sed 's/\r$//' | sed '/^[[:space:]]*$/d')"
  [[ "$binding" == "127.0.0.1:${host_port}" ]] || fail "$service must publish 127.0.0.1:${host_port}, got ${binding:-none}"
  host_binding="$(docker inspect -f "{{range \$p, \$bindings := .HostConfig.PortBindings}}{{if eq \$p \"${container_port}/tcp\"}}{{range \$bindings}}{{printf \"%s:%s\\n\" .HostIp .HostPort}}{{end}}{{end}}{{end}}" "$id" | sed 's/\r$//' | sed '/^[[:space:]]*$/d')"
  [[ "$host_binding" == "127.0.0.1:${host_port}" ]] || fail "$service HostConfig.PortBindings is not loopback ${host_port}, got ${host_binding:-none}"
  published="$("${COMPOSE[@]}" port "$service" "$container_port" 2>/dev/null | tr -d '\r' | sed '/^[[:space:]]*$/d' | tail -n 1)"
  [[ "$published" == "127.0.0.1:${host_port}" ]] || fail "$service compose port is not loopback ${host_port}: ${published:-none}"
  ss -lntH | awk -v expected="127.0.0.1:${host_port}" '$4 == expected {found=1} END {exit(found ? 0 : 1)}' \
    || fail "$service host listener 127.0.0.1:${host_port} is missing"
}

api_bind_port="$(env_value API_BIND_PORT)"; api_bind_port="${api_bind_port:-8010}"
gateway_bind_port="$(env_value GATEWAY_BIND_PORT)"; gateway_bind_port="${gateway_bind_port:-8090}"
guacamole_bind_port="$(env_value GUACAMOLE_BIND_PORT)"; guacamole_bind_port="${guacamole_bind_port:-8180}"
assert_loopback_port api 8443 "$api_bind_port"
assert_loopback_port gateway 8443 "$gateway_bind_port"
assert_loopback_port guacamole 8080 "$guacamole_bind_port"

curl_health() {
  local service="$1" host_port="$2" ca_file="$3"
  NO_PROXY="$service" no_proxy="$service" HTTPS_PROXY= HTTP_PROXY= ALL_PROXY= \
    curl --fail --silent --show-error --connect-timeout 5 --max-time 15 \
      --resolve "${service}:${host_port}:127.0.0.1" --cacert "$ca_file" \
      "https://${service}:${host_port}/health" >/dev/null \
    || fail "$service host HTTPS health check failed"
}

curl_health api "$api_bind_port" "$(resolve_path "$(env_value API_TLS_CA_FILE)")"
curl_health gateway "$gateway_bind_port" "$(resolve_path "$(env_value GATEWAY_TLS_CA_FILE)")"

egress_evidence_path="$(resolve_path "$(env_value P2_003_INGRESS_EGRESS_EVIDENCE_FILE)")"
[[ -r "$egress_evidence_path" ]] || fail "P2-003 ingress egress evidence file is missing"
egress_evidence="$(tr -d '\r' < "$egress_evidence_path")"
grep -Eq '^RESULT:[[:space:]]*PASS[[:space:]]*$' <<<"$egress_evidence" \
  || fail "P2-003 ingress egress evidence is not PASS"
grep -Eq '^METHOD:[[:space:]]*(IT_APPROVED_FIREWALL|IT_APPROVED_PROBE)[[:space:]]*$' <<<"$egress_evidence" \
  || fail "P2-003 ingress egress evidence method is not IT_APPROVED_FIREWALL or IT_APPROVED_PROBE"

echo "RESULT: PASS"
echo "ACTION: validate"
