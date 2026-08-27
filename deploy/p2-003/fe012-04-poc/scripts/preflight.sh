#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
source "${SCRIPT_DIR}/common.sh"

require_isolated_runtime
require_command sha256sum
require_command stat
require_command find
assert_runtime_paths

rendered="$(compose config)" || fail 'Compose configuration cannot be rendered'
assert_poc_resource_names "${rendered}"
grep -q '127.0.0.1:' <<<"${rendered}" || fail 'Guacamole and companion must bind loopback only'
if grep -Eq '(^|[[:space:]])(0\.0\.0\.0|::):' <<<"${rendered}"; then
  fail 'public host binding is forbidden'
fi
if grep -Eq 'image:.*:(latest|main|dev)$' <<<"${rendered}"; then
  fail 'floating image tag is forbidden'
fi
grep -q 'build:' <<<"${rendered}" || fail 'isolated companion build is missing'
grep -q 'REMOTE_OPS_FE01204_POC_RUNTIME_ROOT' <<<"${rendered}" || fail 'Java POC runtime environment contract is missing'
grep -q 'REMOTE_OPS_FE01204_POC_REDEEM_ENDPOINT: https://' <<<"${rendered}" || fail 'Java POC redeem endpoint is not HTTPS'

for image in "guacamole/guacamole:$(env_value FE012_04_POC_GUACAMOLE_VERSION)" "guacamole/guacd:$(env_value FE012_04_POC_GUACAMOLE_VERSION)" "mysql:$(env_value FE012_04_POC_MYSQL_VERSION)"; do
  docker image inspect "$image" >/dev/null 2>&1 || fail "offline image is missing: $image"
done

guacd_uid="$(env_value FE012_04_POC_GUACD_UID)"
guacd_gid="$(env_value FE012_04_POC_GUACD_GID)"
[[ "${guacd_uid}" =~ ^[0-9]+$ && "${guacd_gid}" =~ ^[0-9]+$ ]] || fail 'guacd UID/GID must be numeric'
transfer_root="$(runtime_path FE012_04_POC_TRANSFER_ROOT_HOST_PATH "$(env_value FE012_04_POC_TRANSFER_ROOT_HOST_PATH)")"
root_mode="$(stat -c '%a' "$transfer_root")"
[[ "${root_mode}" == 555 ]] || fail 'transfer root must be mode 0555 so guacd cannot replace lease entries'
[[ "$(stat -c '%u' "$transfer_root")" == 0 ]] || fail 'transfer root must be owned by root'

lease_count=0
while IFS= read -r -d '' lease; do
  [[ ! -L "${lease}" ]] || fail 'lease directory is a symlink'
  name="$(basename "${lease}")"
  [[ "${name}" =~ ^[A-Za-z0-9_-]{24,64}$ ]] || fail 'lease directory name is not opaque'
  [[ "$(stat -c '%a' "${lease}")" == 700 ]] || fail 'lease directory must be mode 0700'
  [[ "$(stat -c '%u' "${lease}")" == "${guacd_uid}" ]] || fail 'lease directory owner does not match guacd UID'
  [[ "$(stat -c '%g' "${lease}")" == "${guacd_gid}" ]] || fail 'lease directory group does not match guacd GID'
  lease_count=$((lease_count + 1))
done < <(find "${transfer_root}" -mindepth 1 -maxdepth 1 -type d -print0)
[[ "${lease_count}" -ge 1 ]] || fail 'no pre-created opaque lease directory exists'

if grep -Eq '^FE012_04_POC_(MYSQL_PASSWORD|MYSQL_ROOT_PASSWORD|REDEEM_SECRET)=' "${ENV_FILE}"; then
  fail 'inline POC secret is forbidden in .env'
fi
if grep -Eiq '(deploy/p2-003/(extensions|runtime)|remote-ops-guacamole\.jar|guac-mysql-data)' "${ENV_FILE}"; then
  fail 'formal P2-003 material path is referenced by .env'
fi

printf 'RESULT: PASS\nREASON: isolated runtime realpaths, fixed lease permissions, offline images and Compose contract verified\n'
