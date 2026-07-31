#!/usr/bin/env bash
set -Eeuo pipefail

fail() {
  printf 'RESULT: FAIL\nREASON: %s\n' "$1" >&2
  exit 1
}

root_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
env_file="$root_dir/.env"
compose_file="$root_dir/deploy/dev002/docker-compose.yml"

env_value() {
  local key="$1"
  awk -F= -v key="$key" '$1 == key {sub(/^[^=]*=/, ""); print; exit}' "$env_file"
}

check_dev002_isolation() {
  local project database app_database_url configured_volume
  project="${COMPOSE_PROJECT_NAME:-$(env_value COMPOSE_PROJECT_NAME)}"
  project="${project:-remote-ops-dev002}"
  database="${MYSQL_DATABASE:-$(env_value MYSQL_DATABASE)}"
  database="${database:-remote_ops_dev002}"
  app_database_url="${APP_DATABASE_URL:-$(env_value APP_DATABASE_URL)}"
  configured_volume="$(env_value MYSQL_VOLUME_NAME)"

  [[ "$project" != 'remote-ops-dev' ]] || fail 'refusing the P1 Compose project remote-ops-dev'
  [[ "$database" != 'remote_ops' ]] || fail 'refusing the P1 database remote_ops'
  [[ "$configured_volume" != 'mysql84-data' ]] || fail 'refusing the P1 volume mysql84-data'
  [[ ! "$app_database_url" =~ /remote_ops([?]|$) ]] || fail 'refusing an APP_DATABASE_URL for remote_ops'
  grep -Eq '^name:[[:space:]]+remote-ops-dev002$' "$compose_file" || fail 'DEV-002 Compose project default is not isolated'
  grep -Eq '^[[:space:]]+dev002-mysql84-data:$' "$compose_file" || fail 'DEV-002 volume default is not isolated'
  grep -Eq 'MYSQL_DATABASE: \$\{MYSQL_DATABASE:-remote_ops_dev002\}' "$compose_file" || fail 'DEV-002 database default is not isolated'
}

if [[ -f "$env_file" ]]; then
  check_dev002_isolation
fi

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
