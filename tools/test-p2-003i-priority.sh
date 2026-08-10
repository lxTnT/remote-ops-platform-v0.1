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

echo 'RESULT: PASS'
echo 'CHECK: p2-003i-compose-priority-render-fixtures'
