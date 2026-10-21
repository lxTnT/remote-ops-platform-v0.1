#!/usr/bin/env bash
set -euo pipefail

# P2-003D runtime validator.
#
# This script is deliberately runtime-oriented: every safety decision is made
# from Docker's actual container/network metadata, not only from Compose YAML.
# It must be run from the exact P2-003D delivery directory on Ubuntu.

layout_bootstrap_script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
layout_bootstrap_python=/usr/bin/python3
if [[ ! -x "$layout_bootstrap_python" ]]; then layout_bootstrap_python=/usr/local/bin/python3; fi
if [[ ! -x "$layout_bootstrap_python" ]]; then echo 'RUNTIME_LAYOUT_ERROR=BOOTSTRAP_UNAVAILABLE' >&2; exit 1; fi
"$layout_bootstrap_python" -I -B - "$layout_bootstrap_script_dir" <<'PY'
import hashlib, os, re, stat, sys
from pathlib import Path
def fail(code): print(f"RUNTIME_LAYOUT_ERROR={code}", file=sys.stderr); raise SystemExit(1)
scripts = Path(sys.argv[1]); runtime = scripts.parent
legacy = runtime.name == "p2-003" and runtime.parent.name == "deploy"
package = runtime.parent.parent if legacy else runtime
common_rel = "deploy/p2-003/scripts/layout_common.sh" if legacy else "scripts/layout_common.sh"
helper_rel = "deploy/p2-003/scripts/runtime-layout.py" if legacy else "scripts/runtime-layout.py"
if scripts != (package / "deploy/p2-003/scripts" if legacy else package / "scripts"): fail("LAYOUT_PARENT_INVALID")
def directory(path):
    try: info = path.lstat()
    except OSError: fail("HELPER_TRUST_INVALID")
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode): fail("HELPER_TRUST_INVALID")
    if os.name == "posix" and info.st_uid != 0: fail("HELPER_OWNER_INVALID")
    if stat.S_IMODE(info.st_mode) & 0o022: fail("HELPER_PERMISSIONS_INVALID")
def regular(path, executable=False):
    try: info = path.lstat()
    except OSError: fail("HELPER_TRUST_INVALID")
    if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_nlink != 1: fail("HELPER_TRUST_INVALID")
    if os.name == "posix" and info.st_uid != 0: fail("HELPER_OWNER_INVALID")
    mode = stat.S_IMODE(info.st_mode)
    if executable and mode != 0o755 or not executable and mode & 0o022: fail("HELPER_PERMISSIONS_INVALID")
directory(package)
if legacy: directory(package / "deploy"); directory(runtime)
directory(scripts)
manifest = package / "MANIFEST-SHA256.txt"; common = package / common_rel; helper = package / helper_rel
regular(manifest); regular(common, executable=True); regular(helper, executable=True)
try: text = manifest.read_bytes().decode("ascii")
except (OSError, UnicodeDecodeError): fail("MANIFEST_INVALID")
if "\r" in text: fail("MANIFEST_INVALID")
entries = {}
for line in text.splitlines():
    if not line: continue
    match = re.fullmatch(r"([0-9a-f]{64})  ([^/].*)", line)
    if match is None: fail("MANIFEST_INVALID")
    digest, relative = match.groups(); parts = relative.split("/")
    if relative in entries or relative == "MANIFEST-SHA256.txt" or any(part in {"", ".", ".."} for part in parts): fail("MANIFEST_INVALID")
    entries[relative] = digest
for relative, path in ((common_rel, common), (helper_rel, helper)):
    expected = entries.get(relative)
    if expected is None: fail("MANIFEST_HASH_MISMATCH")
    try: actual = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError: fail("HELPER_TRUST_INVALID")
    if actual != expected: fail("MANIFEST_HASH_MISMATCH")
PY
SCRIPT_DIR="$layout_bootstrap_script_dir"
source "$SCRIPT_DIR/layout_common.sh"
ROOT_DIR="$LAYOUT_RUNTIME_ROOT"
cd "$ROOT_DIR"

fail() {
  echo "RESULT: FAIL"
  echo "REASON: $*"
  exit 1
}

image_dir="${OFFLINE_IMAGE_DIR:-$LAYOUT_IMAGE_DIR}"
manifest="$image_dir/MANIFEST.json"
source_commit="$(tr -d '[:space:]' < "$image_dir/SOURCE-COMMIT.txt")"
bash "$ROOT_DIR/scripts/validate-image-provenance.sh" loaded "$manifest" "$source_commit" \
  || fail "loaded image provenance contract was rejected"
frontend_enabled=0
if grep -q '"image"[[:space:]]*:[[:space:]]*"remote-ops/frontend:' "$manifest"; then
  frontend_enabled=1
fi

[[ -r "$ROOT_DIR/.env" ]] || fail ".env is missing or unreadable"
command -v realpath >/dev/null 2>&1 || fail "realpath is not installed"
command -v python3 >/dev/null 2>&1 || fail "python3 is not installed"
command -v nginx >/dev/null 2>&1 || fail "nginx is not installed"
python3 "$ROOT_DIR/scripts/validate-browser-origin.py" "$ROOT_DIR/.env" || fail "browser-origin configuration contract is invalid"
bash "$ROOT_DIR/scripts/validate-extension-jar.sh" \
  || fail "current package Guacamole extension JAR validation failed"
