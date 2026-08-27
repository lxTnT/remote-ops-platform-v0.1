#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
source "${SCRIPT_DIR}/common.sh"

require_isolated_runtime
require_command realpath
require_command sha256sum

rendered="$(compose config)" || fail 'Compose configuration cannot be rendered'
assert_poc_resource_names "${rendered}"
grep -q '127.0.0.1:' <<<"${rendered}" || fail 'Guacamole must bind loopback only'
if grep -Eq '(^|[[:space:]])(0\.0\.0\.0|::):' <<<"${rendered}"; then
  fail 'public host binding is forbidden'
fi
if grep -Eq 'image:.*:(latest|main|dev)$' <<<"${rendered}"; then
  fail 'floating image tag is forbidden'
fi

for image in \
  "guacamole/guacamole:$(env_value FE012_04_POC_GUACAMOLE_VERSION)" \
  "guacamole/guacd:$(env_value FE012_04_POC_GUACAMOLE_VERSION)" \
  "mysql:$(env_value FE012_04_POC_MYSQL_VERSION)"; do
  docker image inspect "${image}" >/dev/null 2>&1 \
    || fail "offline image is missing: ${image}"
done

for key in FE012_04_POC_MYSQL_PASSWORD_FILE FE012_04_POC_MYSQL_ROOT_PASSWORD_FILE \
  FE012_04_POC_EXTENSION_KEY_FILE FE012_04_POC_CATALOG_HOST_PATH \
  FE012_04_POC_EXTENSION_JAR_HOST_PATH; do
  path="$(exact_path "$(env_value "${key}")")"
  [[ -f "${path}" && -r "${path}" ]] || fail "runtime input is missing: ${key}"
done

if grep -Eq '([Pp]assword|[Tt]oken|[Ss]ecret)[=:][^[:space:]#]+' "${ENV_FILE}"; then
  # Paths ending in _FILE are allowed; values must never be inline secrets.
  if grep -E '^(FE012_04_POC_(MYSQL_PASSWORD|MYSQL_ROOT_PASSWORD|EXTENSION_KEY))=' "${ENV_FILE}" >/dev/null; then
    fail 'inline secret found in .env'
  fi
fi

printf 'RESULT: PASS\nREASON: isolated Compose, offline images, loopback ingress and runtime inputs verified\n'
