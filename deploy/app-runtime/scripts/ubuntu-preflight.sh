#!/usr/bin/env bash
set -Eeuo pipefail

fail() { printf 'RESULT: FAIL\nREASON: %s\n' "$1" >&2; exit 1; }
root_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
env_file="$root_dir/.env"
compose_file="$root_dir/deploy/app-runtime/docker-compose.yml"

[[ -f /etc/os-release ]] || fail 'missing /etc/os-release'
# shellcheck disable=SC1091
. /etc/os-release
[[ "${ID:-}" == ubuntu && "${VERSION_ID:-}" == 24.04 ]] || fail "expected Ubuntu 24.04, found ${PRETTY_NAME:-unknown}"
for command_name in docker sha256sum unzip; do
  command -v "$command_name" >/dev/null 2>&1 || fail "missing command: $command_name"
done
docker info >/dev/null 2>&1 || fail 'Docker daemon is not available to the executing user'
docker compose version >/dev/null 2>&1 || fail 'Docker Compose v2 is not available'
[[ -f "$compose_file" ]] || fail 'missing app-runtime Compose file'
[[ -f "$env_file" ]] || fail '.env is missing; create it from deploy/app-runtime/.env.example with mode 600'
[[ "$(stat -c '%a' "$env_file")" == 600 ]] || fail '.env must have mode 600'
if grep -Eq '<controlled-|replace-with-controlled|local-development-only|local-root-development-only' "$env_file"; then
  fail 'controlled .env still contains placeholders'
fi
grep -Eq '^name:[[:space:]]+remote-ops-app$' "$compose_file" || fail 'application Compose project is not isolated'
grep -Eq '^[[:space:]]+app-mysql84-data:' "$compose_file" || fail 'application MySQL volume is not declared'
printf 'Ubuntu=%s\nDocker=%s\nCompose=%s\nRESULT: PASS\n' \
  "$PRETTY_NAME" "$(docker --version)" "$(docker compose version)"
