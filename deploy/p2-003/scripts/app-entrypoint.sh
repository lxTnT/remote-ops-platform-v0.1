#!/usr/bin/env bash
set -euo pipefail

read_secret() {
  local path="$1"
  test -r "$path"
  tr -d '\r\n' < "$path"
}

url_encode() {
  SECRET_VALUE="$1" python -c 'import os; from urllib.parse import quote; print(quote(os.environ["SECRET_VALUE"], safe=""))'
}

db_password="$(read_secret /run/secrets/app_db_password)"
db_password_encoded="$(url_encode "$db_password")"
export APP_DATABASE_URL="mysql+pymysql://${APP_DATABASE_USER:?}:${db_password_encoded}@${APP_DATABASE_HOST:?}:${APP_DATABASE_PORT:-3306}/${APP_DATABASE_NAME:?}?charset=utf8mb4"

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
if [[ -r /run/secrets/feishu_app_secret ]]; then
  export APP_FEISHU_APP_SECRET="$(read_secret /run/secrets/feishu_app_secret)"
fi
if [[ -r /run/secrets/feishu_base_app_token ]]; then
  export APP_FEISHU_BASE_APP_TOKEN="$(read_secret /run/secrets/feishu_base_app_token)"
fi
if [[ -z "${APP_PROXMOX_API_BASE_URL:-}" ]]; then
  unset APP_PROXMOX_API_BASE_URL
fi

if [[ -r /run/secrets/api_tls_cert && -r /run/secrets/api_tls_key ]]; then
  exec "$@" --ssl-certfile /run/secrets/api_tls_cert --ssl-keyfile /run/secrets/api_tls_key
fi
exec "$@"
