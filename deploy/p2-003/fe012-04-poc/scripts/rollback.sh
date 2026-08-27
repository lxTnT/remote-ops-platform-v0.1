#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
source "${SCRIPT_DIR}/common.sh"

require_isolated_runtime
rendered="$(compose config)" || fail 'Compose configuration cannot be rendered'
assert_poc_resource_names "${rendered}"

case "${1:-}" in
  --stop)
    compose down --remove-orphans
    printf 'RESULT: PASS\nREASON: isolated containers and network removed; named POC volumes retained\n'
    ;;
  --remove-data)
    [[ "${CONFIRM_FE012_04_REMOVE_DATA:-}" == 'REMOVE-FE012-04-POC-DATA' ]] \
      || fail 'set the exact confirmation variable to remove POC volumes'
    compose down --remove-orphans --volumes
    printf 'RESULT: PASS\nREASON: isolated containers, networks and named POC volumes removed\n'
    ;;
  *)
    printf 'RESULT: PASS\nACTION: DRY_RUN\nREASON: no changes made; use --stop or explicitly confirmed --remove-data\n'
    ;;
esac
