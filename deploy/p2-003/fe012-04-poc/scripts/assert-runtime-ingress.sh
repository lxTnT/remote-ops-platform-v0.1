#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
ROOT_DIR="$(cd -- "${SCRIPT_DIR}/.." && pwd -P)"
source "${SCRIPT_DIR}/common.sh"

require_isolated_runtime
require_command python3
assert_runtime_paths

companion_id="$(compose ps -q companion)"
guacamole_id="$(compose ps -q guacamole)"
[[ "${companion_id}" =~ ^[0-9a-f]{64}$ ]] || fail 'exact companion container ID is unavailable'
[[ "${guacamole_id}" =~ ^[0-9a-f]{64}$ ]] || fail 'exact Guacamole container ID is unavailable'

companion_port="$(env_value FE012_04_POC_COMPANION_BIND_PORT)"
guacamole_port="$(env_value FE012_04_POC_BIND_PORT)"
[[ "${companion_port}" =~ ^[0-9]+$ ]] || fail 'companion loopback port is invalid'
[[ "${guacamole_port}" =~ ^[0-9]+$ ]] || fail 'Guacamole loopback port is invalid'

scratch="$(mktemp -d "${runtime_root}/.runtime-ingress.XXXXXX")"
trap 'rm -rf -- "${scratch}"' EXIT

docker inspect "${companion_id}" >"${scratch}/companion.json" \
  || fail 'companion runtime inspect failed'
docker inspect "${guacamole_id}" >"${scratch}/guacamole.json" \
  || fail 'Guacamole runtime inspect failed'
docker network inspect remote-ops-fe012-04-poc-v0-5-5-rc3-companion-ingress \
  >"${scratch}/companion-ingress.json" || fail 'companion ingress runtime inspect failed'
docker network inspect remote-ops-fe012-04-poc-v0-5-5-rc3-guacamole-ingress \
  >"${scratch}/guacamole-ingress.json" || fail 'Guacamole ingress runtime inspect failed'

# The validator checks .NetworkSettings.Ports, exact Compose labels and exact
# single-member ingress ownership before any 127.0.0.1 smoke request. Keeping
# the two host-ingress networks separate preserves extension-control as the
# only shared companion hostname path.
python3 "${ROOT_DIR}/tools/validate_runtime_ingress.py" \
  --companion-inspect "${scratch}/companion.json" \
  --guacamole-inspect "${scratch}/guacamole.json" \
  --companion-ingress-inspect "${scratch}/companion-ingress.json" \
  --guacamole-ingress-inspect "${scratch}/guacamole-ingress.json" \
  --companion-id "${companion_id}" \
  --guacamole-id "${guacamole_id}" \
  --companion-port "${companion_port}" \
  --guacamole-port "${guacamole_port}"
