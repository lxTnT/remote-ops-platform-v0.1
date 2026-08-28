#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
source "${SCRIPT_DIR}/common.sh"

require_isolated_runtime
require_command sha256sum
require_command python3
manifest="${ROOT_DIR}/images/IMAGE-MANIFEST.txt"
tarball="${ROOT_DIR}/images/remote-ops-fe012-04-poc-images.tar"
[[ -f "${manifest}" && ! -L "${manifest}" ]] || fail 'runtime image manifest is missing'
[[ -f "${tarball}" && ! -L "${tarball}" ]] || fail 'runtime image archive is missing; do not use a mutable tag'
manifest_value() {
  local key="$1" value
  value="$(awk -F= -v key="${key}" '$1 == key {sub(/^[^=]*=/, ""); print; exit}' "${manifest}")"
  [[ -n "${value}" ]] || fail "image manifest entry is missing: ${key}"
  printf '%s' "${value}"
}

[[ "$(manifest_value runtime-image-count)" == '4' ]] \
  || fail 'runtime image manifest must contain exactly four images'
[[ "$(manifest_value archive-format)" == 'canonical-docker-save-v1' ]] \
  || fail 'runtime image archive is not canonical-docker-save-v1'
expected_tar="$(manifest_value runtime-archive-sha256)"
[[ "${expected_tar}" =~ ^[0-9a-f]{64}$ ]] || fail 'runtime image archive SHA is invalid'
companion_image="$(manifest_value companion-image)"
companion_digest="$(manifest_value companion-image-digest)"
[[ "${companion_image}@${companion_digest}" =~ @sha256:[0-9a-f]{64}$ ]] \
  || fail 'companion image manifest reference is not digest pinned'
for toolchain_key in maven-image python-image; do
  toolchain_image="$(manifest_value "${toolchain_key}")"
  [[ "${toolchain_image}" =~ @sha256:[0-9a-f]{64}$ ]] \
    || fail "image manifest reference is not digest pinned: ${toolchain_image}"
done
[[ "${companion_image}" == "$(env_value FE012_04_POC_COMPANION_IMAGE)" ]] \
  || fail 'companion image name does not match .env'
[[ "${companion_digest}" == "$(env_value FE012_04_POC_COMPANION_IMAGE_DIGEST)" ]] \
  || fail 'companion image digest does not match .env'
actual_tar="$(sha256sum "${tarball}" | awk '{print $1}')"
[[ "${expected_tar}" == "${actual_tar}" ]] \
  || fail 'runtime image archive SHA does not match IMAGE-MANIFEST.txt'
docker load --input "${tarball}" >/dev/null || fail 'offline runtime image archive load failed'

for image_key in \
  FE012_04_POC_GUACAMOLE_IMAGE \
  FE012_04_POC_GUACD_IMAGE \
  FE012_04_POC_MYSQL_IMAGE \
  FE012_04_POC_COMPANION_IMAGE; do
  image="$(env_value "${image_key}")"
  digest="$(env_value "${image_key}_DIGEST")"
  [[ "${digest}" =~ ^sha256:[0-9a-f]{64}$ ]] \
    || fail "${image_key} digest is invalid"
  reference="${image}@${digest}"
  case "${image_key}" in
    FE012_04_POC_GUACAMOLE_IMAGE) manifest_key='guacamole-image' ;;
    FE012_04_POC_GUACD_IMAGE) manifest_key='guacd-image' ;;
    FE012_04_POC_MYSQL_IMAGE) manifest_key='mysql-image' ;;
    FE012_04_POC_COMPANION_IMAGE)
      [[ "$(manifest_value companion-image)" == "${image}" ]] \
        || fail 'companion image name does not match IMAGE-MANIFEST.txt'
      [[ "$(manifest_value companion-image-digest)" == "${digest}" ]] \
        || fail 'companion image digest does not match IMAGE-MANIFEST.txt'
      manifest_key=''
      ;;
  esac
  if [[ -n "${manifest_key}" ]]; then
    [[ "$(manifest_value "${manifest_key}")" == "${reference}" ]] \
      || fail "${image_key} does not match IMAGE-MANIFEST.txt"
  fi
  id_key="$(tr '[:upper:]_' '[:lower:]-' <<<"${image_key#FE012_04_POC_}")-id"
  expected_id="$(manifest_value "${id_key}")"
  [[ "${expected_id}" =~ ^sha256:[0-9a-f]{64}$ ]] \
    || fail "portable image ID is invalid: ${id_key}"
  python3 "${ROOT_DIR}/tools/verify_local_image.py" \
    --image "${image}" --expected-config-digest "${expected_id}" >/dev/null \
    || fail "loaded image does not match its portable image ID: ${image}"
done
printf 'RESULT: PASS\nREASON: verified archive loaded; four tagged images match portable config digests and linux/amd64\n'
