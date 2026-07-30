#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=common.sh
source "${SCRIPT_DIR}/common.sh"

require_command docker
require_command curl
require_env_file
[[ -s "${POC_DIR}/runtime/initdb/001-guacamole.sql" ]] || die 'run scripts/prepare.sh first'

compose config --quiet
offline_mode="$(awk -F= '$1 == "OFFLINE_MODE" {print tolower($2); exit}' "${POC_DIR}/.env")"
if [[ "${offline_mode:-false}" == true ]]; then
  info 'offline mode enabled; skipping registry pull'
elif [[ "${offline_mode:-false}" == false ]]; then
  compose pull
else
  die 'OFFLINE_MODE must be true or false'
fi
compose up -d

port="$(awk -F= '$1 == "GUAC_PORT" {print $2; exit}' "${POC_DIR}/.env")"
[[ "${port}" =~ ^[0-9]+$ ]] || die 'invalid GUAC_PORT'

for attempt in $(seq 1 60); do
  if curl --fail --silent --show-error --max-time 3 \
    "http://127.0.0.1:${port}/guacamole/" >/dev/null; then
    info 'Guacamole login endpoint is healthy on loopback'
    exit 0
  fi
  sleep 2
done

compose ps
die 'Guacamole did not become healthy within 120 seconds; inspect docker compose logs locally'
