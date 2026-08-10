#!/usr/bin/env bash

# Shared runtime environment loader for the API entrypoint and one-shot tasks.
# It deliberately loads only the business database and Feishu credentials.
# API/Gateway/PVE credentials and API TLS arguments belong to their own
# entrypoints and must not be inherited by a Python task wrapper.

read_secret() {
  local path="$1"
  test -r "$path"
  tr -d '\r\n' < "$path"
}

url_encode() {
  SECRET_VALUE="$1" python -c 'import os; from urllib.parse import quote; print(quote(os.environ["SECRET_VALUE"], safe=""))'
}

load_database_and_feishu_runtime_env() {
  local db_password db_password_encoded
  local db_password_file="${APP_RUNTIME_DB_PASSWORD_FILE:-/run/secrets/app_db_password}"
  local feishu_app_secret_file="${APP_FEISHU_APP_SECRET_FILE:-/run/secrets/feishu_app_secret}"
  local feishu_base_app_token_file="${APP_FEISHU_BASE_APP_TOKEN_FILE:-/run/secrets/feishu_base_app_token}"

  db_password="$(read_secret "$db_password_file")"
  db_password_encoded="$(url_encode "$db_password")"
  export APP_DATABASE_URL="mysql+pymysql://${APP_DATABASE_USER:?}:${db_password_encoded}@${APP_DATABASE_HOST:?}:${APP_DATABASE_PORT:-3306}/${APP_DATABASE_NAME:?}?charset=utf8mb4"

  if [[ -r "$feishu_app_secret_file" ]]; then
    export APP_FEISHU_APP_SECRET="$(read_secret "$feishu_app_secret_file")"
  fi
  if [[ -r "$feishu_base_app_token_file" ]]; then
    export APP_FEISHU_BASE_APP_TOKEN="$(read_secret "$feishu_base_app_token_file")"
  fi
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  set -euo pipefail
  load_database_and_feishu_runtime_env
  if (( $# == 0 )); then
    echo 'remote-ops-runtime-env: command is required' >&2
    exit 64
  fi
  exec "$@"
fi
