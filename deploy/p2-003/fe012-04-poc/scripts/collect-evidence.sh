#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
source "${SCRIPT_DIR}/common.sh"

require_isolated_runtime
require_command date
result_dir="${ROOT_DIR}/runtime/results"
install -d -m 0750 "${result_dir}"
output="${result_dir}/fe012-04-sanitized-evidence.txt"

{
  printf 'FE012_04_POC_EVIDENCE=SANITIZED\n'
  printf 'COLLECTED_AT_UTC=%s\n' "$(date -u +'%Y-%m-%dT%H:%M:%SZ')"
  printf 'COMPOSE_PROJECT=%s\n' "${project_name}"
  printf 'SERVICE_STATUS_BEGIN\n'
  compose ps --all --format '{{.Service}}={{.State}}' 2>/dev/null \
    | sed -E 's/[^A-Za-z0-9_.=-]/_/g'
  printf 'SERVICE_STATUS_END\n'
  printf 'TARGET_IDENTIFIERS=REDACTED\n'
  printf 'CREDENTIALS=REDACTED\n'
  printf 'SCREEN_CONTENT=NOT_COLLECTED\n'
} >"${output}"
chmod 0600 "${output}"
printf 'RESULT: PASS\nEVIDENCE_FILE=runtime/results/fe012-04-sanitized-evidence.txt\n'
