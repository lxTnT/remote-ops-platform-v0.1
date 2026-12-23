#!/usr/bin/env bash
set -euo pipefail

layout_bootstrap_script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
layout_bootstrap_python=/usr/bin/python3
if [[ ! -x "$layout_bootstrap_python" ]]; then layout_bootstrap_python=/usr/local/bin/python3; fi
if [[ ! -x "$layout_bootstrap_python" ]]; then echo 'RUNTIME_LAYOUT_ERROR=BOOTSTRAP_UNAVAILABLE' >&2; exit 1; fi
"$layout_bootstrap_python" -I -B - "$layout_bootstrap_script_dir" <<'PY'
import hashlib
import os
import re
import stat
import sys
from pathlib import Path

def fail(code):
    print(f"RUNTIME_LAYOUT_ERROR={code}", file=sys.stderr)
    raise SystemExit(1)

scripts = Path(sys.argv[1])
runtime = scripts.parent
legacy = runtime.name == "p2-003" and runtime.parent.name == "deploy"
package = runtime.parent.parent if legacy else runtime
common_rel = "deploy/p2-003/scripts/layout_common.sh" if legacy else "scripts/layout_common.sh"
helper_rel = "deploy/p2-003/scripts/runtime-layout.py" if legacy else "scripts/runtime-layout.py"
expected_scripts = package / "deploy/p2-003/scripts" if legacy else package / "scripts"
if scripts != expected_scripts:
    fail("LAYOUT_PARENT_INVALID")

def directory(path):
    try:
        info = path.lstat()
    except OSError:
        fail("HELPER_TRUST_INVALID")
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
        fail("HELPER_TRUST_INVALID")
    if os.name == "posix" and info.st_uid != 0:
        fail("HELPER_OWNER_INVALID")
    if stat.S_IMODE(info.st_mode) & 0o022:
        fail("HELPER_PERMISSIONS_INVALID")

def regular(path, executable=False):
    try:
        info = path.lstat()
    except OSError:
        fail("HELPER_TRUST_INVALID")
    if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_nlink != 1:
        fail("HELPER_TRUST_INVALID")
    if os.name == "posix" and info.st_uid != 0:
        fail("HELPER_OWNER_INVALID")
    mode = stat.S_IMODE(info.st_mode)
    if executable and mode != 0o755 or not executable and mode & 0o022:
        fail("HELPER_PERMISSIONS_INVALID")

directory(package)
if legacy:
    directory(package / "deploy")
    directory(runtime)
directory(scripts)
manifest = package / "MANIFEST-SHA256.txt"
common = package / common_rel
helper = package / helper_rel
regular(manifest)
regular(common, executable=True)
regular(helper, executable=True)
try:
    text = manifest.read_bytes().decode("ascii")
except (OSError, UnicodeDecodeError):
    fail("MANIFEST_INVALID")
if "\r" in text:
    fail("MANIFEST_INVALID")
entries = {}
for line in text.splitlines():
    if not line:
        continue
    match = re.fullmatch(r"([0-9a-f]{64})  ([^/].*)", line)
    if match is None:
        fail("MANIFEST_INVALID")
    digest, relative = match.groups()
    parts = relative.split("/")
    if relative in entries or relative == "MANIFEST-SHA256.txt" or any(part in {"", ".", ".."} for part in parts):
        fail("MANIFEST_INVALID")
    entries[relative] = digest
for relative, path in ((common_rel, common), (helper_rel, helper)):
    expected = entries.get(relative)
    if expected is None:
        fail("MANIFEST_HASH_MISMATCH")
    try:
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        fail("HELPER_TRUST_INVALID")
    if actual != expected:
        fail("MANIFEST_HASH_MISMATCH")
PY
SCRIPT_DIR="$layout_bootstrap_script_dir"
source "$SCRIPT_DIR/layout_common.sh"
ROOT_DIR="$LAYOUT_RUNTIME_ROOT"
cd "$ROOT_DIR"

fail() { echo "RESULT: FAIL"; echo "REASON: $*"; exit 1; }
pass() { echo "RESULT: PASS"; echo "ACTION: preflight"; }

