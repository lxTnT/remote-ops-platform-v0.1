#!/usr/bin/env bash
set -euo pipefail

read_secret() {
  local path="$1"
  test -r "$path"
  tr -d '\r\n' < "$path"
}

preflight_bin=/usr/local/bin/fe012-21-contract-preflight
[[ -x "$preflight_bin" ]] \
  || { echo "FE012_21_PREFLIGHT=FAIL REASON=PREFLIGHT_EXECUTABLE_MISSING" >&2; exit 1; }

url_encode() {
  SECRET_VALUE="$1" python -c 'import os; from urllib.parse import quote; print(quote(os.environ["SECRET_VALUE"], safe=""))'
}

db_password="$(read_secret /run/secrets/gateway_db_password)"
db_password_encoded="$(url_encode "$db_password")"
export GATEWAY_DATABASE_URL="mysql+pymysql://${GATEWAY_DATABASE_USER:?}:${db_password_encoded}@${GATEWAY_DATABASE_HOST:?}:${GATEWAY_DATABASE_PORT:-3306}/${GATEWAY_DATABASE_NAME:?}?charset=utf8mb4"

# Alembic imports the Gateway Settings object, whose required direction keys are
# validated even though migrations do not make control-plane requests. The
# migration service therefore receives the three direction secrets but not the
# extension key, TLS private keys or API CA. Export the minimum values before
# handing control to Alembic; runtime services continue below and additionally
# receive the extension/TLS inputs they need.
if [[ "${1:-}" == "alembic" ]]; then
  export GATEWAY_GATEWAY_KEY="$(read_secret /run/secrets/gateway_key)"
  export GATEWAY_CONTROL_KEY="$(read_secret /run/secrets/control_key)"
  export GATEWAY_EVENT_KEY="$(read_secret /run/secrets/event_key)"
else
  export GATEWAY_GATEWAY_KEY="$(read_secret /run/secrets/gateway_key)"
  export GATEWAY_CONTROL_KEY="$(read_secret /run/secrets/control_key)"
  export GATEWAY_EVENT_KEY="$(read_secret /run/secrets/event_key)"
fi
if [[ "${1:-}" == "uvicorn" ]]; then
  set -- "$@" --no-proxy-headers --no-access-log
  export GATEWAY_EXTENSION_KEY="$(read_secret /run/secrets/extension_key)"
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

# urllib/Python uses this bundle for the internal API HTTPS connection.
export SSL_CERT_FILE=/run/secrets/api_tls_ca
export REQUESTS_CA_BUNDLE=/run/secrets/api_tls_ca

if [[ -r /run/secrets/gateway_tls_cert && -r /run/secrets/gateway_tls_key ]]; then
  exec "$@" --ssl-certfile /run/secrets/gateway_tls_cert --ssl-keyfile /run/secrets/gateway_tls_key
fi
exec "$@"