if [[ -r "$ROOT_DIR/scripts/runtime_release/artifact_proof.py" ]]; then
  jar_artifact_source="$(bash "$ROOT_DIR/scripts/remoteops" --version-directory "$ROOT_DIR" artifact source --role guacamole-extension-jar | python3 -c 'import json,sys;print(json.load(sys.stdin)["source_commit"])')" || fail 'JAR artifact proof rejected'
  [[ "$jar_artifact_source" =~ ^[0-9a-f]{40}$ ]] || fail 'JAR artifact source is invalid'
fi

env_value() {
  layout_env_value "$1"
}

resolve_path() {
  local value="$1"
  if [[ "$value" = /* ]]; then
    printf '%s' "$value"
  else
    printf '%s/%s' "$ROOT_DIR" "$value"
  fi
}

browser_transport_mode="$(env_value BROWSER_TRANSPORT_MODE)"
browser_nginx_template="$(env_value BROWSER_NGINX_TEMPLATE)"
browser_nginx_config_file="$(env_value BROWSER_NGINX_CONFIG_FILE)"
browser_nginx_template_path="$ROOT_DIR/nginx/$browser_nginx_template"
[[ -r "$browser_nginx_template_path" ]] || fail "selected browser Nginx template is not readable"
if [[ "$browser_nginx_config_file" != /* ]]; then
  browser_nginx_config_file="$ROOT_DIR/$browser_nginx_config_file"
fi
[[ -r "$browser_nginx_config_file" ]] || fail "active browser Nginx configuration is not readable"
python3 "$ROOT_DIR/scripts/validate-nginx-browser.py" "$browser_transport_mode" "$browser_nginx_config_file" || fail "active browser Nginx configuration does not match selected transport mode"
nginx -t >/dev/null 2>&1 || fail "Nginx configuration test failed"

# Compose itself gives COMPOSE_PROJECT_NAME from the shell higher precedence
# than .env.  Pin the project name explicitly so Compose and all runtime
# network filters use exactly the same value.
project_name="$(env_value COMPOSE_PROJECT_NAME)"
project_name="${project_name:-remote-ops-p2-003}"
COMPOSE=(docker compose
  --project-directory "$ROOT_DIR"
  --project-name "$project_name"
  --env-file "$ROOT_DIR/.env"
  -f "$ROOT_DIR/docker-compose.yml")

"${COMPOSE[@]}" config --quiet || fail "Compose configuration is invalid"
"${COMPOSE[@]}" ps -a

all_services=(
  app-mysql app-migrate api sync-worker revoke-worker
  gateway-db gateway-migrate gateway gateway-worker
  guac-db guac-schema guac-db-init guacd guacamole
)
running_services=(
  app-mysql api sync-worker revoke-worker
  gateway-db gateway gateway-worker guac-db guacd guacamole
)
if (( frontend_enabled )); then
  all_services+=(frontend)
  running_services+=(frontend)
fi
one_shot_services=(app-migrate gateway-migrate guac-schema guac-db-init)

# Return exactly one container ID for the active Compose service.  A stale or
# scaled duplicate is a validation failure rather than an arbitrary choice.
container_id() {
  local service="$1" ids count
  ids="$("${COMPOSE[@]}" ps -aq "$service" 2>/dev/null | tr -d '\r' | sed '/^[[:space:]]*$/d' || true)"
  if [[ -z "$ids" ]]; then
    fail "service has no container: $service"
  fi
  count="$(printf '%s\n' "$ids" | wc -l | tr -d '[:space:]')"
  [[ "$count" == 1 ]] || fail "service has multiple containers: $service ($count)"
  printf '%s' "$ids"
}

assert_running() {
  local service="$1" id running
  id="$(container_id "$service")"
  running="$(docker inspect -f '{{.State.Running}}' "$id" | tr -d '\r')"
  [[ "$running" == true ]] || fail "service is not running: $service"
}

for service in "${all_services[@]}"; do
  container_id "$service" >/dev/null
done
for service in "${running_services[@]}"; do
  assert_running "$service"
done

# A one-shot container must have stopped before its exit code is trusted.  An
# exited=false container can still expose an initial/default ExitCode of 0.
assert_completed() {
  local service="$1" id running code status
  id="$(container_id "$service")"
  running="$(docker inspect -f '{{.State.Running}}' "$id" | tr -d '\r')"
  [[ "$running" == false ]] || fail "one-shot service is still running: $service"
  status="$(docker inspect -f '{{.State.Status}}' "$id" | tr -d '\r')"
  [[ "$status" == exited ]] || fail "one-shot service is not exited: $service ($status)"
  code="$(docker inspect -f '{{.State.ExitCode}}' "$id" | tr -d '\r')"
  [[ "$code" == 0 ]] || fail "one-shot service failed: $service (exit $code)"
}

for service in "${one_shot_services[@]}"; do
  assert_completed "$service"
done

# Any configured healthcheck must be healthy.  This catches a DB/API that is
# running but not ready, while allowing services that intentionally have no
# healthcheck (for example guacd) to be covered by their other gates.
assert_healthchecks() {
  local service="$1" id health
  id="$(container_id "$service")"
  health="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$id" | tr -d '\r')"
  if [[ "$health" != none && "$health" != healthy ]]; then
    fail "$service healthcheck is not healthy: $health"
  fi
}

for service in "${running_services[@]}"; do
  assert_healthchecks "$service"
done
for service in app-mysql api gateway-db gateway guac-db; do
  id="$(container_id "$service")"
  health="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$id" | tr -d '\r')"
  [[ "$health" == healthy ]] || fail "$service must expose a healthy healthcheck, got ${health:-unset}"
done

# guac-schema is intentionally isolated from every application network.
schema_id="$(container_id guac-schema)"
schema_network_mode="$(docker inspect -f '{{.HostConfig.NetworkMode}}' "$schema_id" | tr -d '\r')"
[[ "$schema_network_mode" == none ]] || fail "guac-schema must run with network_mode=none, got $schema_network_mode"
schema_networks="$(docker inspect -f '{{range $name, $value := .NetworkSettings.Networks}}{{printf "%s\n" $name}}{{end}}' "$schema_id" | sed 's/\r$//' | sed '/^[[:space:]]*$/d')"
case "$schema_networks" in
  ""|none) ;;
  *) fail "guac-schema unexpectedly has Docker networks: $schema_networks" ;;
esac
schema_volume="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/schema"}}{{.Name}}{{end}}{{end}}' "$schema_id" | tr -d '\r')"
[[ -n "$schema_volume" ]] || fail "guac-schema schema volume is missing"
docker run --rm --network none -v "${schema_volume}:/schema:ro" --entrypoint sh guacamole/guacamole:1.6.0 \
  -ec 'test -s /schema/initdb.sql' \
  || fail "guac-schema initdb.sql is missing or empty"
# Prove the existing schema path is idempotent.  This is safe because the
# service is a completed restart:no one-shot container.
docker start -a "$schema_id" >/dev/null || fail "guac-schema did not exit successfully on rerun"
assert_completed guac-schema
docker run --rm --network none -v "${schema_volume}:/schema:ro" --entrypoint sh guacamole/guacamole:1.6.0 \
  -ec 'test -s /schema/initdb.sql' \
  || fail "guac-schema initdb.sql became empty after idempotent rerun"

network_names_for_container() {
  docker inspect -f '{{range $name, $value := .NetworkSettings.Networks}}{{printf "%s\n" $name}}{{end}}' "$1" \
    | sed 's/\r$//' | sed '/^[[:space:]]*$/d'
}

network_suffixes() {
  local id="$1" network suffix label_project result=""
  while IFS= read -r network; do
    [[ -n "$network" ]] || continue
    [[ "$network" == "${project_name}_"* ]] || fail "container is attached to non-project network: $network"
    suffix="${network#${project_name}_}"
    label_project="$(docker network inspect -f '{{index .Labels "com.docker.compose.project"}}' "$network" 2>/dev/null | tr -d '\r')"
    [[ "$label_project" == "$project_name" ]] || fail "network has unexpected Compose project label: $network"
    result+="${suffix}"$'\n'
  done < <(network_names_for_container "$id")
  printf '%s' "$result" | sort -u
}

assert_network_set() {
  local service="$1" id expected actual
  shift
  id="$(container_id "$service")"
  expected="$(printf '%s\n' "$@" | sed '/^[[:space:]]*$/d' | sort -u)"
  actual="$(network_suffixes "$id")"
  [[ "$actual" == "$expected" ]] || fail "$service network set mismatch (expected: $expected; actual: $actual)"
}

# Exact runtime network matrix.  This is intentionally complete: a service
# attached to one extra network is a security failure, not merely a warning.
assert_network_set app-mysql app-db
assert_network_set app-migrate app-db
assert_network_set api app-db api-ingress proxmox-egress remote-ops-control
if (( frontend_enabled )); then
  assert_network_set frontend frontend-ingress
fi
assert_network_set sync-worker app-db feishu-egress
assert_network_set revoke-worker app-db proxmox-egress remote-ops-control
assert_network_set gateway-db gateway-db
assert_network_set gateway-migrate gateway-db
assert_network_set gateway gateway-db gateway-ingress guac-extension-control remote-ops-control
assert_network_set gateway-worker gateway-db remote-ops-control
assert_network_set guac-db guac-backend
assert_network_set guac-db-init guac-backend
assert_network_set guacd guac-backend rdp-egress
assert_network_set guacamole guac-backend guac-extension-control operator-ingress

# Return exactly one network belonging to this Compose project and logical key.
network_name_for() {
  local key="$1" candidates count
  candidates="$(docker network ls \
    --filter "label=com.docker.compose.project=${project_name}" \
    --filter "label=com.docker.compose.network=${key}" \
    --format '{{.Name}}' | tr -d '\r' | sed '/^[[:space:]]*$/d')"
  if [[ -z "$candidates" ]]; then
    fail "$key network is missing"
  fi
  count="$(printf '%s\n' "$candidates" | wc -l | tr -d '[:space:]')"
  [[ "$count" == 1 ]] || fail "$key network is not unique for project $project_name ($count matches)"
  printf '%s' "$candidates"
}

assert_network_properties() {
  local key="$1" expected_internal="$2" name internal driver
  name="$(network_name_for "$key")"
  internal="$(docker network inspect -f '{{.Internal}}' "$name" | tr -d '\r')"
  driver="$(docker network inspect -f '{{.Driver}}' "$name" | tr -d '\r')"
  [[ "$internal" == "$expected_internal" ]] || fail "$key internal must be $expected_internal, got $internal"
  [[ "$driver" == bridge ]] || fail "$key driver must be bridge, got $driver"
}

for network_key in app-db gateway-db remote-ops-control guac-extension-control guac-backend; do
  assert_network_properties "$network_key" true
done

extension_network="$(network_name_for guac-extension-control)"
extension_members="$(docker network inspect -f '{{range $id, $container := .Containers}}{{printf "%s\n" $id}}{{end}}' "$extension_network" | sed 's/\r$//' | sed '/^[[:space:]]*$/d' | sort -u)"
gateway_id="$(container_id gateway)"
guacamole_id="$(container_id guacamole)"
expected_members="$(printf '%s\n' "$gateway_id" "$guacamole_id" | sed 's/\r$//' | sed '/^[[:space:]]*$/d' | sort -u)"
[[ "$extension_members" == "$expected_members" ]] || fail "extension control network has unexpected members"

assert_ingress_network() {
  local network_key="$1" service="$2" expected_id="$3" network_name option_value members internal driver
  network_name="$(network_name_for "$network_key")"
  internal="$(docker network inspect -f '{{.Internal}}' "$network_name" | tr -d '\r')"
  driver="$(docker network inspect -f '{{.Driver}}' "$network_name" | tr -d '\r')"
  [[ "$internal" == false ]] || fail "$network_key must be non-internal, got $internal"
  [[ "$driver" == bridge ]] || fail "$network_key driver must be bridge, got $driver"
  for option in com.docker.network.bridge.enable_ip_masquerade com.docker.network.bridge.enable_icc; do
    option_value="$(docker network inspect -f "{{index .Options \"${option}\"}}" "$network_name" | tr -d '\r')"
    [[ "$option_value" == false ]] || fail "$network_key ${option} must be false, got ${option_value:-unset}"
  done
  members="$(docker network inspect -f '{{range $id, $container := .Containers}}{{printf "%s\n" $id}}{{end}}' "$network_name" | sed 's/\r$//' | sed '/^[[:space:]]*$/d' | sort)"
  [[ "$members" == "$expected_id" ]] || fail "$network_key must contain only ${service}; actual members: ${members:-none}"
}

api_id="$(container_id api)"
assert_ingress_network api-ingress api "$api_id"
assert_ingress_network gateway-ingress gateway "$gateway_id"
assert_ingress_network operator-ingress guacamole "$guacamole_id"
if (( frontend_enabled )); then
  frontend_id="$(container_id frontend)"
  assert_ingress_network frontend-ingress frontend "$frontend_id"
fi

# Functional outbound paths use dedicated networks.  Docker
# does not provide destination policy here: company firewall/DOCKER-USER or an
# approved proxy remains a separate, mandatory evidence gate below.
assert_controlled_egress_network() {
  local network_key="$1" service="$2" network_name option_value members internal driver
  shift 2
  local expected_id
  expected_id="$(printf '%s\n' "$@" | sed '/^[[:space:]]*$/d' | sort -u)"
  network_name="$(network_name_for "$network_key")"
  internal="$(docker network inspect -f '{{.Internal}}' "$network_name" | tr -d '\r')"
  driver="$(docker network inspect -f '{{.Driver}}' "$network_name" | tr -d '\r')"
  [[ "$internal" == false ]] || fail "$network_key must be non-internal for approved egress"
  [[ "$driver" == bridge ]] || fail "$network_key driver must be bridge, got $driver"
  option_value="$(docker network inspect -f '{{index .Options "com.docker.network.bridge.enable_ip_masquerade"}}' "$network_name" | tr -d '\r')"
  [[ "$option_value" == true ]] || fail "$network_key must explicitly enable bridge IP masquerading, got ${option_value:-unset}"
  option_value="$(docker network inspect -f '{{index .Options "com.docker.network.bridge.enable_icc"}}' "$network_name" | tr -d '\r')"
  [[ "$option_value" == false ]] || fail "$network_key must disable bridge inter-container connectivity, got ${option_value:-unset}"
  members="$(docker network inspect -f '{{range $id, $container := .Containers}}{{printf "%s\n" $id}}{{end}}' "$network_name" | sed 's/\r$//' | sed '/^[[:space:]]*$/d' | sort)"
  [[ "$members" == "$expected_id" ]] || fail "$network_key must contain only ${service}"
}

sync_worker_id="$(container_id sync-worker)"
guacd_id="$(container_id guacd)"
api_id="$(container_id api)"
revoke_worker_id="$(container_id revoke-worker)"
assert_controlled_egress_network feishu-egress sync-worker "$sync_worker_id"
assert_controlled_egress_network rdp-egress guacd "$guacd_id"
assert_controlled_egress_network proxmox-egress "api and revoke-worker" "$api_id" "$revoke_worker_id"

manifest_image_id() {
  local image_ref="$1"
  python3 - "$manifest" "$image_ref" <<'PY'
import json
import sys

manifest_path, image_ref = sys.argv[1:]
with open(manifest_path, encoding="utf-8") as handle:
    entries = json.load(handle)
matches = [entry for entry in entries if entry.get("image") == image_ref]
if len(matches) != 1:
    raise SystemExit(1)
image_id = matches[0].get("image_id")
if not isinstance(image_id, str) or not image_id.startswith("sha256:"):
    raise SystemExit(1)
print(image_id)
PY
}

assert_runtime_image_provenance() {
  local service="$1" container_id="$2" image_key="$3" image_ref runtime_id runtime_revision expected_id expected_revision
  image_ref="$(env_value "$image_key")"
  [[ -n "$image_ref" ]] || fail "$image_key is empty in .env"
  runtime_id="$(docker inspect -f '{{.Image}}' "$container_id" | tr -d '\r')"
  [[ "$runtime_id" =~ ^sha256:[0-9a-f]{64}$ ]] || fail "$service runtime image ID is unavailable"
  runtime_revision="$(docker inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$container_id" | tr -d '\r')"
  expected_revision="$source_commit"
  if [[ "$service" == frontend && -r "$ROOT_DIR/scripts/runtime_release/artifact_proof.py" ]]; then
    expected_revision="$(bash "$ROOT_DIR/scripts/remoteops" --version-directory "$ROOT_DIR" artifact source --role frontend-image | python3 -c 'import json,sys;print(json.load(sys.stdin)["source_commit"])')" || fail 'frontend artifact proof rejected'
  fi
  [[ "$runtime_revision" == "$expected_revision" ]] || fail "$service runtime image revision differs from Manifest source commit"
  expected_id="$(manifest_image_id "$image_ref")" || fail "$service image is absent from Manifest"
  [[ "$runtime_id" == "$expected_id" ]] || fail "$service runtime image ID differs from Manifest"
}

assert_runtime_image_provenance api "$api_id" API_IMAGE
assert_runtime_image_provenance gateway "$gateway_id" GATEWAY_IMAGE
if (( frontend_enabled )); then
  assert_runtime_image_provenance frontend "$frontend_id" FRONTEND_IMAGE
fi

# Compose 2.40.3 supports gw_priority on service network attachments.  The
# static contract gives proxmox-egress the sole highest priority; this runtime
# gate proves Docker actually installed the corresponding network gateway as
# the API and revoke-worker containers' IPv4 default route.  Host curl success
# is not enough: the request must leave from each container itself.
assert_proxmox_default_route() {
  local network_name="$1" service="$2" container_id="$3" endpoint_gateway route_hex route_gateway
  endpoint_gateway="$(docker inspect -f "{{range \$name, \$network := .NetworkSettings.Networks}}{{if eq \$name \"${network_name}\"}}{{\$network.Gateway}}{{end}}{{end}}" "$container_id" | tr -d '\r')"
  [[ "$endpoint_gateway" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] \
    || fail "proxmox-egress $service endpoint gateway is missing"
  route_hex="$(docker exec "$container_id" sh -ec 'awk '\''$2 == "00000000" && $3 != "00000000" {print $3; exit}'\'' /proc/net/route' | tr -d '\r')"
  [[ "$route_hex" =~ ^[0-9A-Fa-f]{8}$ ]] \
    || fail "$service container has no IPv4 default route"
  route_gateway="$(docker exec "$container_id" python -c 'import ipaddress,sys; raw=sys.argv[1]; print(ipaddress.IPv4Address(int.from_bytes(bytes.fromhex(raw), "little")))' "$route_hex" | tr -d '\r')"
  [[ "$route_gateway" == "$endpoint_gateway" ]] \
    || fail "$service default route does not use proxmox-egress gateway"
}

proxmox_network_name="$(network_name_for proxmox-egress)"
assert_proxmox_default_route "$proxmox_network_name" api "$api_id"
assert_proxmox_default_route "$proxmox_network_name" revoke-worker "$revoke_worker_id"

# Prove the complete in-container path: the running API and revoke-worker
# processes must use their mounted PVE CA and token to perform authenticated
# read-only HTTPS GETs.  The app entrypoint leaves only a fixed presence marker
# because a Docker exec process does not inherit environment exports made by
# PID 1.  The marker proves that PID 1 loaded a non-empty mounted Secret while
# keeping the Secret value out of the probe output and process arguments.
# No URL, token, response body, or certificate material is printed.
assert_proxmox_container_readonly_get() {
  local service="$1" container_id="$2"
  if ! docker exec --user 0 -i "$container_id" python - >/dev/null 2>&1 <<'PY'
from pathlib import Path
import os
import ssl
import urllib.request
from urllib.parse import urlsplit, urlunsplit

marker = Path("/run/remote-ops/proxmox-runtime.present")
if marker.read_text(encoding="utf-8").strip() != "REMOTE_OPS_PVE_RUNTIME_READY_V1":
    raise SystemExit(1)
base = os.environ.get("APP_PROXMOX_API_BASE_URL", "").rstrip("/")
parsed = urlsplit(base)
if parsed.scheme != "https" or parsed.path.rstrip("/") != "/api2/json":
    raise SystemExit(1)
token = Path("/run/secrets/proxmox_api_token").read_text(encoding="utf-8").strip()
if not token:
    raise SystemExit(1)
ca_file = os.environ.get("APP_PROXMOX_CA_CERT_FILE", "/run/secrets/proxmox_ca_bundle.crt")
endpoint = urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip("/") + "/version", "", ""))
context = ssl.create_default_context(cafile=ca_file)
request = urllib.request.Request(
    endpoint,
    headers={"Accept": "application/json", "Authorization": f"PVEAPIToken={token}"},
    method="GET",
)
with urllib.request.urlopen(request, context=context, timeout=10) as response:
    if response.status != 200:
        raise SystemExit(1)
PY
  then
    fail "$service container Proxmox read-only HTTPS GET failed"
  fi
echo "CHECK: proxmox-$service-readonly-get=PASS"
}

assert_proxmox_container_readonly_get api "$api_id"
assert_proxmox_container_readonly_get revoke-worker "$revoke_worker_id"

assert_guacamole_secret_runtime() {
  local guacamole_container_id="$1" secret_dir_count secret_dir expected_names actual_names
  secret_dir_count="$(docker exec --user 0 "$guacamole_container_id" sh -ec '
    find /tmp -maxdepth 1 -type d -name "remote-ops-guacamole-secrets.*" -print | sed "/^[[:space:]]*$/d" | wc -l
  ' | tr -d '\r')"
  [[ "$secret_dir_count" == 1 ]] || fail "Guacamole runtime Secret directory count is not exactly one"
  secret_dir="$(docker exec --user 0 "$guacamole_container_id" sh -ec '
    find /tmp -maxdepth 1 -type d -name "remote-ops-guacamole-secrets.*" -print -quit
  ' | tr -d '\r')"
  [[ -n "$secret_dir" ]] || fail "Guacamole runtime Secret directory is missing"
  docker exec --user 0 "$guacamole_container_id" sh -ec '
    set -eu
    dir="$1"
    uid="$(id -u guacamole)"
    gid="$(id -g guacamole)"
    [ "$(stat -c "%u:%g:%a" "$dir")" = "$uid:$gid:700" ]
    expected="connection_catalog extension_key gateway_tls_ca guac_db_password"
    actual="$(find "$dir" -mindepth 1 -maxdepth 1 -type f -printf "%f\n" | sort | tr "\n" " ")"
    [ "$actual" = "connection_catalog extension_key gateway_tls_ca guac_db_password " ]
    for name in $expected; do
      [ "$(stat -c "%u:%g:%a" "$dir/$name")" = "$uid:$gid:400" ]
    done
  ' sh "$secret_dir" >/dev/null 2>&1 || fail "Guacamole runtime Secret ownership/mode contract failed"
  docker exec --user guacamole "$guacamole_container_id" sh -ec '
    dir="$(find /tmp -maxdepth 1 -type d -name "remote-ops-guacamole-secrets.*" -print -quit)"
    [ -n "$dir" ]
    for secret in "$dir"/*; do test -r "$secret"; done
  ' >/dev/null 2>&1 || fail "Guacamole user cannot read normalized runtime Secret files"
  echo "CHECK: guacamole-secret-runtime=PASS"
}

guacamole_id="$(container_id guacamole)"
assert_guacamole_secret_runtime "$guacamole_id"

transfer_gid="$(env_value APP_FILE_TRANSFER_DIRECTORY_GID)"
transfer_gid="${transfer_gid:-1000}"
[[ "$transfer_gid" == 1000 ]] || fail "APP_FILE_TRANSFER_DIRECTORY_GID must be the approved 1000 contract"

assert_guacamole_process_identity() {
  local guacamole_container_id="$1" expected_transfer_gid="$2"
  local configured_transfer_gid java_status java_pid java_uid java_gid java_groups
  local transfer_group_record transfer_group transfer_group_gid guacamole_user group_add
  local -a group_tokens
  local expected_groups actual_groups

  configured_transfer_gid="$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$guacamole_container_id" \
    | sed -n 's/^REMOTE_OPS_TRANSFER_GID=//p' | tr -d '\r')"
  [[ "$configured_transfer_gid" == "$expected_transfer_gid" ]] \
    || fail "Guacamole runtime transfer GID environment mismatch"

  transfer_group_record="$(docker exec --user 0 "$guacamole_container_id" getent group "$expected_transfer_gid" \
    | tr -d '\r')"
  [[ "$transfer_group_record" != *$'\n'* && -n "$transfer_group_record" ]] \
    || fail "Guacamole transfer GID does not resolve to one in-container group"
  IFS=: read -r transfer_group _ transfer_group_gid _ <<< "$transfer_group_record"
  [[ "$transfer_group" =~ ^[A-Za-z_][A-Za-z0-9_.-]*$ && "$transfer_group_gid" == "$expected_transfer_gid" ]] \
    || fail "Guacamole transfer group mapping is invalid"

  if ! java_status="$(docker exec --user 0 "$guacamole_container_id" sh -ec '
    set -eu
    java_pid=""
    for cmdline_path in /proc/[0-9]*/cmdline; do
      pid="${cmdline_path#/proc/}"
      pid="${pid%/cmdline}"
      [ "$pid" != "$$" ] || continue
      cmdline="$(tr "\\000" " " < "$cmdline_path" 2>/dev/null || true)"
      case "$cmdline" in
        *org.apache.catalina.startup.Bootstrap*) java_pid="$pid"; break ;;
      esac
    done
    [ -n "$java_pid" ]
    uid="$(grep "^Uid:" "/proc/$java_pid/status" | cut -f2)"
    gid="$(grep "^Gid:" "/proc/$java_pid/status" | cut -f2)"
    groups="$(grep "^Groups:" "/proc/$java_pid/status" | cut -f2-)"
    printf "%s|%s|%s|%s\\n" "$java_pid" "$uid" "$gid" "$groups"
  ')"; then
    fail "Guacamole Java/Tomcat process could not be located or inspected"
  fi
  IFS='|' read -r java_pid java_uid java_gid java_groups <<< "$java_status"
  [[ "$java_pid" =~ ^[0-9]+$ && "$java_uid" == 1001 && "$java_gid" == 1001 ]] \
    || fail "Guacamole Java/Tomcat process must run as 1001:1001, got $java_uid:$java_gid"
  read -r -a group_tokens <<< "$java_groups"
  [[ " ${group_tokens[*]} " == *" $expected_transfer_gid "* ]] \
    || fail "Guacamole Java/Tomcat process Groups does not contain transfer GID $expected_transfer_gid"
  expected_groups="$(printf '%s\n' 1001 "$expected_transfer_gid" | sort -n | uniq | tr '\n' ' ' | sed 's/[[:space:]]*$//')"
  actual_groups="$(printf '%s\n' "${group_tokens[@]}" | sort -n | uniq | tr '\n' ' ' | sed 's/[[:space:]]*$//')"
  [[ "$actual_groups" == "$expected_groups" ]] \
    || fail "Guacamole Java/Tomcat process has an unexpected supplementary group set: $java_groups"

  guacamole_user="$(docker inspect -f '{{.Config.User}}' "$guacamole_container_id" | tr -d '\r')"
  [[ "$guacamole_user" == 0:0 ]] || fail "Guacamole wrapper container must start as root, got $guacamole_user"
  group_add="$(docker inspect -f '{{json .HostConfig.GroupAdd}}' "$guacamole_container_id" | tr -d '\r')"
  [[ "$group_add" == *"\"$expected_transfer_gid\""* ]] \
    || fail "Guacamole Docker supplementary transfer group is missing"
  echo "CHECK: guacamole-process-identity=PASS uid=$java_uid gid=$java_gid groups=$java_groups"
}

assert_guacamole_transfer_access() {
  local guacamole_container_id="$1" expected_transfer_gid="$2" transfer_group
  transfer_group="$(docker exec --user 0 "$guacamole_container_id" getent group "$expected_transfer_gid" \
    | awk -F: 'NR == 1 {print $1}')"
  [[ "$transfer_group" =~ ^[A-Za-z_][A-Za-z0-9_.-]*$ ]] \
    || fail "Guacamole transfer group cannot be resolved for permission probe"
  docker exec --user 0 "$guacamole_container_id" sh -ec '
    set -eu
    gid="$1"
    group="$2"
    dir="$(mktemp -d /tmp/remote-ops-transfer-permission.XXXXXXXX)"
    cleanup() { rm -rf -- "$dir"; }
    trap cleanup EXIT
    chown "0:$gid" "$dir"
    chmod 0770 "$dir"
    printf "fe012-18a-probe\\n" > "$dir/source"
    chown "0:$gid" "$dir/source"
    chmod 0660 "$dir/source"
    if runuser --user guacamole -- sh -ec "test -x \"$dir\" && test -r \"$dir/source\""; then
      echo "plain runuser unexpectedly accessed the 0770 probe" >&2
      exit 1
    fi
    runuser --user guacamole --group guacamole --supp-group "$group" -- sh -ec \
      "test -x \"$dir\" && test -r \"$dir/source\""
  ' sh "$expected_transfer_gid" "$transfer_group" \
    || fail "Guacamole controlled supplementary-group directory access failed"
  echo "CHECK: guacamole-transfer-permission-probe=PASS gid=$expected_transfer_gid"
}

assert_guacamole_process_identity "$guacamole_id" "$transfer_gid"

# The API and revoke worker own the writable lifecycle side of the shared
# volume; guacd is the only protocol writer. Guacamole receives the identical
# named volume read-only for runtime realpath proofs. Validate Docker's
# resolved Mounts and supplementary group rather than trusting Compose text.
assert_transfer_volume_contract() {
  local service="$1" expected_rw="$2" id actual expected group_add
  id="$(container_id "$service")"
  actual="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/transfer"}}{{.Name}}|{{.Type}}|{{.RW}}{{end}}{{end}}' "$id" | tr -d '\r')"
  expected="${transfer_volume_name}|volume|${expected_rw}"
  [[ "$actual" == "$expected" ]] || fail "$service /transfer mount mismatch"
}

