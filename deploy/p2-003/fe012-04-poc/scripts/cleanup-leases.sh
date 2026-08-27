#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
source "${SCRIPT_DIR}/common.sh"

require_isolated_runtime
require_command curl
require_command tr
require_command grep
[[ "$(id -u)" -eq 0 ]] || fail 'cleanup-leases.sh must run as root to read the protected redeem secret'
assert_runtime_paths

[[ "$#" -eq 1 ]] || fail 'usage: cleanup-leases.sh <lease-id>'
lease_id="${1:-}"
[[ "${lease_id}" =~ ^poc-lease-[0-9a-f]{16}$ ]] || fail 'lease id is not opaque'

secret_path="$(runtime_path FE012_04_POC_REDEEM_SECRET_HOST_PATH "$(env_value FE012_04_POC_REDEEM_SECRET_HOST_PATH)")"
ca_path="$(runtime_path FE012_04_POC_REDEEM_CA_HOST_PATH "$(env_value FE012_04_POC_REDEEM_CA_HOST_PATH)")"
secret="$(tr -d '\r\n' <"${secret_path}")"
[[ -n "${secret}" ]] || fail 'redeem secret is empty'
port="$(env_value FE012_04_POC_COMPANION_BIND_PORT)"
[[ "${port}" =~ ^[0-9]+$ ]] || fail 'companion bind port is invalid'

status_response="$(curl --silent --show-error --fail --proto '=https' --tlsv1.2 \
  --cacert "${ca_path}" \
  --header "Authorization: Bearer ${secret}" \
  "https://127.0.0.1:${port}/v1/lease/status?leaseId=${lease_id}")" \
  || fail 'companion lease activity status request failed'
grep -Eq '"trusted"[[:space:]]*:[[:space:]]*true' <<<"${status_response}" \
  || fail 'companion has no fresh trusted activity proof'
grep -Eq '"activeTransferCount"[[:space:]]*:[[:space:]]*0' <<<"${status_response}" \
  || fail 'companion reports an active or unknown transfer'
grep -Eq '"cleanupAllowed"[[:space:]]*:[[:space:]]*true' <<<"${status_response}" \
  || fail 'companion has not authorized lease cleanup'

response="$(curl --silent --show-error --fail --proto '=https' --tlsv1.2 \
  --cacert "${ca_path}" \
  --header "Authorization: Bearer ${secret}" \
  --header 'Content-Type: application/json' \
  --data "{\"leaseId\":\"${lease_id}\",\"operatorId\":\"poc-operator\"}" \
  "https://127.0.0.1:${port}/v1/lease/cleanup")" \
  || fail 'companion lease cleanup request failed'
grep -q '"cleaned":true' <<<"${response}" \
  || fail 'companion did not confirm lease cleanup'
printf 'RESULT: PASS\nREASON: companion-verified inactive lease contents cleaned; RDP/tunnel sockets are not closed\n'
