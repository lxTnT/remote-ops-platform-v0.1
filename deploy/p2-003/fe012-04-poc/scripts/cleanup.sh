#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
source "${SCRIPT_DIR}/common.sh"

require_isolated_runtime
rendered="$(compose config)" || fail 'Compose configuration cannot be rendered'
assert_poc_resource_names "${rendered}"

case "${1:-}" in
  --stop|--remove-data)
    exec bash "${SCRIPT_DIR}/rollback.sh" "$1"
    ;;
  *)
    printf 'RESULT: PASS\nACTION: DRY_RUN\nREASON: cleanup requires an explicit --stop or --remove-data\n'
    ;;
esac
