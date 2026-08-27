#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
source "${SCRIPT_DIR}/common.sh"

require_isolated_runtime
require_command openssl
require_command install
require_command stat
load_runtime_paths

runtime_dir="${runtime_root}"
catalog_dir="${runtime_dir}/catalog"
secret_dir="${runtime_dir}/secrets"
ca_dir="${runtime_dir}/ca"
audit_dir="${runtime_dir}/audit"
transfer_root="${runtime_dir}/transfer"

for path in "${catalog_dir}" "${secret_dir}" "${ca_dir}" "${audit_dir}" "${transfer_root}"; do
  [[ ! -L "${path}" ]] || fail "runtime directory is a symlink: ${path}"
  install -d -m 0755 "${path}"
done

write_fixture() {
  local path="$1" value="$2"
  [[ ! -e "${path}" ]] || return 0
  umask 077
  printf '%s\n' "${value}" >"${path}"
}

# These are deliberately fictional defaults. Operators may replace them only
# inside this extracted package before the isolated Compose project starts.
write_fixture "${secret_dir}/mysql_password" 'POC-FIXTURE-MYSQL-PASSWORD'
write_fixture "${secret_dir}/mysql_root_password" 'POC-FIXTURE-MYSQL-ROOT-PASSWORD'
write_fixture "${secret_dir}/poc_redeem_secret" 'POC-FIXTURE-REDEEM-SECRET'
if [[ ! -e "${catalog_dir}/connection-catalog.properties" ]]; then
  umask 077
  printf '%s\n' \
    'connection.poc-connection.protocol=rdp' \
    'connection.poc-connection.parameter.hostname=synthetic.invalid' \
    'connection.poc-connection.parameter.username=synthetic-poc-user' \
    >"${catalog_dir}/connection-catalog.properties"
fi
[[ ! -L "${catalog_dir}/connection-catalog.properties" ]] \
  || fail 'catalog path is a symlink'

for secret in "${secret_dir}"/*; do
  [[ -f "${secret}" && ! -L "${secret}" && -s "${secret}" ]] \
    || fail 'runtime secret is missing, empty or a symlink'
  chmod 0600 "${secret}"
done
chmod 0644 "${catalog_dir}/connection-catalog.properties"

if [[ ! -f "${ca_dir}/companion-ca.pem" || ! -f "${ca_dir}/companion-key.pem" ]]; then
  rm -f -- "${ca_dir}/companion-ca.pem" "${ca_dir}/companion-key.pem"
  umask 077
  openssl req -x509 -newkey rsa:2048 -nodes -days 2 \
    -keyout "${ca_dir}/companion-key.pem" \
    -out "${ca_dir}/companion-ca.pem" \
    -subj '/CN=companion' \
    -addext 'subjectAltName=DNS:companion' >/dev/null 2>&1 \
    || fail 'could not create temporary POC companion certificate'
fi
[[ -f "${ca_dir}/companion-ca.pem" && -f "${ca_dir}/companion-key.pem" ]] \
  || fail 'temporary companion CA/key is missing'
chmod 0644 "${ca_dir}/companion-ca.pem"
chmod 0600 "${ca_dir}/companion-key.pem"

[[ ! -L "${audit_dir}" && ! -L "${audit_dir}/audit.jsonl" ]] \
  || fail 'audit path is a symlink'
touch "${audit_dir}/audit.jsonl"
chmod 0660 "${audit_dir}/audit.jsonl"
if [[ "$(id -u)" -eq 0 ]]; then
  chown "$(env_value FE012_04_POC_GUACD_UID):$(env_value FE012_04_POC_GUACD_GID)" \
    "${audit_dir}/audit.jsonl"
fi

# guacd receives a writable bind mount for this directory, but its parent is
# intentionally not writable. The only child is a pre-created opaque fixture
# lease owned by the configured guacd UID/GID. The root-run companion creates
# additional lease children using the same fixed owner/mode at redeem time.
chmod 0555 "${transfer_root}"
fixture_lease="${transfer_root}/0123456789abcdef0123456789abcdef"
[[ ! -L "${fixture_lease}" ]] || fail 'fixture lease directory is a symlink'
install -d -m 0700 "${fixture_lease}"
if [[ "$(id -u)" -eq 0 ]]; then
  chown "$(env_value FE012_04_POC_GUACD_UID):$(env_value FE012_04_POC_GUACD_GID)" "${fixture_lease}"
fi
chmod 0700 "${fixture_lease}"

jar_path="$(runtime_path FE012_04_POC_EXTENSION_JAR_HOST_PATH "$(env_value FE012_04_POC_EXTENSION_JAR_HOST_PATH)")"
[[ -r "${jar_path}" ]] || fail 'POC extension JAR is missing or unreadable'
assert_runtime_paths
rendered="$(compose config)" || fail 'Compose configuration cannot be rendered'
assert_poc_resource_names "${rendered}"
printf 'RESULT: PASS\nREASON: isolated runtime prepared with synthetic inputs, TLS and pre-created lease root\n'
