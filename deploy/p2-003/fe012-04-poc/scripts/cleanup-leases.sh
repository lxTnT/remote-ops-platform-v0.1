#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
source "${SCRIPT_DIR}/common.sh"

require_isolated_runtime
require_command curl
require_command tr
assert_runtime_paths

[[ "${1:-}" == '--inactive-confirmed' ]] || fail \
  'cleanup requires --inactive-confirmed after an external active-transfer check'
lease_id="${2:-}"
[[ "${lease_id}" =~ ^poc-lease-[0-9a-f]{16}$ ]] || fail 'lease id is not opaque'

secret_path="$(runtime_path FE012_04_POC_REDEEM_SECRET_HOST_PATH "$(env_value FE012_04_POC_REDEEM_SECRET_HOST_PATH)")"
ca_path="$(runtime_path FE012_04_POC_REDEEM_CA_HOST_PATH "$(env_value FE012_04_POC_REDEEM_CA_HOST_PATH)")"
secret="$(tr -d '\r\n' <"${secret_path}")"
[[ -n "${secret}" ]] || fail 'redeem secret is empty'
port="$(env_value FE012_04_POC_COMPANION_BIND_PORT)"
[[ "${port}" =~ ^[0-9]+$ ]] || fail 'companion bind port is invalid'

response="$(curl --silent --show-error --fail --cacert "${ca_path}" \
  --header "Authorization: Bearer ${secret}" \
  --header 'Content-Type: application/json' \
  --data "{\"leaseId\":\"${lease_id}\",\"active\":false,\"operatorId\":\"poc-operator\"}" \
  "https://127.0.0.1:${port}/v1/lease/cleanup")" \
  || fail 'companion lease cleanup request failed'
grep -q '"cleaned":true' <<<"${response}" \
  || fail 'companion did not confirm lease cleanup'
printf 'RESULT: PASS\nREASON: lease contents cleaned through the authenticated companion API; opaque directory retained\n'
