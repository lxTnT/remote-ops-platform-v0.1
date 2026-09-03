#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
source "${SCRIPT_DIR}/common.sh"

require_isolated_runtime
for command_name in sha256sum stat find tr curl grep openssl cmp python3; do
  require_command "${command_name}"
done
assert_runtime_paths
[[ -x "${ROOT_DIR}/scripts/guacamole-entrypoint.sh" ]] \
  || fail 'Guacamole wrapper is not executable; run prepare.sh first'

rendered="$(compose config)" || fail 'Compose configuration cannot be rendered'
assert_poc_resource_names "${rendered}"
rendered_json="$(compose config --format json)" || fail 'Compose JSON configuration cannot be rendered'
python3 "${ROOT_DIR}/tools/validate_compose_ports.py" \
  --guacamole-port "$(env_value FE012_04_POC_BIND_PORT)" \
  --companion-port "$(env_value FE012_04_POC_COMPANION_BIND_PORT)" \
  <<<"${rendered_json}" || fail 'Guacamole and companion HTTPS ingress must bind loopback only'
python3 "${ROOT_DIR}/validator/fe012_04_validator.py" \
  --compose-file "${ROOT_DIR}/docker-compose.yml" \
  --report-template "${ROOT_DIR}/templates/POC-12-FIELDS.template.md" \
  >/dev/null || fail 'static FE012-04A assembly contract rejected the Compose inputs'
python3 "${ROOT_DIR}/tools/test_entrypoint_secret.py" \
  || fail 'Guacamole entrypoint secret positive/negative test failed'
if grep -Eiq 'image:.*:(latest|main|dev)(@|$)' <<<"${rendered}"; then
  fail 'floating image tag is forbidden'
fi
grep -q 'build:' <<<"${rendered}" || fail 'isolated companion build is missing'
grep -q 'REMOTE_OPS_FE01204_POC_RUNTIME_ROOT' <<<"${rendered}" \
  || fail 'Java POC runtime environment contract is missing'
grep -q 'REMOTE_OPS_FE01204_POC_REDEEM_ENDPOINT: https://' <<<"${rendered}" \
  || fail 'Java POC redeem endpoint is not HTTPS'
grep -q 'REMOTE_OPS_FE01204_POC_STATUS_ENDPOINT: https://' <<<"${rendered}" \
  || fail 'Java POC status endpoint is not HTTPS'
grep -q 'REMOTE_OPS_FE01204_POC_ACTIVITY_SECRET' <<<"${rendered}" \
  || fail 'Java POC activity secret environment contract is missing'
grep -q 'POC_ACTIVITY_SECRET_FILE' <<<"${rendered}" \
  || fail 'companion activity secret file contract is missing'
grep -q '/bin/sh' <<<"${rendered}" || fail 'Guacamole wrapper must be invoked through /bin/sh'
grep -q '600-fe01204-tls.sh' <<<"${rendered}" \
  || fail 'Guacamole HTTPS connector hook is not mounted'
grep -q 'Http11AprProtocol' "${ROOT_DIR}/scripts/tomcat-tls-entrypoint.sh" \
  || fail 'Guacamole HTTPS connector must use Tomcat APR'
grep -q 'target: /poc-runtime/ca/guacamole-key.pem' <<<"${rendered}" \
  || fail 'Guacamole TLS private key mount is missing'
grep -q 'target: /poc-runtime/ca/companion-ca.pem' <<<"${rendered}" \
  || fail 'Guacamole TLS certificate mount is missing'

