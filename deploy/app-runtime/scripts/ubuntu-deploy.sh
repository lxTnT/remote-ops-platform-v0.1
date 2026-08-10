#!/usr/bin/env bash
set -Eeuo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root_dir="$(cd "$script_dir/../../.." && pwd)"
compose_file="$root_dir/deploy/app-runtime/docker-compose.yml"
env_file="$root_dir/.env"
images_dir="$root_dir/images"
preflight_script="$script_dir/ubuntu-preflight.sh"
api_image=''
api_tar=''

fail() { printf 'RESULT: FAIL\nREASON: %s\n' "$1" >&2; exit 1; }
on_error() { local status=$?; printf 'RESULT: FAIL\nREASON: command failed with exit %s\n' "$status" >&2; exit "$status"; }
trap on_error ERR

usage() {
  cat <<'EOF'
Usage: ubuntu-deploy.sh [preflight|deploy|migrate|validate|status|bootstrap-admin|rollback|down|help]

preflight  Check Ubuntu, Docker, Compose, protected .env and package boundaries.
deploy     Verify/load offline images, start MySQL, migrate, then start API/sync.
migrate    Apply Alembic head without changing application service state.
validate   Check service health, API liveness and Alembic current revision.
status     Show service status (read-only).
bootstrap-admin  Interactively create the first admin on an empty database.
rollback   Stop API/sync and downgrade only when ROLLBACK_TARGET is explicitly set.
down       Stop services and preserve app-mysql84-data.
EOF
}

compose() { docker compose --env-file "$env_file" -f "$compose_file" "$@"; }
run_preflight() { bash "$preflight_script"; }

check_compose() {
  compose config --quiet
  local images volumes
  images="$(compose config --images)"
  volumes="$(compose config --volumes)"
  grep -Fxq 'mysql:8.4' <<<"$images" || fail 'Compose does not select mysql:8.4'
  api_image="$(awk '/^remote-ops\/api:/ {print; exit}' <<<"$images")"
  [[ -n "$api_image" ]] || fail 'Compose does not select an API image'
  grep -Fxq 'app-mysql84-data' <<<"$volumes" || fail 'Compose does not select app-mysql84-data'
  api_tar="api-${api_image##*:}.tar"
}

check_image_platform() {
  local platform
  platform="$(docker image inspect "$1" --format '{{.Os}}/{{.Architecture}}')"
  [[ "$platform" == linux/amd64 ]] || fail "$1 platform is $platform, expected linux/amd64"
}

load_images() {
  [[ -d "$images_dir" ]] || fail "missing images directory: $images_dir"
  [[ -f "$images_dir/IMAGE-BUNDLE-SHA256SUMS.txt" ]] || fail 'missing image bundle checksums'
  [[ -f "$images_dir/IMAGE-BUNDLE-SOURCE-COMMIT.txt" ]] || fail 'missing image source commit'
  [[ -f "$images_dir/mysql-8.4.tar" ]] || fail 'missing mysql-8.4.tar'
  [[ -f "$images_dir/$api_tar" ]] || fail "missing $api_tar"
  (cd "$images_dir" && sha256sum -c IMAGE-BUNDLE-SHA256SUMS.txt)
  docker load --input "$images_dir/mysql-8.4.tar" >/dev/null
  docker load --input "$images_dir/$api_tar" >/dev/null
  check_image_platform mysql:8.4
  check_image_platform "$api_image"
}

wait_healthy() {
  local service="$1" container health='starting'
  container="$(compose ps -q "$service")"
  [[ -n "$container" ]] || fail "$service container was not created"
  for _ in $(seq 1 60); do
    health="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}starting{{end}}' "$container")"
    [[ "$health" == healthy ]] && return 0
    sleep 2
  done
  fail "$service healthcheck did not reach healthy: $health"
}

migrate() {
  compose run --rm api alembic -c alembic.ini upgrade head
}

deploy() {
  run_preflight; check_compose; load_images
  compose up -d mysql; wait_healthy mysql
  migrate
  compose up -d api sync-worker
  wait_healthy api
  printf 'ACTION: deploy\nRESULT: PASS\n'
}

validate() {
  run_preflight; check_compose
  compose ps
  wait_healthy mysql; wait_healthy api
  compose exec -T api python -c "import urllib.request; r=urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=5); assert r.status == 200"
  compose exec -T api alembic -c alembic.ini current
  printf 'ACTION: validate\nRESULT: PASS\nNOTE: Feishu real-tenant sync remains pending until controlled credentials/network are supplied\n'
}

status() { run_preflight; compose ps; printf 'ACTION: status\nRESULT: PASS\n'; }

require_interactive_tty() {
  if [[ ! -t 0 || ! -t 1 ]]; then
    fail 'bootstrap-admin requires a real interactive TTY on stdin and stdout; run it manually from a company Ubuntu terminal; AI/automation may only run preflight or display this instruction and must not provide or enter a password'
  fi
}

bootstrap_admin() {
  require_interactive_tty
  run_preflight
  compose exec --interactive --tty api python -m app.cli bootstrap-admin --username admin
}

rollback() {
  run_preflight
  [[ -n "${ROLLBACK_TARGET:-}" ]] || fail 'set ROLLBACK_TARGET explicitly; no destructive downgrade is performed by default'
  compose stop sync-worker api || true
  compose run --rm api alembic -c alembic.ini downgrade "$ROLLBACK_TARGET"
  printf 'ACTION: rollback\nRESULT: PASS\nTARGET: %s\nNOTE: MySQL volume preserved\n' "$ROLLBACK_TARGET"
}

down() { run_preflight; compose down; printf 'ACTION: down\nRESULT: PASS\nNOTE: app-mysql84-data volume preserved\n'; }

case "${1:-deploy}" in
  preflight) run_preflight ;;
  deploy) deploy ;;
  migrate) run_preflight; check_compose; migrate; printf 'ACTION: migrate\nRESULT: PASS\n' ;;
  validate) validate ;;
  status) status ;;
  bootstrap-admin) bootstrap_admin ;;
  rollback) rollback ;;
  down) down ;;
  help|-h|--help) usage ;;
  *) fail "unknown subcommand: $1 (use help)" ;;
esac
