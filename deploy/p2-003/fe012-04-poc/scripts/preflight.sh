#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
source "${SCRIPT_DIR}/common.sh"

require_isolated_runtime
for command_name in sha256sum stat find tr curl grep; do
  require_command "${command_name}"
done
assert_runtime_paths
[[ -x "${ROOT_DIR}/scripts/guacamole-entrypoint.sh" ]] \
  || fail 'Guacamole wrapper is not executable; run prepare.sh first'

rendered="$(compose config)" || fail 'Compose configuration cannot be rendered'
assert_poc_resource_names "${rendered}"
grep -q '127.0.0.1:' <<<"${rendered}" || fail 'Guacamole and companion must bind loopback only'
if grep -Eq '(^|[[:space:]])(0\.0\.0\.0|::):' <<<"${rendered}"; then
  fail 'public host binding is forbidden'
fi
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
grep -q '/bin/sh' <<<"${rendered}" || fail 'Guacamole wrapper must be invoked through /bin/sh'

for image_key in \
  FE012_04_POC_GUACAMOLE_IMAGE \
  FE012_04_POC_GUACD_IMAGE \
  FE012_04_POC_MYSQL_IMAGE \
  FE012_04_POC_COMPANION_IMAGE; do
  image="$(env_value "${image_key}")"
  digest="$(env_value "${image_key}_DIGEST")"
  [[ "${digest}" =~ ^sha256:[0-9a-f]{64}$ ]] || fail "${image_key} digest is invalid"
  docker image inspect "${image}@${digest}" >/dev/null 2>&1 \
    || fail "offline digest-pinned image is missing: ${image}@${digest}"
done

guacd_uid="$(env_value FE012_04_POC_GUACD_UID)"
guacd_gid="$(env_value FE012_04_POC_GUACD_GID)"
[[ "${guacd_uid}" =~ ^[0-9]+$ && "${guacd_gid}" =~ ^[0-9]+$ ]] \
  || fail 'guacd UID/GID must be numeric'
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
  [[ "$(stat -c '%a' "${lease}")" == 700 ]] || fail 'lease directory must be mode 0700'
  [[ "$(stat -c '%u' "${lease}")" == "${guacd_uid}" ]] || fail 'lease owner does not match guacd UID'
  [[ "$(stat -c '%g' "${lease}")" == "${guacd_gid}" ]] || fail 'lease group does not match guacd GID'
  lease_count=$((lease_count + 1))
done < <(find "${transfer_root}" -mindepth 1 -maxdepth 1 -type d -print0)
[[ "${lease_count}" -ge 1 ]] || fail 'no pre-created opaque lease directory exists'

for key in FE012_04_POC_MYSQL_PASSWORD_FILE FE012_04_POC_MYSQL_ROOT_PASSWORD_FILE FE012_04_POC_REDEEM_SECRET_HOST_PATH; do
  assert_generated_secret "${key}"
done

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

printf 'RESULT: PASS\nREASON: digest-pinned images, generated secrets, real RDP input, immutable lease permissions and narrow mounts verified\n'
