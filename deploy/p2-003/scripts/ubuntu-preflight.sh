#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

fail() { echo "RESULT: FAIL"; echo "REASON: $*"; exit 1; }
pass() { echo "RESULT: PASS"; echo "ACTION: preflight"; }

command -v docker >/dev/null 2>&1 || fail "docker is not installed"
docker compose version >/dev/null 2>&1 || fail "docker compose plugin is not installed"
command -v openssl >/dev/null 2>&1 || fail "openssl is not installed"
command -v sha256sum >/dev/null 2>&1 || fail "sha256sum is not installed"
[[ -f .env ]] || fail ".env is missing; copy .env.example and fill controlled paths"
[[ -f docker-compose.yml ]] || fail "docker-compose.yml is missing"

secret_paths=(
  APP_DB_PASSWORD_FILE APP_DB_ROOT_PASSWORD_FILE APP_GATEWAY_KEY_FILE
  APP_CONTROL_KEY_FILE APP_EVENT_KEY_FILE PROXMOX_API_TOKEN_FILE
  GATEWAY_EXTENSION_KEY_FILE
  API_TLS_KEY_FILE GATEWAY_TLS_KEY_FILE GATEWAY_DB_PASSWORD_FILE
  GATEWAY_DB_ROOT_PASSWORD_FILE GUAC_DB_PASSWORD_FILE GUAC_DB_ROOT_PASSWORD_FILE
  APP_FEISHU_APP_SECRET_FILE APP_FEISHU_BASE_APP_TOKEN_FILE
)
cert_paths=(API_TLS_CERT_FILE API_TLS_CA_FILE GATEWAY_TLS_CERT_FILE GATEWAY_TLS_CA_FILE PROXMOX_CA_CERT_HOST_PATH)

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

for key in "${secret_paths[@]}" "${cert_paths[@]}" GUACAMOLE_EXTENSION_JAR_HOST_PATH GUACAMOLE_CONNECTION_CATALOG_HOST_PATH; do
  value="$(env_value "$key")"
  [[ -n "$value" ]] || fail "$key is empty in .env"
  path="$(resolve_path "$value")"
  [[ -r "$path" ]] || fail "$key path is not readable"
done

catalog_path="$(resolve_path "$(env_value GUACAMOLE_CONNECTION_CATALOG_HOST_PATH)")"
catalog_mode="$(stat -c '%a' "$catalog_path")"
[[ "$catalog_mode" == 600 || "$catalog_mode" == 640 || "$catalog_mode" == 400 ]] \
  || fail "GUACAMOLE_CONNECTION_CATALOG_HOST_PATH permissions are too broad ($catalog_mode)"

jar_path="$(resolve_path "$(env_value GUACAMOLE_EXTENSION_JAR_HOST_PATH)")"
jar_sha="$(env_value GUACAMOLE_EXTENSION_JAR_SHA256)"
[[ -n "$jar_sha" && "$jar_sha" != REPLACE_WITH_CONTROLLED_SHA256 ]] || fail "GUACAMOLE_EXTENSION_JAR_SHA256 is not pinned"
actual_jar_sha="$(sha256sum "$jar_path" | awk '{print $1}')"
[[ "$actual_jar_sha" == "$jar_sha" ]] || fail "Guacamole extension JAR checksum mismatch"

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

docker compose config --quiet || fail "Compose configuration is invalid"

image_dir="${OFFLINE_IMAGE_DIR:-$ROOT_DIR/offline-images}"
manifest="$image_dir/MANIFEST.json"
manifest_sha="$image_dir/MANIFEST.sha256"
archives_sha="$image_dir/ARCHIVES.sha256"
source_commit_file="$image_dir/SOURCE-COMMIT.txt"
[[ -f "$manifest" && -f "$manifest_sha" && -f "$archives_sha" && -f "$source_commit_file" ]] \
  || fail "offline image Manifest/SHA/source provenance files are missing"
source_commit="$(tr -d '[:space:]' < "$source_commit_file")"
[[ "$source_commit" =~ ^[0-9a-fA-F]{40}$ ]] || fail "offline image source commit is not a full SHA"
source_commit_count="$(grep -o '"source_commit"[[:space:]]*:[[:space:]]*"[0-9a-fA-F]\{40\}"' "$manifest" | wc -l | tr -d '[:space:]')"
[[ "$source_commit_count" == 6 ]] || fail "Manifest must bind all six images to source commit"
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

# Fail closed on accidental secret injection and public control-plane exposure.
if grep -nE '^[[:space:]]+env_file:' docker-compose.yml >/dev/null; then
  fail "env_file is forbidden in P2-003D"
fi
if awk '/^  gateway:/{flag=1} /^  [a-zA-Z0-9_-]+:/{if ($1 != "gateway:") flag=0} flag' docker-compose.yml | grep -q 'guac-backend'; then
  fail "Gateway must not join guac-backend"
fi
gateway_networks="$(awk '/^  gateway:/{flag=1; next} /^  [a-zA-Z0-9_-]+:/{if (flag) exit} flag && /networks:/{print}' docker-compose.yml)"
grep -q 'gateway-db' <<<"$gateway_networks" || fail "Gateway must join gateway-db"
grep -q 'remote-ops-control' <<<"$gateway_networks" || fail "Gateway must join remote-ops-control"
grep -q 'guac-extension-control' <<<"$gateway_networks" || fail "Gateway must join guac-extension-control"
if grep -q 'rdp-egress' <<<"$gateway_networks"; then fail "Gateway must not join rdp-egress"; fi
extension_networks="$(awk '/^  guac-extension-control:/{flag=1; next} /^  [a-zA-Z0-9_-]+:/{if (flag) exit} flag' docker-compose.yml)"
grep -q 'internal: true' <<<"$extension_networks" || fail "extension control network must be internal"
if grep -nE '^[[:space:]]+-[[:space:]]*[^" ]*:3306:|^[[:space:]]+-[[:space:]]*[^" ]*:4822:' docker-compose.yml >/dev/null; then
  fail "database/guacd host port is forbidden"
fi

pass