[[ -f .env ]] || fail ".env is missing; copy .env.example and fill controlled paths"
[[ -f docker-compose.yml ]] || fail "docker-compose.yml is missing"

env_value() {
  layout_env_value "$1"
}

# The host check is deliberately supplied with both primary DB URLs and the
# immutable package provenance.  It performs the live Alembic/schema/blocker
# reads before any Compose action; a missing controlled input fails closed.
run_fe012_21_host_preflight() {
  local role database_url image_revision provenance capabilities backend_url gateway_url
  image_revision="$(env_value FE012_21_IMAGE_REVISION)"
  provenance="$(env_value FE012_21_PACKAGE_PROVENANCE_FILE)"
  backend_url="$(env_value FE012_21_HOST_BACKEND_DATABASE_URL)"
  gateway_url="$(env_value FE012_21_HOST_GATEWAY_DATABASE_URL)"
  capabilities="$(env_value FE012_21_EVENT_CAPABILITIES)"
  capabilities="${capabilities:-v1,receipt,manual_hold}"
  [[ -n "$image_revision" ]] || fail "FE012_21_IMAGE_REVISION is missing"
  [[ -r "$provenance" ]] || fail "FE012_21_PACKAGE_PROVENANCE_FILE is missing"
  [[ -n "$backend_url" ]] || fail "FE012_21_HOST_BACKEND_DATABASE_URL is missing"
  [[ -n "$gateway_url" ]] || fail "FE012_21_HOST_GATEWAY_DATABASE_URL is missing"
  for role in backend gateway; do
    if [[ "$role" == backend ]]; then
      database_url="$backend_url"
    else
      database_url="$gateway_url"
    fi
    EVENT_CONTRACT_VERSION=v1 \
      FE012_21_EVENT_CONTRACT_VERSION=v1 \
      FE012_21_EVENT_CAPABILITIES="$capabilities" \
      FE012_21_IMAGE_REVISION="$image_revision" \
      FE012_21_PACKAGE_PROVENANCE_FILE="$provenance" \
      FE012_21_HOST_ROLE="$role" \
      FE012_21_HOST_DATABASE_URL="$database_url" \
      bash "$ROOT_DIR/scripts/fe012-21-contract-preflight.sh" SERVICE --host-preflight \
      || fail "FE012-21 host schema preflight failed for $role"
  done
}

run_fe012_21_host_preflight

command -v docker >/dev/null 2>&1 || fail "docker is not installed"
docker compose version >/dev/null 2>&1 || fail "docker compose plugin is not installed"
command -v openssl >/dev/null 2>&1 || fail "openssl is not installed"
command -v sha256sum >/dev/null 2>&1 || fail "sha256sum is not installed"
command -v curl >/dev/null 2>&1 || fail "curl is not installed"
command -v ss >/dev/null 2>&1 || fail "ss is not installed"
command -v python3 >/dev/null 2>&1 || fail "python3 is not installed"
command -v realpath >/dev/null 2>&1 || fail "realpath is not installed"
command -v nginx >/dev/null 2>&1 || fail "nginx is not installed"
python3 "$ROOT_DIR/scripts/validate-browser-origin.py" "$ROOT_DIR/.env" \
  || fail "browser-origin configuration contract is invalid"

secret_paths=(
  APP_DB_PASSWORD_FILE APP_DB_ROOT_PASSWORD_FILE APP_GATEWAY_KEY_FILE
  APP_CONTROL_KEY_FILE APP_EVENT_KEY_FILE PROXMOX_API_TOKEN_FILE
  GATEWAY_EXTENSION_KEY_FILE
  API_TLS_KEY_FILE GATEWAY_TLS_KEY_FILE GATEWAY_DB_PASSWORD_FILE
  GATEWAY_DB_ROOT_PASSWORD_FILE GUAC_DB_PASSWORD_FILE GUAC_DB_ROOT_PASSWORD_FILE
  APP_FEISHU_APP_SECRET_FILE APP_FEISHU_BASE_APP_TOKEN_FILE
)
cert_paths=(API_TLS_CERT_FILE API_TLS_CA_FILE GATEWAY_TLS_CERT_FILE GATEWAY_TLS_CA_FILE PROXMOX_CA_CERT_HOST_PATH)