transfer_volume_name="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/transfer"}}{{.Name}}{{end}}{{end}}' "$guacd_id" | tr -d '\r')"
[[ -n "$transfer_volume_name" ]] || fail "guacd transfer volume name is missing"
assert_transfer_volume_contract api true
assert_transfer_volume_contract revoke-worker true
assert_transfer_volume_contract guacd true
assert_transfer_volume_contract guacamole false
assert_guacamole_transfer_access "$guacamole_id" "$transfer_gid"
echo "CHECK: transfer-volume-contract=PASS"

# The one-shot sync command must use the image-delivered helper, not rely on a
# host-side workaround.  Check both executable permission and a no-output
# invocation that proves the helper can load the controlled DB environment.
assert_runtime_env_helper() {
  local worker_id="$1"
  docker exec "$worker_id" test -x /usr/local/bin/remote-ops-runtime-env \
    || fail "sync-worker runtime helper is missing or not executable"
  docker exec "$worker_id" /usr/local/bin/remote-ops-runtime-env \
    python -c 'import os,sys; value=os.environ.get("APP_DATABASE_URL", ""); sys.exit(0 if value.startswith("mysql+pymysql://") else 1)' \
    >/dev/null \
    || fail "sync-worker runtime helper could not load the controlled runtime environment"
}

