#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
source "${SCRIPT_DIR}/common.sh"

require_isolated_runtime
require_command sha256sum
manifest="${ROOT_DIR}/images/IMAGE-MANIFEST.txt"
tarball="${ROOT_DIR}/images/remote-ops-fe012-04-poc-companion.tar"
[[ -f "${manifest}" && ! -L "${manifest}" ]] || fail 'companion image manifest is missing'
[[ -f "${tarball}" && ! -L "${tarball}" ]] || fail 'companion image tar is missing; do not use a mutable tag'
manifest_value() {
  local key="$1" value
  value="$(awk -F= -v key="${key}" '$1 == key {sub(/^[^=]*=/, ""); print; exit}' "${manifest}")"
  [[ -n "${value}" ]] || fail "image manifest entry is missing: ${key}"
  printf '%s' "${value}"
}

companion_image="$(manifest_value companion-image)"
companion_digest="$(manifest_value companion-image-digest)"
expected_tar="$(manifest_value companion-tar-sha256)"
maven_image="$(manifest_value maven-image)"
python_image="$(manifest_value python-image)"
for fixed_image in "${companion_image}@${companion_digest}" "${maven_image}" "${python_image}"; do
  [[ "${fixed_image}" =~ @sha256:[0-9a-f]{64}$ ]] \
    || fail "image manifest reference is not digest pinned: ${fixed_image}"
done
[[ "${companion_image}" == "$(env_value FE012_04_POC_COMPANION_IMAGE)" ]] \
  || fail 'companion image name does not match .env'
[[ "${companion_digest}" == "$(env_value FE012_04_POC_COMPANION_IMAGE_DIGEST)" ]] \
  || fail 'companion image digest does not match .env'
actual_tar="$(sha256sum "${tarball}" | awk '{print $1}')"
[[ "${expected_tar}" == "${actual_tar}" ]] \
  || fail 'companion image tar SHA does not match IMAGE-MANIFEST.txt'
docker load --input "${tarball}" >/dev/null || fail 'offline companion image load failed'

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
  docker image inspect "${reference}" >/dev/null 2>&1 \
    || fail "offline image is not available at its recorded digest: ${image}@${digest}"
  platform="$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "${reference}")" \
    || fail "cannot inspect platform for ${reference}"
  [[ "${platform}" == 'linux/amd64' ]] || fail "offline image platform is not linux/amd64: ${reference}"
done
printf 'RESULT: PASS\nREASON: offline digest-pinned POC images loaded, platform-checked and verified\n'
