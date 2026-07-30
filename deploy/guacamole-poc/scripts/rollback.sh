#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=common.sh
source "${SCRIPT_DIR}/common.sh"

require_command docker
require_env_file

case "${1:-}" in
  --stop)
    info 'stopping and removing POC containers and network; database data is retained'
    compose down
    ;;
  --remove-data)
    [[ "${CONFIRM_REMOVE_POC_DATA:-}" == 'REMOVE-GUACAMOLE-POC-DATA' ]] || \
      die 'set CONFIRM_REMOVE_POC_DATA=REMOVE-GUACAMOLE-POC-DATA for irreversible volume deletion'
    info 'removing POC containers, network, and the named MySQL data volume'
    compose down --volumes
    ;;
  *)
    printf 'Dry run only. No changes made.\n'
    printf 'Use --stop to remove containers while retaining database data.\n'
    printf 'Use --remove-data with the explicit confirmation environment variable to delete POC data.\n'
    ;;
esac
