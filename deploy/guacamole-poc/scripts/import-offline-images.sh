#!/usr/bin/env bash
set -Eeuo pipefail

bundle_dir="${1:-}"
[[ -n "${bundle_dir}" ]] || {
  printf 'Usage: %s /path/to/extracted-image-bundle\n' "$0" >&2
  exit 2
}
bundle_dir="$(cd -- "${bundle_dir}" && pwd)"
checksums="${bundle_dir}/IMAGE-SHA256SUMS.txt"

for command_name in docker sha256sum awk; do
  command -v "${command_name}" >/dev/null 2>&1 || {
    printf 'ERROR: required command is missing: %s\n' "${command_name}" >&2
    exit 1
  }
done

[[ -f "${checksums}" ]] || {
  printf 'ERROR: missing IMAGE-SHA256SUMS.txt\n' >&2
  exit 1
}

expected_files=(
  'images/guacamole-guacamole_1.6.0_linux-amd64.tar'
  'images/guacamole-guacd_1.6.0_linux-amd64.tar'
  'images/mysql_8.0_linux-amd64.tar'
)

for relative_path in "${expected_files[@]}"; do
  [[ -f "${bundle_dir}/${relative_path}" ]] || {
    printf 'ERROR: missing image archive: %s\n' "${relative_path}" >&2
    exit 1
  }
done

printf 'Verifying individual image archive checksums...\n'
(cd "${bundle_dir}" && sha256sum --check --strict IMAGE-SHA256SUMS.txt)

for relative_path in "${expected_files[@]}"; do
  printf 'Loading %s...\n' "${relative_path}"
  docker load --input "${bundle_dir}/${relative_path}"
done

for image in 'guacamole/guacamole:1.6.0' 'guacamole/guacd:1.6.0' 'mysql:8.0'; do
  platform="$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "${image}")"
  [[ "${platform}" == 'linux/amd64' ]] || {
    printf 'ERROR: unexpected platform for %s: %s\n' "${image}" "${platform}" >&2
    exit 1
  }
  printf 'PASS: loaded %s (%s)\n' "${image}" "${platform}"
done

printf 'RESULT: PASS\n'
