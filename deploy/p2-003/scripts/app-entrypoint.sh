#!/usr/bin/env bash
set -euo pipefail

. /usr/local/bin/remote-ops-runtime-env
load_database_and_feishu_runtime_env

if [[ "${1:-}" == "uvicorn" ]]; then
  # The only published API port is bound to host loopback. Docker proxies
  # host connections through this container's default bridge gateway.
  export FORWARDED_ALLOW_IPS=""
  set -- "$@" --no-proxy-headers --no-access-log
  if [[ "${APP_ENVIRONMENT:-}" == controlled* ]]; then
    APP_TRUSTED_PROXY_IP="$(python - <<'PY'
import ipaddress
from pathlib import Path

routes = (line.split() for line in Path('/proc/net/route').read_text().splitlines()[1:])
gateway, = [row[2] for row in routes if row[1] == row[7] == '00000000'
            and int(row[3], 16) & 3 == 3]
peer = ipaddress.IPv4Address(bytes.fromhex(gateway)[::-1])
if peer.is_unspecified or peer.is_loopback or peer.is_multicast:
    raise SystemExit("Invalid host proxy")
print(peer)
PY
)"
    export APP_TRUSTED_PROXY_IP
  fi
  if [[ "${APP_LDAP_ENABLED:-false}" == "true" ]]; then
    # Validate files/dependency closure only. Startup never contacts the directory.
    python -m app.auth.directory_check --check-config
  fi
fi

preflight_bin=/usr/local/bin/fe012-21-contract-preflight
[[ -x "$preflight_bin" ]] \
  || { echo "FE012_21_PREFLIGHT=FAIL REASON=PREFLIGHT_EXECUTABLE_MISSING" >&2; exit 1; }

if [[ -r /run/secrets/app_gateway_key ]]; then
  export APP_GUACAMOLE_GATEWAY_KEY="$(read_secret /run/secrets/app_gateway_key)"
fi
if [[ -r /run/secrets/app_control_key ]]; then
  export APP_GUACAMOLE_CONTROL_KEY="$(read_secret /run/secrets/app_control_key)"
fi
if [[ -r /run/secrets/app_event_key ]]; then
  export APP_GUACAMOLE_EVENT_KEY="$(read_secret /run/secrets/app_event_key)"
fi
proxmox_runtime_marker=/run/remote-ops/proxmox-runtime.present
rm -f "$proxmox_runtime_marker"
if [[ -r /run/secrets/proxmox_api_token ]]; then
  export APP_PROXMOX_API_TOKEN="$(read_secret /run/secrets/proxmox_api_token)"
  if [[ -n "${APP_PROXMOX_API_TOKEN:-}" ]]; then
    marker_dir="$(dirname "$proxmox_runtime_marker")"
    mkdir -p "$marker_dir"
    chmod 0700 "$marker_dir"
    marker_tmp="$(mktemp "${proxmox_runtime_marker}.XXXXXX")"
    printf '%s\n' 'REMOTE_OPS_PVE_RUNTIME_READY_V1' > "$marker_tmp"
    chmod 0400 "$marker_tmp"
    mv -f "$marker_tmp" "$proxmox_runtime_marker"
  else
    unset APP_PROXMOX_API_TOKEN
  fi
else
  unset APP_PROXMOX_API_TOKEN
fi
if [[ -z "${APP_PROXMOX_API_BASE_URL:-}" ]]; then
  unset APP_PROXMOX_API_BASE_URL
fi

preflight_mode="${FE012_21_PREFLIGHT_MODE:-SERVICE}"
if [[ "${1:-}" == "alembic" ]]; then
  preflight_mode="FORWARD_MIGRATION"
fi
EVENT_CONTRACT_VERSION="${EVENT_CONTRACT_VERSION:-${FE012_21_EVENT_CONTRACT_VERSION:-v1}}" \
  FE012_21_EVENT_CONTRACT_VERSION="${FE012_21_EVENT_CONTRACT_VERSION:-${EVENT_CONTRACT_VERSION:-v1}}" \
  "$preflight_bin" \
  "$preflight_mode"
if [[ "${1:-}" == "alembic" ]]; then
  exit 0
fi

if [[ -r /run/secrets/api_tls_cert && -r /run/secrets/api_tls_key ]]; then
  exec "$@" --ssl-certfile /run/secrets/api_tls_cert --ssl-keyfile /run/secrets/api_tls_key
fi
exec "$@"