assert_runtime_env_helper "$sync_worker_id"

host_port_bindings() {
  local id="$1"
  docker inspect -f '{{range $port, $bindings := .HostConfig.PortBindings}}{{range $binding := $bindings}}{{if $binding.HostPort}}{{printf "%s|%s|%s\n" $port $binding.HostIp $binding.HostPort}}{{end}}{{end}}{{end}}' "$id" \
    | sed 's/\r$//' | sed '/^[[:space:]]*$/d' | sort
}

# NetworkSettings.Ports includes image EXPOSE declarations with null bindings.
# Only HostConfig.PortBindings represents actual host publication.
assert_no_host_ports() {
  local service="$1" id bindings
  id="$(container_id "$service")"
  bindings="$(host_port_bindings "$id")"
  [[ -z "$bindings" ]] || fail "$service has published host ports: $bindings"
}

for service in app-mysql gateway-db guac-db guacd; do
  assert_no_host_ports "$service"
done

assert_loopback_port() {
  local service="$1" container_port="$2" host_port="$3" id binding published expected
  id="$(container_id "$service")"
  expected="${container_port}/tcp|127.0.0.1|${host_port}"
  binding="$(host_port_bindings "$id")"
  [[ "$binding" == "$expected" ]] || fail "$service HostConfig.PortBindings must be exactly ${expected}, got ${binding:-none}"
  published="$("${COMPOSE[@]}" port "$service" "$container_port" 2>/dev/null | tr -d '\r' | sed '/^[[:space:]]*$/d' | tail -n 1)"
  [[ "$published" == "127.0.0.1:${host_port}" ]] || fail "$service compose port is not loopback ${host_port}: ${published:-none}"
  command -v ss >/dev/null 2>&1 || fail "ss is required to verify host listeners"
  ss -lntH | awk -v expected="127.0.0.1:${host_port}" '$4 == expected {found=1} END {exit(found ? 0 : 1)}' \
    || fail "$service host listener 127.0.0.1:${host_port} is missing"
}

