#!/usr/bin/env bash
set -Eeuo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root_dir="$(cd "$script_dir/../../.." && pwd)"
compose_file="$root_dir/deploy/dev002/docker-compose.yml"
env_file="$root_dir/.env"
images_dir="$root_dir/images"
preflight_script="$script_dir/ubuntu-preflight.sh"
validate_script="$script_dir/ubuntu-validate.sh"
mysql_image='mysql:8.4'
backend_image=''
backend_image_tar=''
expected_project=''
expected_database=''

fail() {
  printf 'RESULT: FAIL\nREASON: %s\n' "$1" >&2
  exit 1
}

on_error() {
  local status=$?
  printf 'RESULT: FAIL\nREASON: command failed with exit %s\n' "$status" >&2
  exit "$status"
}

trap on_error ERR

usage() {
  cat <<'EOF'
Usage: ubuntu-deploy.sh [deploy|validate|status|down|help]

deploy    Run Ubuntu preflight, validate .env and offline images, load images,
          check Compose configuration, start MySQL 8.4 and wait for health.
validate  Run Ubuntu preflight and the explicit MySQL migration/rollback/
          backup-restore validation script.
status    Show Compose service status without changing data.
down      Stop the Compose project and preserve the MySQL data volume.
help      Show this help.
EOF
}

run_preflight() {
  [[ -x "$preflight_script" || -f "$preflight_script" ]] || fail "missing preflight script: $preflight_script"
  bash "$preflight_script"
}

check_env() {
  [[ -f "$env_file" ]] || fail '.env is missing; create it with company-only values and mode 600'
  [[ "$(stat -c '%a' "$env_file")" == '600' ]] || fail '.env must have mode 600'
  if grep -Eq 'local-development-only|local-root-development-only|<业务库密码>|<根密码>|<密码>|CHANGE_ME|change-me' "$env_file"; then
    fail 'example or placeholder passwords remain in .env'
  fi
  check_dev002_isolation
}

env_value() {
  local key="$1"
  awk -F= -v key="$key" '$1 == key {sub(/^[^=]*=/, ""); print; exit}' "$env_file"
}

check_dev002_isolation() {
  local app_database_url configured_volume
  expected_project="${COMPOSE_PROJECT_NAME:-$(env_value COMPOSE_PROJECT_NAME)}"
  expected_project="${expected_project:-remote-ops-dev002}"
  expected_database="${MYSQL_DATABASE:-$(env_value MYSQL_DATABASE)}"
  expected_database="${expected_database:-remote_ops_dev002}"
  app_database_url="${APP_DATABASE_URL:-$(env_value APP_DATABASE_URL)}"
  configured_volume="$(env_value MYSQL_VOLUME_NAME)"

  [[ "$expected_project" != 'remote-ops-dev' ]] || fail 'refusing the P1 Compose project remote-ops-dev'
  [[ "$expected_database" != 'remote_ops' ]] || fail 'refusing the P1 database remote_ops'
  [[ "$configured_volume" != 'mysql84-data' ]] || fail 'refusing the P1 volume mysql84-data'
  [[ ! "$app_database_url" =~ /remote_ops([?]|$) ]] || fail 'refusing an APP_DATABASE_URL for remote_ops'
}

compose() {
  docker compose --env-file "$env_file" -f "$compose_file" "$@"
}

check_compose_config() {
  compose --profile validation config --quiet
  local configured_images
  local configured_volumes
  configured_images="$(compose --profile validation config --images)"
  configured_volumes="$(compose --profile validation config --volumes)"
  grep -Fxq 'dev002-mysql84-data' <<<"$configured_volumes" || fail 'Compose does not select dev002-mysql84-data'
  ! grep -Fxq 'mysql84-data' <<<"$configured_volumes" || fail 'Compose selected the P1 volume mysql84-data'
  grep -Fxq "$mysql_image" <<<"$configured_images" || fail "Compose does not select $mysql_image"
  backend_image="$(awk '/^remote-ops\/backend-validator:/ {print; exit}' <<<"$configured_images")"
  [[ -n "$backend_image" ]] || fail 'Compose does not select a backend-validator image'
  grep -Fxq "$backend_image" <<<"$configured_images" || fail "Compose does not select $backend_image"
  backend_image_tar="backend-validator-${backend_image##*:}.tar"
}