ldap_enabled="$(env_value APP_LDAP_ENABLED)"
case "$ldap_enabled" in
  ''|false) ;;
  true)
    python3 - "$ROOT_DIR" <<'LDAP_CONFIG_PY' || fail "LDAP_CONFIGURATION_INVALID"
import sys
from pathlib import Path
root=Path(sys.argv[1])
sys.path.insert(0,str(root/'scripts'))
try:
    from runtime_release.config import parse_env, validate_ldap_configuration
    values=parse_env((root/'.env').read_text(encoding='utf-8'),schema=None,allow_unknown=True)
    validate_ldap_configuration(values,check_files=True)
except Exception:
    print('LDAP_CONFIGURATION_INVALID',file=sys.stderr)
    raise SystemExit(1)
LDAP_CONFIG_PY
    ;;
  *) fail "LDAP_CONFIGURATION_INVALID" ;;
esac

# The API provider builds read-only status paths beneath this canonical JSON
# root.  Reject a host-only URL before Compose starts so a typo cannot silently
# downgrade the configured Proxmox integration to a provider-unavailable state.
proxmox_api_base_url="$(env_value APP_PROXMOX_API_BASE_URL)"
[[ -n "$proxmox_api_base_url" ]] || fail "APP_PROXMOX_API_BASE_URL is empty in .env"
if ! python3 - "$proxmox_api_base_url" <<'PY'
import sys
from urllib.parse import urlsplit

raw = sys.argv[1].strip()
parsed = urlsplit(raw)
if (
    parsed.scheme.lower() != "https"
    or not parsed.netloc
    or parsed.path.rstrip("/") != "/api2/json"
    or parsed.username
    or parsed.password
    or parsed.query
    or parsed.fragment
    or "?" in raw
    or "#" in raw
):
    raise SystemExit(1)
PY
then
  fail "APP_PROXMOX_API_BASE_URL must be an HTTPS /api2/json root"
fi

for egress_evidence_key in P2_003_INGRESS_EGRESS_EVIDENCE_FILE P2_003_FEISHU_EGRESS_EVIDENCE_FILE P2_003_RDP_EGRESS_EVIDENCE_FILE P2_003_PROXMOX_EGRESS_EVIDENCE_FILE; do
  [[ -n "$(env_value "$egress_evidence_key")" ]] || fail "$egress_evidence_key is empty in .env"
done

