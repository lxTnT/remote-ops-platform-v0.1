#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
source "${SCRIPT_DIR}/common.sh"

require_isolated_runtime
require_command openssl
require_command install

runtime_dir="${ROOT_DIR}/runtime"
secret_dir="${runtime_dir}/secrets"
install -d -m 0750 "${runtime_dir}"
install -d -m 0700 "${secret_dir}"
install -d -m 0770 "${runtime_dir}/transfer"

write_secret() {
  local path="$1"
  if [[ ! -e "${path}" ]]; then
    umask 077
    printf '%s' "$(openssl rand -hex 32)" >"${path}"
  fi
  [[ -f "${path}" && -s "${path}" ]] || fail "secret is missing or empty"
  chmod 0600 "${path}"
}

write_secret "${secret_dir}/mysql_password"
write_secret "${secret_dir}/mysql_root_password"
write_secret "${secret_dir}/extension_key"

catalog="${runtime_dir}/connection-catalog.properties"
if [[ ! -e "${catalog}" ]]; then
  umask 077
  # Synthetic target only. A company operator may replace this file in the
  # isolated runtime with an approved temporary target; never return it.
  printf '%s\n' \
    'connection.poc-connection.protocol=rdp' \
    'connection.poc-connection.parameter.hostname=synthetic.invalid' \
    'connection.poc-connection.parameter.username=synthetic-poc-user' \
    >"${catalog}"
fi
[[ -f "${catalog}" && -r "${catalog}" ]] || fail 'catalog is missing or unreadable'
chmod 0600 "${catalog}"

jar_path="$(env_value FE012_04_POC_EXTENSION_JAR_HOST_PATH)"
jar_path="$(exact_path "${jar_path}")"
[[ -f "${jar_path}" && -r "${jar_path}" ]] \
  || fail 'POC extension JAR is missing; build or provide the approved isolated JAR'

rendered="$(compose config)" || fail 'Compose configuration cannot be rendered'
assert_poc_resource_names "${rendered}"
printf 'RESULT: PASS\nREASON: isolated runtime inputs prepared; no company target data emitted\n'
