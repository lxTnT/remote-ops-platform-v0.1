#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
source "${SCRIPT_DIR}/common.sh"

require_isolated_runtime
rendered="$(compose config)" || fail 'Compose configuration cannot be rendered'
assert_poc_resource_names "${rendered}"
compose ps --all
printf 'RESULT: PASS\nREASON: status was read from the isolated Compose project only\n'