resolve_path() {
  local value="$1"
  if [[ "$value" = /* ]]; then printf '%s' "$value"; else printf '%s/%s' "$ROOT_DIR" "$value"; fi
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

for key in "${secret_paths[@]}" "${cert_paths[@]}" GUACAMOLE_ENTRYPOINT_HOST_PATH GUACAMOLE_EXTENSION_JAR_HOST_PATH GUACAMOLE_CONNECTION_CATALOG_HOST_PATH; do
  value="$(env_value "$key")"
  [[ -n "$value" ]] || fail "$key is empty in .env"
  path="$(resolve_path "$value")"
  [[ -r "$path" ]] || fail "$key path is not readable"
done

guacamole_entrypoint_path="$(resolve_path "$(env_value GUACAMOLE_ENTRYPOINT_HOST_PATH)")"
[[ -r "$guacamole_entrypoint_path" ]] || fail "GUACAMOLE_ENTRYPOINT_HOST_PATH is not readable"
grep -q '^#!/usr/bin/env bash$' "$guacamole_entrypoint_path" \
  || fail "GUACAMOLE_ENTRYPOINT_HOST_PATH is not the controlled Bash wrapper"

catalog_path="$(resolve_path "$(env_value GUACAMOLE_CONNECTION_CATALOG_HOST_PATH)")"
catalog_mode="$(stat -c '%a' "$catalog_path")"
[[ "$catalog_mode" == 600 || "$catalog_mode" == 640 || "$catalog_mode" == 400 ]] \
  || fail "GUACAMOLE_CONNECTION_CATALOG_HOST_PATH permissions are too broad ($catalog_mode)"

asset_project="$(env_value COMPOSE_PROJECT_NAME)"
[[ "$asset_project" =~ ^[a-z0-9][a-z0-9_-]{0,62}$ ]] || fail "ASSET_PROJECT_INVALID"
bash "$ROOT_DIR/scripts/remoteops" asset-store verify --project "$asset_project" \
  --catalog "$catalog_path" >/dev/null || fail "ASSET_STORE_UNVERIFIED"

jar_sha="$(env_value GUACAMOLE_EXTENSION_JAR_SHA256)"
[[ -n "$jar_sha" && "$jar_sha" != REPLACE_WITH_CONTROLLED_SHA256 ]] || fail "GUACAMOLE_EXTENSION_JAR_SHA256 is not pinned"
bash "$ROOT_DIR/scripts/validate-extension-jar.sh" \
  || fail "current package Guacamole extension JAR validation failed"

for key in "${secret_paths[@]}" API_TLS_KEY_FILE GATEWAY_TLS_KEY_FILE; do
  path="$(resolve_path "$(env_value "$key")")"
  mode="$(stat -c '%a' "$path")"
  [[ "$mode" == 600 || "$mode" == 640 || "$mode" == 400 ]] || fail "$key permissions are too broad ($mode)"
done

declare -A direction_secret_digests=()
for key in APP_GATEWAY_KEY_FILE APP_CONTROL_KEY_FILE APP_EVENT_KEY_FILE GATEWAY_EXTENSION_KEY_FILE; do
  secret_path="$(resolve_path "$(env_value "$key")")"
  secret_value="$(tr -d '\r\n' < "$secret_path")"
  [[ "${#secret_value}" -ge 16 ]] || fail "$key is shorter than 16 characters"
  secret_digest="$(printf '%s' "$secret_value" | sha256sum | awk '{print $1}')"
  [[ -z "${direction_secret_digests[$secret_digest]:-}" ]] || fail "direction secrets are not distinct"
  direction_secret_digests[$secret_digest]="$key"
done

verify_cert() {
  local cert_key="$1" ca_key="$2" dns_name="$3" cert_path ca_path san
  cert_path="$(resolve_path "$(env_value "$cert_key")")"
  ca_path="$(resolve_path "$(env_value "$ca_key")")"
  openssl x509 -in "$cert_path" -noout -checkend 0 >/dev/null \
    || fail "$cert_key is expired or invalid"
  openssl verify -CAfile "$ca_path" "$cert_path" >/dev/null \
    || fail "$cert_key is not verified by $ca_key"
  san="$(openssl x509 -in "$cert_path" -noout -ext subjectAltName 2>/dev/null || true)"
  grep -q "DNS:${dns_name}" <<<"$san" \
    || fail "$cert_key SAN does not contain DNS:${dns_name}"
}

# Internal service DNS names are used by the fixed HTTPS URLs in Compose.
verify_cert API_TLS_CERT_FILE API_TLS_CA_FILE api
verify_cert GATEWAY_TLS_CERT_FILE GATEWAY_TLS_CA_FILE gateway

COMPOSE=(docker compose --project-directory "$ROOT_DIR" --env-file "$ROOT_DIR/.env" -f "$ROOT_DIR/docker-compose.yml")
"${COMPOSE[@]}" config --quiet || fail "Compose configuration is invalid"
compose_config="$("${COMPOSE[@]}" config)" || fail "Compose configuration cannot be rendered"

image_dir="${OFFLINE_IMAGE_DIR:-$LAYOUT_IMAGE_DIR}"
manifest="$image_dir/MANIFEST.json"
manifest_sha="$image_dir/MANIFEST.sha256"
archives_sha="$image_dir/ARCHIVES.sha256"
source_commit_file="$image_dir/SOURCE-COMMIT.txt"
[[ -f "$manifest" && -f "$manifest_sha" && -f "$archives_sha" && -f "$source_commit_file" ]] \
  || fail "offline image Manifest/SHA/source provenance files are missing"
source_commit="$(tr -d '[:space:]' < "$source_commit_file")"
[[ "$source_commit" =~ ^[0-9a-fA-F]{40}$ ]] || fail "offline image source commit is not a full SHA"
frontend_enabled=0
if grep -q '"image"[[:space:]]*:[[:space:]]*"remote-ops/frontend:' "$manifest"; then
  frontend_enabled=1
  expected_image_count=8
else
  expected_image_count=6
fi
source_commit_count="$(grep -o '"source_commit"[[:space:]]*:[[:space:]]*"[0-9a-fA-F]\{40\}"' "$manifest" | wc -l | tr -d '[:space:]')"
[[ "$source_commit_count" == "$expected_image_count" ]] || fail "Manifest must bind all $expected_image_count images to source commit"
grep -q "\"source_commit\"[[:space:]]*:[[:space:]]*\"$source_commit\"" "$manifest" \
  || fail "Manifest source commit does not match SOURCE-COMMIT.txt"
expected_manifest_sha="$(awk 'NF {print $1; exit}' "$manifest_sha")"
actual_manifest_sha="$(sha256sum "$manifest" | awk '{print $1}')"
[[ "$expected_manifest_sha" == "$actual_manifest_sha" ]] \
  || fail "offline image Manifest SHA-256 mismatch"
(cd "$image_dir" && sha256sum -c ARCHIVES.sha256 >/dev/null) \
  || fail "offline image archive SHA-256 mismatch"
mapfile -t declared_archives < <(sed -n 's/.*"archive"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$manifest" | sort)
mapfile -t actual_archives < <(find "$image_dir" -maxdepth 1 -type f -name '*.tar' -printf '%f\n' | sort)
[[ "${declared_archives[*]}" == "${actual_archives[*]}" ]] \
  || fail "offline image archives do not match Manifest"
bash "$ROOT_DIR/scripts/validate-image-provenance.sh" manifest "$manifest" "$source_commit" \
  || fail "offline image provenance contract was rejected"
if (( frontend_enabled )); then
  image_contract_args=("$manifest" "$(env_value API_IMAGE)" "$(env_value GATEWAY_IMAGE)" "$(env_value FRONTEND_IMAGE)" 1)
else
  image_contract_args=("$manifest" "$(env_value API_IMAGE)" "$(env_value GATEWAY_IMAGE)" '' 0)
fi
if ! python3 - "${image_contract_args[@]}" <<'PY'
import json
import re
import sys

manifest_path, api_image, gateway_image, frontend_image, frontend_required = sys.argv[1:]
api_match = re.fullmatch(r"remote-ops/api:([A-Za-z0-9][A-Za-z0-9._-]{0,127})", api_image)
frontend_match = re.fullmatch(r"remote-ops/frontend:([A-Za-z0-9][A-Za-z0-9._-]{0,127})", frontend_image)
if api_match is None or gateway_image != f"remote-ops/gateway:{api_match.group(1)}":
    raise SystemExit(1)
if frontend_required == "1" and (frontend_match is None or frontend_image != f"remote-ops/frontend:{api_match.group(1)}"):
    raise SystemExit(1)
with open(manifest_path, encoding="utf-8") as handle:
    entries = json.load(handle)
images = [entry.get("image") for entry in entries]
if images.count(api_image) != 1 or images.count(gateway_image) != 1:
    raise SystemExit(1)
if frontend_required == "1" and images.count(frontend_image) != 1:
    raise SystemExit(1)
PY
then
  if (( frontend_enabled )); then
    fail "API_IMAGE, GATEWAY_IMAGE and FRONTEND_IMAGE must match the frozen offline image Manifest"
  else
    fail "API_IMAGE and GATEWAY_IMAGE must match the frozen offline image Manifest"
  fi
fi
echo "CHECK: runtime-image-references-match-manifest"

# Fail closed on accidental secret injection and public control-plane exposure.
if grep -nE '^[[:space:]]+env_file:' docker-compose.yml >/dev/null; then
  fail "env_file is forbidden in P2-003D"
fi
if awk '/^  gateway:/{flag=1} /^  [a-zA-Z0-9_-]+:/{if ($1 != "gateway:") flag=0} flag' docker-compose.yml | grep -q 'guac-backend'; then
  fail "Gateway must not join guac-backend"
fi
service_block() {
  local service="$1"
  awk -v service="$service" '
    $0 == "  " service ":" { flag=1; print; next }
    flag && $0 ~ /^  [A-Za-z0-9_.-]+:/ { exit }
    flag { print }
  ' <<<"$compose_config"
}

network_block() {
  local network="$1"
  awk -v network="$network" '
    $0 == "  " network ":" { flag=1; print; next }
    flag && $0 ~ /^  [A-Za-z0-9_.-]+:/ { exit }
    flag { print }
  ' <<<"$compose_config"
}

has_service_network() {
  local network="$1" block="$2"
  grep -Eq "^[[:space:]]*(-[[:space:]]*)?${network}([[:space:]]*:[[:space:]]*(null|\{\})?[[:space:]]*)?$" <<<"$block"
}

gateway_networks="$(service_block gateway)"
has_service_network gateway-db "$gateway_networks" || fail "Gateway must join gateway-db"
has_service_network remote-ops-control "$gateway_networks" || fail "Gateway must join remote-ops-control"
has_service_network guac-extension-control "$gateway_networks" || fail "Gateway must join guac-extension-control"
has_service_network gateway-ingress "$gateway_networks" || fail "Gateway must join gateway-ingress"
if has_service_network guac-backend "$gateway_networks" || has_service_network rdp-egress "$gateway_networks" || has_service_network operator-ingress "$gateway_networks"; then fail "Gateway must not join Guacamole/operator networks"; fi
api_networks="$(service_block api)"
has_service_network app-db "$api_networks" || fail "API must join app-db"
has_service_network remote-ops-control "$api_networks" || fail "API must join remote-ops-control"
has_service_network api-ingress "$api_networks" || fail "API must join api-ingress"
has_service_network proxmox-egress "$api_networks" || fail "API must join proxmox-egress"
if has_service_network guac-backend "$api_networks" || has_service_network rdp-egress "$api_networks" || has_service_network feishu-egress "$api_networks" || has_service_network operator-ingress "$api_networks"; then fail "API must not join Guacamole/operator/Feishu/RDP networks"; fi
if (( frontend_enabled )); then
  frontend_networks="$(service_block frontend)"
  has_service_network frontend-ingress "$frontend_networks" || fail "Frontend must join frontend-ingress"
  if has_service_network app-db "$frontend_networks" || has_service_network gateway-db "$frontend_networks" || has_service_network remote-ops-control "$frontend_networks" || has_service_network api-ingress "$frontend_networks" || has_service_network gateway-ingress "$frontend_networks" || has_service_network operator-ingress "$frontend_networks" || has_service_network feishu-egress "$frontend_networks" || has_service_network rdp-egress "$frontend_networks" || has_service_network proxmox-egress "$frontend_networks"; then fail "Frontend has an out-of-scope network"; fi
fi
api_gateway_priority() {
  local network="$1" expected="$2" actual
  actual="$(awk -v target="$network" '
    $0 ~ "^      " target ":[[:space:]]*$" {inside=1; next}
    $0 ~ "^      " target ":[[:space:]]*([{][}]|null)[[:space:]]*$" {
      print "__DEFAULT_ZERO__"
      exit
    }
    inside && $0 ~ /^      [A-Za-z0-9_.-]+:/ {exit}
    inside && $0 ~ /^        gw_priority:/ {sub(/^        gw_priority:[[:space:]]*/, ""); print; exit}
  ' <<<"$api_networks" | tr -d '\r')"
  if [[ "$actual" == "__DEFAULT_ZERO__" && "$expected" == "0" ]]; then
    return
  fi
  [[ "$actual" == "$expected" ]] || fail "API $network gw_priority must be $expected, got ${actual:-unset}"
}
api_gateway_priority app-db 0
api_gateway_priority remote-ops-control 0
api_gateway_priority api-ingress 0
api_gateway_priority proxmox-egress 100
sync_worker_networks="$(service_block sync-worker)"
has_service_network app-db "$sync_worker_networks" || fail "sync-worker must join app-db"
has_service_network feishu-egress "$sync_worker_networks" || fail "sync-worker must join feishu-egress"
if has_service_network remote-ops-control "$sync_worker_networks" || has_service_network rdp-egress "$sync_worker_networks" || has_service_network guac-backend "$sync_worker_networks"; then fail "sync-worker has an out-of-scope network"; fi
revoke_worker_networks="$(service_block revoke-worker)"
has_service_network app-db "$revoke_worker_networks" || fail "revoke-worker must join app-db"
has_service_network remote-ops-control "$revoke_worker_networks" || fail "revoke-worker must join remote-ops-control"
has_service_network proxmox-egress "$revoke_worker_networks" || fail "revoke-worker must join proxmox-egress"
if has_service_network api-ingress "$revoke_worker_networks" || has_service_network gateway-ingress "$revoke_worker_networks" || has_service_network operator-ingress "$revoke_worker_networks" || has_service_network guac-backend "$revoke_worker_networks" || has_service_network rdp-egress "$revoke_worker_networks" || has_service_network feishu-egress "$revoke_worker_networks"; then fail "revoke-worker has an out-of-scope network"; fi
for required_secret in app_db_password app_gateway_key gateway_tls_ca proxmox_api_token proxmox_ca_bundle.crt; do
  grep -Eq "^[[:space:]]*(-[[:space:]]*)?${required_secret}([[:space:]]*:|[[:space:]]*$)|^[[:space:]]*-[[:space:]]*source:[[:space:]]*${required_secret}[[:space:]]*$" <<<"$revoke_worker_networks" \
    || fail "revoke-worker is missing required Secret: $required_secret"