api_bind_port="$(env_value API_BIND_PORT)"; api_bind_port="${api_bind_port:-8010}"
gateway_bind_port="$(env_value GATEWAY_BIND_PORT)"; gateway_bind_port="${gateway_bind_port:-8090}"
guacamole_bind_port="$(env_value GUACAMOLE_BIND_PORT)"; guacamole_bind_port="${guacamole_bind_port:-8180}"
assert_loopback_port api 8443 "$api_bind_port"
assert_loopback_port gateway 8443 "$gateway_bind_port"
assert_loopback_port guacamole 8080 "$guacamole_bind_port"
if (( frontend_enabled )); then
  frontend_bind_port="$(env_value FRONTEND_BIND_PORT)"; frontend_bind_port="${frontend_bind_port:-8088}"
  assert_loopback_port frontend 8080 "$frontend_bind_port"
fi

curl_health() {
  local service="$1" host_port="$2" ca_file="$3"
  [[ -r "$ca_file" ]] || fail "$service TLS CA file is missing or unreadable: $ca_file"
  NO_PROXY='*' no_proxy='*' HTTPS_PROXY= HTTP_PROXY= ALL_PROXY= https_proxy= http_proxy= all_proxy= \
    curl --noproxy '*' --fail --silent --show-error --connect-timeout 5 --max-time 15 \
      --resolve "${service}:${host_port}:127.0.0.1" --cacert "$ca_file" \
      "https://${service}:${host_port}/health" >/dev/null \
    || fail "$service host HTTPS health check failed"
}

