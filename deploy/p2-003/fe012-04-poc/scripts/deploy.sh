#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
source "${SCRIPT_DIR}/common.sh"

require_isolated_runtime
bash "${SCRIPT_DIR}/prepare.sh"
bash "${SCRIPT_DIR}/preflight.sh"

compose up -d --force-recreate mysql guacd companion guacamole
compose ps
printf 'RESULT: PASS\nREASON: only FE012-04 isolated POC services were started\n'