done
for forbidden_secret in app_control_key app_event_key extension_key api_tls_ca api_tls_cert api_tls_key guac_db_password guac_db_root_password feishu_app_secret feishu_base_app_token; do
  if grep -Eq "^[[:space:]]*(-[[:space:]]*)?${forbidden_secret}([[:space:]]*:|[[:space:]]*$)|^[[:space:]]*-[[:space:]]*source:[[:space:]]*${forbidden_secret}[[:space:]]*$" <<<"$revoke_worker_networks"; then
    fail "revoke-worker receives forbidden Secret: $forbidden_secret"
  fi
done
worker_gateway_priority() {
  local network="$1" expected="$2" actual
  actual="$(awk -v target="$network" '
    $0 ~ "^      " target ":[[:space:]]*$" {inside=1; next}
    $0 ~ "^      " target ":[[:space:]]*([{][}]|null)[[:space:]]*$" {
      print "__DEFAULT_ZERO__"
      exit
    }
    inside && $0 ~ /^      [A-Za-z0-9_.-]+:/ {exit}
    inside && $0 ~ /^        gw_priority:/ {sub(/^        gw_priority:[[:space:]]*/, ""); print; exit}
  ' <<<"$revoke_worker_networks" | tr -d '\r')"
  if [[ "$actual" == "__DEFAULT_ZERO__" && "$expected" == "0" ]]; then
    return
  fi
  [[ "$actual" == "$expected" ]] || fail "revoke-worker $network gw_priority must be $expected, got ${actual:-unset}"
}
worker_gateway_priority app-db 0
worker_gateway_priority remote-ops-control 0
worker_gateway_priority proxmox-egress 100
guacamole_networks="$(service_block guacamole)"
has_service_network guac-backend "$guacamole_networks" || fail "Guacamole must join guac-backend"
has_service_network operator-ingress "$guacamole_networks" || fail "Guacamole must join operator-ingress"
has_service_network guac-extension-control "$guacamole_networks" || fail "Guacamole must join guac-extension-control"
if has_service_network api-ingress "$guacamole_networks" || has_service_network gateway-ingress "$guacamole_networks" || has_service_network rdp-egress "$guacamole_networks" || has_service_network feishu-egress "$guacamole_networks"; then fail "Guacamole must not join API/Gateway/RDP/Feishu networks"; fi
gateway_migrate_block="$(service_block gateway-migrate)"
has_service_network gateway-db "$gateway_migrate_block" || fail "gateway-migrate must join gateway-db"
grep -Eq '^[[:space:]]+gateway-db:[[:space:]]*$' <<<"$gateway_migrate_block" \
  || fail "gateway-migrate must depend on gateway-db"
