#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
source "${SCRIPT_DIR}/common.sh"

require_isolated_runtime
require_command python3
assert_runtime_paths
rendered="$(compose config)" || fail 'Compose configuration cannot be rendered'
assert_poc_resource_names "${rendered}"

python3 "${ROOT_DIR}/validator/fe012_04_validator.py" \
  --compose-file "${ROOT_DIR}/docker-compose.yml" \
  --report-template "${ROOT_DIR}/templates/POC-12-FIELDS.template.md" \
  --runtime-root "${runtime_root}"
