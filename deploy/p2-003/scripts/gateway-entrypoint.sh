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

db_password="$(read_secret /run/secrets/gateway_db_password)"
db_password_encoded="$(url_encode "$db_password")"
export GATEWAY_DATABASE_URL="mysql+pymysql://${GATEWAY_DATABASE_USER:?}:${db_password_encoded}@${GATEWAY_DATABASE_HOST:?}:${GATEWAY_DATABASE_PORT:-3306}/${GATEWAY_DATABASE_NAME:?}?charset=utf8mb4"

# The migration one-shot deliberately receives only the Gateway DB Secret. It
# must not be given control-plane or extension keys just to satisfy the image
# entrypoint. Runtime Gateway and gateway-worker commands continue below and
# require all direction secrets.
if [[ "${1:-}" == "alembic" ]]; then
  exec "$@"
fi

export GATEWAY_GATEWAY_KEY="$(read_secret /run/secrets/gateway_key)"
export GATEWAY_CONTROL_KEY="$(read_secret /run/secrets/control_key)"
export GATEWAY_EVENT_KEY="$(read_secret /run/secrets/event_key)"
if [[ "${1:-}" == "uvicorn" ]]; then
  export GATEWAY_EXTENSION_KEY="$(read_secret /run/secrets/extension_key)"
fi

# urllib/Python uses this bundle for the internal API HTTPS connection.
export SSL_CERT_FILE=/run/secrets/api_tls_ca
export REQUESTS_CA_BUNDLE=/run/secrets/api_tls_ca

if [[ -r /run/secrets/gateway_tls_cert && -r /run/secrets/gateway_tls_key ]]; then
  exec "$@" --ssl-certfile /run/secrets/gateway_tls_cert --ssl-keyfile /run/secrets/gateway_tls_key
fi
exec "$@"