grep -Eq '^[[:space:]]+condition:[[:space:]]*service_healthy[[:space:]]*$' <<<"$gateway_migrate_block" \
  || fail "gateway-migrate must wait for healthy gateway-db"
for secret in gateway_db_password gateway_key control_key event_key; do
  grep -Eq "^[[:space:]]*(-[[:space:]]*)?${secret}([[:space:]]*:|[[:space:]]*$)|^[[:space:]]*-[[:space:]]*source:[[:space:]]*${secret}[[:space:]]*$" <<<"$gateway_migrate_block" \
    || fail "gateway-migrate is missing required Secret: $secret"
done
for forbidden_secret in remote-ops-control extension_key api_tls_ca gateway_tls_ca api_tls_cert api_tls_key proxmox_api_token proxmox_ca_bundle.crt guac_db_password guac_db_root_password feishu_app_secret feishu_base_app_token; do
  if grep -Eq "^[[:space:]]*(-[[:space:]]*)?${forbidden_secret}([[:space:]]*:|[[:space:]]*$)|^[[:space:]]*-[[:space:]]*source:[[:space:]]*${forbidden_secret}[[:space:]]*$" <<<"$gateway_migrate_block"; then
    fail "gateway-migrate receives forbidden Secret: $forbidden_secret"
  fi
