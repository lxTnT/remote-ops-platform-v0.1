#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=common.sh
source "${SCRIPT_DIR}/common.sh"

require_command docker
require_command install
require_command openssl
require_env_file
docker info >/dev/null 2>&1 || die 'Docker daemon is not accessible'
docker compose version >/dev/null 2>&1 || die 'Docker Compose plugin is unavailable'

install -d -m 0750 "${POC_DIR}/runtime/initdb"
install -d -m 0700 "${POC_DIR}/runtime/secrets"
install -d -m 0770 "${POC_DIR}/runtime/transfer"
schema_file="${POC_DIR}/runtime/initdb/001-guacamole.sql"

if [[ -e "${schema_file}" ]]; then
  die "schema already exists; refuse to overwrite: ${schema_file}"
fi

guacamole_version="$(awk -F= '$1 == "GUACAMOLE_VERSION" {print $2; exit}' "${POC_DIR}/.env")"
[[ "${guacamole_version}" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die 'invalid GUACAMOLE_VERSION'
mysql_version="$(awk -F= '$1 == "MYSQL_VERSION" {print $2; exit}' "${POC_DIR}/.env")"
[[ "${mysql_version}" =~ ^[0-9]+\.[0-9]+(\.[0-9]+)?$ ]] || die 'invalid MYSQL_VERSION'

info "preparing official Guacamole image ${guacamole_version}"
offline_mode="$(awk -F= '$1 == "OFFLINE_MODE" {print tolower($2); exit}' "${POC_DIR}/.env")"
if [[ "${offline_mode:-false}" == true ]]; then
  info 'offline mode enabled; checking imported images without contacting a registry'
  for image in \
    "guacamole/guacamole:${guacamole_version}" \
    "guacamole/guacd:${guacamole_version}" \
    "mysql:${mysql_version}"; do
    docker image inspect "${image}" >/dev/null 2>&1 || die "offline image is missing: ${image}"
  done
elif [[ "${offline_mode:-false}" == false ]]; then
  docker pull "guacamole/guacamole:${guacamole_version}"
  docker pull "guacamole/guacd:${guacamole_version}"
else
  die 'OFFLINE_MODE must be true or false'
fi

for secret_name in mysql_password mysql_root_password; do
  secret_file="${POC_DIR}/runtime/secrets/${secret_name}"
  if [[ ! -e "${secret_file}" ]]; then
    umask 077
    # File-backed Guacamole properties preserve file contents exactly, while
    # shell command substitution used by the MySQL entrypoint strips trailing
    # newlines. Write the 64 hex characters without a line terminator so both
    # consumers receive identical credentials.
    printf '%s' "$(openssl rand -hex 32)" >"${secret_file}"
  fi
  [[ -s "${secret_file}" ]] || die "secret file is empty: ${secret_name}"
  [[ "$(stat -c '%s' "${secret_file}")" == 64 ]] || die "secret file has unexpected length: ${secret_name}"
  chmod 0600 "${secret_file}"
done

# Compose file-backed secrets retain their source-file permissions. Allow the
# non-root Guacamole process to read only its database password through the
# image's actual group ID; keep the MySQL root password root-only.
guacamole_gid="$(docker run --rm --entrypoint sh "guacamole/guacamole:${guacamole_version}" -c 'id -g')"
[[ "${guacamole_gid}" =~ ^[0-9]+$ ]] || die 'cannot determine Guacamole group ID'
chown root:"${guacamole_gid}" "${POC_DIR}/runtime/secrets/mysql_password"
chmod 0640 "${POC_DIR}/runtime/secrets/mysql_password"

# Match the bind-mounted transfer directory to the default account in the
# official guacd image without assuming a user name or numeric UID/GID.
guacd_identity="$(docker run --rm --entrypoint sh "guacamole/guacd:${guacamole_version}" \
  -c 'printf "%s:%s" "$(id -u)" "$(id -g)"')"
[[ "${guacd_identity}" =~ ^[0-9]+:[0-9]+$ ]] || die 'cannot determine guacd UID/GID'
docker run --rm --user 0:0 \
  -e TARGET_OWNER="${guacd_identity}" \
  -v "${POC_DIR}/runtime/transfer:/transfer" \
  --entrypoint sh "guacamole/guacd:${guacamole_version}" \
  -c 'chown "$TARGET_OWNER" /transfer; chmod 0770 /transfer'

docker run --rm "guacamole/guacamole:${guacamole_version}" \
  /opt/guacamole/bin/initdb.sh --mysql >"${schema_file}"
[[ -s "${schema_file}" ]] || die 'generated database schema is empty'

# The official MySQL entrypoint switches away from root before listing and
# reading /docker-entrypoint-initdb.d. Grant read-only group access to the
# image's actual mysql GID without making the schema world-readable.
mysql_gid="$(docker run --rm --entrypoint sh "mysql:${mysql_version}" -c 'id -g mysql')"
[[ "${mysql_gid}" =~ ^[0-9]+$ ]] || die 'cannot determine MySQL group ID'
chown root:"${mysql_gid}" "${POC_DIR}/runtime/initdb" "${schema_file}"
chmod 0750 "${POC_DIR}/runtime/initdb"
chmod 0640 "${schema_file}"

compose config --quiet
info 'runtime directories and database schema are ready'