for image_key in \
  FE012_04_POC_GUACAMOLE_IMAGE \
  FE012_04_POC_GUACD_IMAGE \
  FE012_04_POC_MYSQL_IMAGE \
  FE012_04_POC_COMPANION_IMAGE; do
  image="$(env_value "${image_key}")"
  digest="$(env_value "${image_key}_DIGEST")"
  [[ "${digest}" =~ ^sha256:[0-9a-f]{64}$ ]] || fail "${image_key} digest is invalid"
  manifest_key="$(tr '[:upper:]_' '[:lower:]-' <<<"${image_key#FE012_04_POC_}")-id"
  expected_id="$(awk -F= -v key="${manifest_key}" '$1 == key {sub(/^[^=]*=/, ""); print; exit}' \
    "${ROOT_DIR}/images/IMAGE-MANIFEST.txt")"
  [[ "${expected_id}" =~ ^sha256:[0-9a-f]{64}$ ]] \
    || fail "portable image ID is missing: ${manifest_key}"
  python3 "${ROOT_DIR}/tools/verify_local_image.py" \
    --image "${image}" --expected-config-digest "${expected_id}" >/dev/null \
    || fail "offline image content check failed: ${image}"
done

guacd_uid="$(env_value FE012_04_POC_GUACD_UID)"
guacd_gid="$(env_value FE012_04_POC_GUACD_GID)"
assert_non_root_identity "guacd" "${guacd_uid}" "${guacd_gid}"
guacamole_uid="$(env_value FE012_04_POC_GUACAMOLE_UID)"
guacamole_gid="$(env_value FE012_04_POC_GUACAMOLE_GID)"
assert_non_root_identity "Guacamole" "${guacamole_uid}" "${guacamole_gid}"
transfer_root="$(runtime_path FE012_04_POC_TRANSFER_ROOT_HOST_PATH "$(env_value FE012_04_POC_TRANSFER_ROOT_HOST_PATH)")"
root_mode="$(stat -c '%a' "${transfer_root}")"
[[ "${root_mode}" == 555 ]] || fail 'transfer root must be mode 0555 so guacd cannot replace lease entries'
[[ "$(stat -c '%u' "${transfer_root}")" == 0 ]] || fail 'transfer root must be owned by root'

lease_count=0
while IFS= read -r -d '' entry; do
  [[ ! -L "${entry}" ]] || fail 'transfer root contains a symlink'
  name="$(basename "${entry}")"
  if [[ "${name}" == '.keep' ]]; then
    [[ -f "${entry}" ]] || fail 'transfer root placeholder is not a file'
    continue
  fi
  [[ -d "${entry}" ]] || fail 'transfer root contains a non-directory entry'
  [[ "${name}" =~ ^[A-Za-z0-9_-]{24,64}$ ]] \
    || fail 'transfer root contains a non-opaque lease directory'
done < <(find "${transfer_root}" -mindepth 1 -maxdepth 1 -print0)
while IFS= read -r -d '' lease; do
  [[ ! -L "${lease}" ]] || fail 'lease directory is a symlink'
  name="$(basename "${lease}")"
  [[ "${name}" =~ ^[A-Za-z0-9_-]{24,64}$ ]] || fail 'lease directory name is not opaque'
  [[ "$(stat -c '%a' "${lease}")" == 750 ]] || fail 'lease directory must be mode 0750'
  [[ "$(stat -c '%u' "${lease}")" == "${guacd_uid}" ]] || fail 'lease owner does not match guacd UID'
  [[ "$(stat -c '%g' "${lease}")" == "${guacd_gid}" ]] || fail 'lease group does not match guacd GID'
  download_directory="${lease}/Download"
  [[ ! -L "${download_directory}" && -d "${download_directory}" ]] \
    || fail 'lease Download directory is missing or not a real directory'
  [[ "$(stat -c '%a' "${download_directory}")" == 750 ]] \
    || fail 'lease Download directory must be mode 0750'
  [[ "$(stat -c '%u' "${download_directory}")" == "${guacd_uid}" ]] \
    || fail 'lease Download owner does not match guacd UID'
  [[ "$(stat -c '%g' "${download_directory}")" == "${guacd_gid}" ]] \
    || fail 'lease Download group does not match guacd GID'
  lease_count=$((lease_count + 1))
done < <(find "${transfer_root}" -mindepth 1 -maxdepth 1 -type d -print0)
[[ "${lease_count}" -ge 1 ]] || fail 'no pre-created opaque lease directory exists'

for key in FE012_04_POC_MYSQL_PASSWORD_FILE FE012_04_POC_MYSQL_ROOT_PASSWORD_FILE \
  FE012_04_POC_REDEEM_SECRET_HOST_PATH FE012_04_POC_ACTIVITY_SECRET_HOST_PATH; do
  assert_generated_secret "${key}"
done
root_secret="$(runtime_path FE012_04_POC_MYSQL_ROOT_PASSWORD_FILE "$(env_value FE012_04_POC_MYSQL_ROOT_PASSWORD_FILE)")"
[[ "$(stat -c '%a' "${root_secret}")" == 600 ]] || fail 'MySQL root secret must be mode 0600'
[[ "$(stat -c '%u:%g' "${root_secret}")" == 0:0 ]] || fail 'MySQL root secret owner must be root'
for key in FE012_04_POC_MYSQL_PASSWORD_FILE FE012_04_POC_REDEEM_SECRET_HOST_PATH \
  FE012_04_POC_ACTIVITY_SECRET_HOST_PATH; do
  shared_secret="$(runtime_path "${key}" "$(env_value "${key}")")"
  [[ "$(stat -c '%a' "${shared_secret}")" == 440 ]] || fail "shared secret must be mode 0440: ${key}"
  [[ "$(stat -c '%u' "${shared_secret}")" == 0 ]] || fail "shared secret owner must be root: ${key}"
  [[ "$(stat -c '%g' "${shared_secret}")" == "${guacd_gid}" ]] \
    || fail "shared secret group must match guacd GID: ${key}"
done

companion_key="$(runtime_path FE012_04_POC_COMPANION_TLS_KEY_HOST_PATH "$(env_value FE012_04_POC_COMPANION_TLS_KEY_HOST_PATH)")"
guacamole_key="$(runtime_path FE012_04_POC_GUACAMOLE_TLS_KEY_HOST_PATH "$(env_value FE012_04_POC_GUACAMOLE_TLS_KEY_HOST_PATH)")"
[[ "$(stat -c '%a' "${companion_key}")" == 600 ]] || fail 'companion TLS key must be mode 0600'
[[ "$(stat -c '%u' "${companion_key}")" == "${guacd_uid}" ]] || fail 'companion TLS key owner is wrong'
[[ "$(stat -c '%g' "${companion_key}")" == "${guacd_gid}" ]] || fail 'companion TLS key group is wrong'
[[ "$(stat -c '%a' "${guacamole_key}")" == 600 ]] || fail 'Guacamole TLS key must be mode 0600'
[[ "$(stat -c '%u' "${guacamole_key}")" == "${guacamole_uid}" ]] || fail 'Guacamole TLS key owner is wrong'
[[ "$(stat -c '%g' "${guacamole_key}")" == "${guacamole_gid}" ]] || fail 'Guacamole TLS key group is wrong'
cmp -s "${companion_key}" "${guacamole_key}" || fail 'TLS key copies do not match'
openssl rsa -in "${companion_key}" -check -noout >/dev/null 2>&1 \
  || fail 'companion TLS private key is invalid'
openssl x509 -in "$(runtime_path FE012_04_POC_REDEEM_CA_HOST_PATH "$(env_value FE012_04_POC_REDEEM_CA_HOST_PATH)")" -noout >/dev/null 2>&1 \
  || fail 'TLS certificate is invalid'
audit_path="$(runtime_path FE012_04_POC_AUDIT_HOST_PATH "$(env_value FE012_04_POC_AUDIT_HOST_PATH)")"
[[ "$(stat -c '%a' "${audit_path}")" == 660 ]] || fail 'audit file must be mode 0660'
[[ "$(stat -c '%u' "${audit_path}")" == "${guacd_uid}" ]] || fail 'audit owner does not match guacd UID'
[[ "$(stat -c '%g' "${audit_path}")" == "${guacd_gid}" ]] || fail 'audit group does not match guacd GID'

audit_fault_dir="$(runtime_path FE012_04_POC_AUDIT_FAULT_HOST_PATH "$(env_value FE012_04_POC_AUDIT_FAULT_HOST_PATH)")"
[[ -d "${audit_fault_dir}" && ! -L "${audit_fault_dir}" ]] || fail 'audit fault directory is missing or is a symlink'
[[ "$(stat -c '%u:%a' "${audit_fault_dir}")" == '0:555' ]] || fail 'audit fault directory must be root-owned mode 0555'
if [[ -e "${audit_fault_dir}/generation" ]]; then
  [[ -f "${audit_fault_dir}/generation" && ! -L "${audit_fault_dir}/generation" ]] || fail 'audit fault generation marker is not a regular file'
  generation_value="$(tr -d '\r\n' <"${audit_fault_dir}/generation")"
  [[ "${generation_value}" =~ ^[A-Za-z0-9._-]{1,64}$ ]] || fail 'audit fault generation marker is invalid'
  [[ "$(stat -c '%u:%a' "${audit_fault_dir}/generation")" == '0:644' ]] || fail 'audit fault generation marker must be root-owned mode 0644'
fi

catalog_path="$(runtime_path FE012_04_POC_CATALOG_HOST_PATH "$(env_value FE012_04_POC_CATALOG_HOST_PATH)")"
[[ "$(stat -c '%a' "${catalog_path}")" == 400 ]] || fail 'catalog must be mode 0400'
[[ "$(stat -c '%u' "${catalog_path}")" == "${guacamole_uid}" ]] || fail 'catalog owner does not match Guacamole UID'
[[ "$(stat -c '%g' "${catalog_path}")" == "${guacamole_gid}" ]] || fail 'catalog group does not match Guacamole GID'
security_count="$(grep -Ec '^[[:space:]]*connection\.poc-connection\.parameter\.security[[:space:]]*=' "${catalog_path}" || true)"
[[ "${security_count}" == 1 ]] || fail 'generated catalog must contain exactly one security parameter'
grep -qx 'connection.poc-connection.parameter.security=nla' "${catalog_path}" \
  || fail 'generated catalog security parameter must remain NLA'
ignore_cert_count="$(grep -Ec '^[[:space:]]*connection\.poc-connection\.parameter\.ignore-cert[[:space:]]*=' "${catalog_path}" || true)"
[[ "${ignore_cert_count}" == 1 ]] || fail 'generated catalog must contain exactly one ignore-cert parameter'
grep -qx 'connection.poc-connection.parameter.ignore-cert=true' "${catalog_path}" \
  || fail 'generated catalog ignore-cert must remain the controlled true exception'
port_count="$(grep -Ec '^[[:space:]]*connection\.poc-connection\.parameter\.port[[:space:]]*=' "${catalog_path}" || true)"
[[ "${port_count}" == 1 ]] || fail 'generated catalog must contain exactly one port parameter'
grep -qx 'connection.poc-connection.parameter.port=3389' "${catalog_path}" \
  || fail 'generated catalog port must remain the fixed RDP port 3389'
grep -qx 'connection.poc-connection.parameter.guacd-host=guacd' "${catalog_path}" \
  || fail 'generated catalog must bind guacd by Compose DNS name'
grep -qx 'connection.poc-connection.parameter.guacd-port=4822' "${catalog_path}" \
  || fail 'generated catalog must bind guacd TCP port 4822'

for key in FE012_04_POC_RDP_HOST_FILE FE012_04_POC_RDP_USERNAME_FILE FE012_04_POC_RDP_PASSWORD_FILE; do
  input="$(runtime_path "${key}" "$(env_value "${key}")")"
  [[ -s "${input}" && ! -L "${input}" ]] || fail "required real RDP input is missing: ${key}"
done
rdp_host="$(tr -d '\r\n' <"$(runtime_path FE012_04_POC_RDP_HOST_FILE "$(env_value FE012_04_POC_RDP_HOST_FILE)")")"
case "${rdp_host,,}" in
  *synthetic*|*.invalid|localhost|127.*|0.0.0.0|::1) fail 'synthetic/loopback RDP host is forbidden' ;;
esac
if grep -Eiq 'POC-FIXTURE|CHANGE-ME' "${ENV_FILE}"; then
  fail '.env must not contain fixture secret values'
fi
if grep -Eiq '(deploy/p2-003/(extensions|runtime)|remote-ops-guacamole\.jar|guac-mysql-data)' "${ENV_FILE}"; then
  fail 'formal P2-003 material path is referenced by .env'
fi

printf 'RESULT: PASS\nREASON: source digests and loaded portable image IDs, generated secrets, real RDP input, immutable lease permissions and narrow mounts verified\n'
