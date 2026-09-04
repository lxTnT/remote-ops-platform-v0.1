#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
preflight="$repo_root/deploy/p2-003/scripts/ubuntu-preflight.sh"
[[ -f "$preflight" ]] || { echo 'RESULT: FAIL'; echo 'REASON: preflight is missing'; exit 1; }

# Execute the production parser body against the exact Docker Compose 2.40.3
# render shapes reported by the company.  This is a fixture test only: it does
# not run the full preflight and never reads .env, Secrets, or company data.
function_body="$(awk '
  /^api_gateway_priority\(\) \{/ { capture=1 }
  capture && /^api_gateway_priority app-db 0/ { exit }
  capture { print }
' "$preflight")"
[[ -n "$function_body" ]] || { echo 'RESULT: FAIL'; echo 'REASON: priority parser body is missing'; exit 1; }

fail() { echo "fixture failure: $*" >&2; return 1; }
eval "$function_body"

network_function_body="$(awk '
  /^has_service_network\(\) \{/ { capture=1 }
  capture { print }
  capture && /^}/ { exit }
' "$preflight")"
[[ -n "$network_function_body" ]] || { echo 'RESULT: FAIL'; echo 'REASON: service network parser body is missing'; exit 1; }
eval "$network_function_body"

api_networks=$'      app-db: {}\n      remote-ops-control: null\n      api-ingress: {}\n      proxmox-egress:\n        gw_priority: 100\n'
api_gateway_priority app-db 0
api_gateway_priority remote-ops-control 0
api_gateway_priority api-ingress 0
api_gateway_priority proxmox-egress 100

proxmox_without_explicit_priority=$'      app-db: {}\n      proxmox-egress: {}\n'
if api_networks="$proxmox_without_explicit_priority" api_gateway_priority proxmox-egress 100 2>/dev/null; then
  echo 'RESULT: FAIL'
  echo 'REASON: Proxmox egress empty options were incorrectly accepted'
  exit 1
fi

worker_function_body="$(awk '
  /^worker_gateway_priority\(\) \{/ { capture=1 }
  capture && /^worker_gateway_priority app-db 0/ { exit }
  capture { print }
' "$preflight")"
[[ -n "$worker_function_body" ]] || { echo 'RESULT: FAIL'; echo 'REASON: worker priority parser body is missing'; exit 1; }
eval "$worker_function_body"
revoke_worker_networks=$'      app-db:\n        gw_priority: 0\n      remote-ops-control:\n        gw_priority: 0\n      proxmox-egress:\n        gw_priority: 100\n'
worker_gateway_priority app-db 0
worker_gateway_priority remote-ops-control 0
worker_gateway_priority proxmox-egress 100
worker_without_explicit_priority=$'      app-db:\n        gw_priority: 0\n      proxmox-egress: {}\n'
if revoke_worker_networks="$worker_without_explicit_priority" worker_gateway_priority proxmox-egress 100 2>/dev/null; then
  echo 'RESULT: FAIL'
  echo 'REASON: worker Proxmox egress empty options were incorrectly accepted'
  exit 1
fi

rendered_networks=$'      app-db: {}\n      remote-ops-control: null\n      api-ingress:\n      proxmox-egress:\n        gw_priority: 100\n'
has_service_network app-db "$rendered_networks" || fail 'Compose-rendered {} network was rejected'
has_service_network remote-ops-control "$rendered_networks" || fail 'Compose-rendered null network was rejected'
has_service_network api-ingress "$rendered_networks" || fail 'Compose-rendered empty network was rejected'
if has_service_network unknown-network "$rendered_networks"; then
  echo 'RESULT: FAIL'
  echo 'REASON: unknown network was incorrectly accepted'
  exit 1
fi

echo 'RESULT: PASS'
echo 'CHECK: p2-003i-compose-priority-and-network-render-fixtures'
