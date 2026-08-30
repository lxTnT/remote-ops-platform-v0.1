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

# Prove the running Compose assembly before any browser handoff.  This catches
# a healthy-looking container set whose database/schema/JDBC startup is broken.
bash "${SCRIPT_DIR}/smoke-runtime-assembly.sh"

# Prove that loopback ports are owned by this exact Compose project's
# companion and Guacamole containers. A host-side proxy or stale listener
# must never be able to satisfy the following REST smoke by itself.
bash "${SCRIPT_DIR}/assert-runtime-ingress.sh"

# The runtime assembly gate cannot prove that Guacamole can authenticate the
# browser handoff.  Run the real HTTPS handoff -> token -> ROOT tree path while
# the isolated Compose stack is up; the smoke script never prints token/cookie
# material.
bash "${SCRIPT_DIR}/smoke-rest-tree.sh"
