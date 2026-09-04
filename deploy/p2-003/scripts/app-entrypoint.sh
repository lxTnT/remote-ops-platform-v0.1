#!/usr/bin/env bash
set -euo pipefail

. /usr/local/bin/remote-ops-runtime-env
load_database_and_feishu_runtime_env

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

if [[ -r /run/secrets/api_tls_cert && -r /run/secrets/api_tls_key ]]; then
  exec "$@" --ssl-certfile /run/secrets/api_tls_cert --ssl-keyfile /run/secrets/api_tls_key
fi
exec "$@"