check_image_platform() {
  local image="$1"
  local platform
  platform="$(docker image inspect "$image" --format '{{.Os}}/{{.Architecture}}')"
  [[ "$platform" == 'linux/amd64' ]] || fail "$image platform is $platform, expected linux/amd64"
}

load_offline_images() {
  [[ -n "$backend_image" && -n "$backend_image_tar" ]] || fail 'backend image was not resolved from Compose'
  [[ -d "$images_dir" ]] || fail "missing offline images directory: $images_dir"
  [[ -f "$images_dir/IMAGE-BUNDLE-MANIFEST.md" ]] || fail 'missing IMAGE-BUNDLE-MANIFEST.md'
  [[ -f "$images_dir/IMAGE-BUNDLE-SHA256SUMS.txt" ]] || fail 'missing IMAGE-BUNDLE-SHA256SUMS.txt'
  [[ -f "$images_dir/IMAGE-BUNDLE-SOURCE-COMMIT.txt" ]] || fail 'missing IMAGE-BUNDLE-SOURCE-COMMIT.txt'
  [[ -f "$root_dir/SOURCE-COMMIT.txt" ]] || fail 'missing root SOURCE-COMMIT.txt'
  [[ -f "$images_dir/mysql-8.4.tar" ]] || fail 'missing mysql-8.4.tar'
  [[ -f "$images_dir/$backend_image_tar" ]] || fail "missing $backend_image_tar"
  cmp -s "$images_dir/IMAGE-BUNDLE-SOURCE-COMMIT.txt" "$root_dir/SOURCE-COMMIT.txt" || fail 'image and package source commits differ'

  (cd "$images_dir" && sha256sum -c IMAGE-BUNDLE-SHA256SUMS.txt)
  docker load --input "$images_dir/mysql-8.4.tar"
  docker load --input "$images_dir/$backend_image_tar"
  check_image_platform "$mysql_image"
  check_image_platform "$backend_image"
}

wait_for_mysql() {
  local container_id health
  container_id="$(compose ps -q mysql)"
  [[ -n "$container_id" ]] || fail 'MySQL container was not created'
  local actual_project
  actual_project="$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}}' "$container_id")"
  [[ "$actual_project" == "$expected_project" ]] || fail "unexpected Compose project: $actual_project"
  [[ "$actual_project" != 'remote-ops-dev' ]] || fail 'refusing the P1 Compose project remote-ops-dev'
  health='starting'
  for _ in $(seq 1 60); do
    health="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}starting{{end}}' "$container_id")"
    [[ "$health" == 'healthy' ]] && return 0
    sleep 2
  done
  fail "MySQL healthcheck did not reach healthy: $health"
}

deploy() {
  run_preflight
  check_env
  check_compose_config
  load_offline_images
  compose up -d mysql
  wait_for_mysql
  printf 'ACTION: deploy\nRESULT: PASS\n'
}

validate() {
  run_preflight
  check_env
  [[ -x "$validate_script" || -f "$validate_script" ]] || fail "missing validation script: $validate_script"
  bash "$validate_script"
  printf 'ACTION: validate\nRESULT: PASS\n'
}

status() {
  run_preflight
  check_env
  compose ps
  printf 'ACTION: status\nRESULT: PASS\n'
}

down() {
  run_preflight
  check_env
  compose down
  printf 'ACTION: down\nRESULT: PASS\nNOTE: dev002-mysql84-data volume was preserved\n'
}

case "${1:-deploy}" in
  deploy) deploy ;;
  validate) validate ;;
  status) status ;;
  down) down ;;
  help|-h|--help) usage ;;
  *) fail "unknown subcommand: $1 (use help)" ;;
esac