curl_health api "$api_bind_port" "$(resolve_path "$(env_value API_TLS_CA_FILE)")"
curl_health gateway "$gateway_bind_port" "$(resolve_path "$(env_value GATEWAY_TLS_CA_FILE)")"

if (( frontend_enabled )); then
  NO_PROXY='*' no_proxy='*' HTTPS_PROXY= HTTP_PROXY= ALL_PROXY= https_proxy= http_proxy= all_proxy= \
    curl --noproxy '*' --fail --silent --show-error --connect-timeout 5 --max-time 15 \
      "http://127.0.0.1:${frontend_bind_port}/" >/dev/null \
    || fail "frontend host HTTP health check failed"
fi

assert_egress_evidence() {
  local env_key="$1" label="$2" path
  path="$(resolve_path "$(env_value "$env_key")")"
  [[ -r "$path" ]] || fail "$label evidence file is missing"
  bash "$ROOT_DIR/scripts/validate-egress-evidence.sh" "$path" "$label" \
    || fail "$label evidence was rejected"
}

assert_egress_evidence P2_003_INGRESS_EGRESS_EVIDENCE_FILE 'P2-003 ingress'
assert_egress_evidence P2_003_FEISHU_EGRESS_EVIDENCE_FILE 'P2-003 Feishu egress'
assert_egress_evidence P2_003_RDP_EGRESS_EVIDENCE_FILE 'P2-003 RDP egress'
assert_egress_evidence P2_003_PROXMOX_EGRESS_EVIDENCE_FILE 'P2-003 Proxmox egress'

echo "RESULT: PASS"
echo "ACTION: validate"
