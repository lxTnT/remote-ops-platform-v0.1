#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HELPER="$ROOT_DIR/deploy/p2-003/scripts/runtime-env.sh"
DEPLOY="$ROOT_DIR/deploy/p2-003/scripts/ubuntu-deploy.sh"
ENTRYPOINT="$ROOT_DIR/deploy/p2-003/scripts/app-entrypoint.sh"

test -f "$HELPER" || { echo 'RESULT: FAIL'; echo 'REASON: runtime helper is missing'; exit 1; }
grep -Fq '/usr/local/bin/remote-ops-runtime-env' "$DEPLOY" || { echo 'RESULT: FAIL'; echo 'REASON: sync-now does not call runtime helper'; exit 1; }
if grep -Eq 'exec[[:space:]]+-T[[:space:]]+sync-worker[[:space:]]+python[[:space:]]+-m[[:space:]]+app\.tasks\.feishu_sync' "$DEPLOY"; then
  echo 'RESULT: FAIL'
  echo 'REASON: sync-now bypasses runtime helper'
  exit 1
fi
grep -Fq '. /usr/local/bin/remote-ops-runtime-env' "$ENTRYPOINT" || { echo 'RESULT: FAIL'; echo 'REASON: API entrypoint does not reuse runtime helper'; exit 1; }
grep -Fq '/run/secrets/proxmox_api_token' "$ENTRYPOINT" || { echo 'RESULT: FAIL'; echo 'REASON: app entrypoint does not read the PVE token Secret'; exit 1; }
grep -Fq 'APP_PROXMOX_API_TOKEN=' "$ENTRYPOINT" || { echo 'RESULT: FAIL'; echo 'REASON: app entrypoint does not export the PVE token for Settings'; exit 1; }
if grep -Eq 'ssl-certfile|ssl-keyfile' "$HELPER"; then
  echo 'RESULT: FAIL'
  echo 'REASON: runtime helper contains API TLS arguments'
  exit 1
fi

temporary="$(mktemp -d)"
trap 'rm -rf "$temporary"' EXIT
mkdir -p "$temporary/secrets"
suffix="$(date +%s)-$$"
db_secret="db:p@ss/${suffix}?"
app_secret="feishu-app-${suffix}"
base_token="feishu-base/${suffix}"
printf '%s\n' "$db_secret" > "$temporary/secrets/app_db_password"
printf '%s\n' "$app_secret" > "$temporary/secrets/feishu_app_secret"
printf '%s\n' "$base_token" > "$temporary/secrets/feishu_base_app_token"

stdout_file="$temporary/stdout"
stderr_file="$temporary/stderr"
set +e
APP_RUNTIME_DB_PASSWORD_FILE="$temporary/secrets/app_db_password" \
APP_FEISHU_APP_SECRET_FILE="$temporary/secrets/feishu_app_secret" \
APP_FEISHU_BASE_APP_TOKEN_FILE="$temporary/secrets/feishu_base_app_token" \
APP_DATABASE_USER='controlled-user' \
APP_DATABASE_HOST='app-mysql' \
APP_DATABASE_PORT='3306' \
APP_DATABASE_NAME='remote_ops' \
TEST_DB_SECRET="$db_secret" \
TEST_APP_SECRET="$app_secret" \
TEST_BASE_TOKEN="$base_token" \
  bash "$HELPER" python -c '
import os
import sys
from urllib.parse import quote

expected_url = "mysql+pymysql://controlled-user:" + quote(os.environ["TEST_DB_SECRET"], safe="") + "@app-mysql:3306/remote_ops?charset=utf8mb4"
if os.environ.get("APP_DATABASE_URL") != expected_url:
    raise SystemExit("database URL assertion failed")
if os.environ.get("APP_FEISHU_APP_SECRET") != os.environ.get("TEST_APP_SECRET"):
    raise SystemExit("Feishu app secret assertion failed")
if os.environ.get("APP_FEISHU_BASE_APP_TOKEN") != os.environ.get("TEST_BASE_TOKEN"):
    raise SystemExit("Feishu Base token assertion failed")
if any(argument in sys.argv for argument in ("--ssl-certfile", "--ssl-keyfile")):
    raise SystemExit("API TLS argument leaked into task command")
print("RESULT: PASS")
print("CHECK: runtime-env-url-secret-and-task-arguments")
' >"$stdout_file" 2>"$stderr_file"
status=$?
set -e
if [[ "$status" -ne 0 ]]; then
  echo 'RESULT: FAIL'
  echo 'REASON: runtime helper behavior assertion failed'
  exit 1
fi
for secret in "$db_secret" "$app_secret" "$base_token"; do
  if grep -Fq -- "$secret" "$stdout_file" || grep -Fq -- "$secret" "$stderr_file"; then
    echo 'RESULT: FAIL'
    echo 'REASON: runtime secret appeared in command output'
    exit 1
  fi
done
grep -Fq 'RESULT: PASS' "$stdout_file" || { echo 'RESULT: FAIL'; echo 'REASON: runtime helper did not report pass'; exit 1; }

echo 'RESULT: PASS'
echo 'CHECK: sync-now-runtime-helper-static-and-secret-redaction'
