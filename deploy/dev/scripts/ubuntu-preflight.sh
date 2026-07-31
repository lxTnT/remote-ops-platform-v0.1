#!/usr/bin/env bash
set -Eeuo pipefail

fail() {
  printf 'RESULT: FAIL\nREASON: %s\n' "$1" >&2
  exit 1
}

[[ -f /etc/os-release ]] || fail 'missing /etc/os-release'
# shellcheck disable=SC1091
. /etc/os-release
[[ "${ID:-}" == 'ubuntu' && "${VERSION_ID:-}" == '24.04' ]] || fail "expected Ubuntu 24.04, found ${PRETTY_NAME:-unknown}"

for command_name in docker sha256sum unzip; do
  command -v "$command_name" >/dev/null 2>&1 || fail "missing command: $command_name"
done

docker info >/dev/null 2>&1 || fail 'Docker daemon is not available to the executing user'
docker compose version >/dev/null 2>&1 || fail 'Docker Compose v2 is not available'

printf 'Ubuntu=%s\nDocker=%s\nCompose=%s\nRESULT: PASS\n' \
  "$PRETTY_NAME" "$(docker --version)" "$(docker compose version)"
