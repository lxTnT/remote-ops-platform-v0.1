#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=common.sh
source "${SCRIPT_DIR}/common.sh"

require_command docker
require_command curl
require_env_file

failures=0
pass() { printf 'PASS: %s\n' "$*"; }
fail() { printf 'FAIL: %s\n' "$*" >&2; failures=$((failures + 1)); }

for service in mysql guacd guacamole; do
  container_id="$(compose ps -q "${service}")"
  if [[ -n "${container_id}" ]] && [[ "$(docker inspect -f '{{.State.Running}}' "${container_id}")" == true ]]; then
    pass "service running: ${service}"
  else
    fail "service not running: ${service}"
  fi
done

published="$(compose port guacamole 8080 2>/dev/null || true)"
if [[ "${published}" == 127.0.0.1:* ]]; then
  pass 'Guacamole is published on IPv4 loopback only'
else
  fail 'Guacamole is not restricted to IPv4 loopback'
fi

guacd_ports="$(docker port "$(compose ps -q guacd)" 2>/dev/null || true)"
[[ -z "${guacd_ports}" ]] && pass 'guacd has no published host ports' || fail 'guacd unexpectedly publishes a host port'

mysql_ports="$(docker port "$(compose ps -q mysql)" 2>/dev/null || true)"
[[ -z "${mysql_ports}" ]] && pass 'MySQL has no published host ports' || fail 'MySQL unexpectedly publishes a host port'

port="$(awk -F= '$1 == "GUAC_PORT" {print $2; exit}' "${POC_DIR}/.env")"
if curl --fail --silent --max-time 5 "http://127.0.0.1:${port}/guacamole/" >/dev/null; then
  pass 'Guacamole HTTP endpoint responds'
else
  fail 'Guacamole HTTP endpoint is unavailable'
fi

if (( failures > 0 )); then
  printf 'RESULT: FAIL (%d checks)\n' "${failures}" >&2
  exit 1
fi
printf 'RESULT: PASS\n'