done
schema_block="$(service_block guac-schema)"
grep -Eq "^[[:space:]]+user:[[:space:]]*['\"]?0:0['\"]?[[:space:]]*$" <<<"$schema_block" \
  || fail "guac-schema must run as root for deterministic initialization"
grep -Eq '^[[:space:]]+network_mode:[[:space:]]*none[[:space:]]*$' <<<"$schema_block" \
  || fail "guac-schema must use network_mode: none"
if grep -Eq '^[[:space:]]+networks:' <<<"$schema_block"; then
  fail "guac-schema must not declare a Docker network"
fi
# Use the same project/env/profile argv for one JSON network rendering. Strip
# all service environment, mounts and Secrets before passing the projection to
# the trusted policy helper. Managed networks need not exist before installation.
network_config="$("${COMPOSE[@]}" config --format json 2>/dev/null | python3 -c '
import json, sys
try:
    c = json.load(sys.stdin)
    base = "/var/lib/remote-ops/asset-configs/"
    root = base + sys.argv[1]
    expected = {"/run/remote-ops/assets": root + "/records",
                "/run/secrets/remote_ops_asset_key": root + "/key"}
    fixed_targets = set(expected)
    for role, service in c["services"].items():
        for mount in service.get("volumes", []):
            target, source = mount.get("target"), mount.get("source", "")
            if target in fixed_targets or source.startswith(base) or source == base.rstrip("/"):
                if (role != "guacamole" or mount.get("type") != "bind"
                        or mount.get("read_only") is not True or expected.pop(target, None) != source):
                    raise ValueError("ASSET_MOUNTS_INVALID")
    if expected:
        raise ValueError("ASSET_MOUNTS_MISSING")
    p = {"networks": c["networks"], "services": {
        n: {"networks": s.get("networks", {})} for n, s in c["services"].items()}}
    print(json.dumps(p, separators=(",", ":")))
except Exception:
    print("NETWORK_PREFLIGHT=FAIL REASON=NETWORK_COMPOSE_INVALID", file=sys.stderr)
    sys.exit(1)
' "$asset_project")" || fail "NETWORK_COMPOSE_INVALID"
printf '%s' "$network_config" | python3 "$ROOT_DIR/scripts/validate-network-policy.py" "$frontend_enabled" \
  || fail "NETWORK_POLICY_REJECTED"
if grep -nE '^[[:space:]]+-[[:space:]]*[^" ]*:3306:|^[[:space:]]+-[[:space:]]*[^" ]*:4822:' docker-compose.yml >/dev/null; then
  fail "database/guacd host port is forbidden"
fi

pass
