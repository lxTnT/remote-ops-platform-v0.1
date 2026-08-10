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
if [[ -r /run/secrets/proxmox_api_token ]]; then
  export APP_PROXMOX_API_TOKEN="$(read_secret /run/secrets/proxmox_api_token)"
fi
if [[ -z "${APP_PROXMOX_API_BASE_URL:-}" ]]; then
  unset APP_PROXMOX_API_BASE_URL
fi

if [[ -r /run/secrets/api_tls_cert && -r /run/secrets/api_tls_key ]]; then
  exec "$@" --ssl-certfile /run/secrets/api_tls_cert --ssl-keyfile /run/secrets/api_tls_key
fi
exec "$@"
