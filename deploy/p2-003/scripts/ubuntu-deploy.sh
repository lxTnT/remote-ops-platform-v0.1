#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"
env_value() {
  local key="$1"
  awk -F= -v target="$key" '
    $0 !~ /^[[:space:]]*#/ && $1 == target {
      sub(/^[^=]*=/, "")
      print
      exit
    }
  ' "$ROOT_DIR/.env"
}
project_name="$(env_value COMPOSE_PROJECT_NAME)"
project_name="${project_name:-remote-ops-p2-003}"
COMPOSE=(docker compose --project-name "$project_name" --project-directory "$ROOT_DIR" --env-file "$ROOT_DIR/.env" -f "$ROOT_DIR/docker-compose.yml")

fail() { echo "RESULT: FAIL"; echo "REASON: $*"; exit 1; }
run_preflight() { bash "$ROOT_DIR/scripts/ubuntu-preflight.sh"; }

require_interactive_tty() {
  if [[ ! -t 0 || ! -t 1 ]]; then
    fail 'bootstrap-admin requires a real interactive TTY on stdin and stdout; run it manually from a company Ubuntu terminal; AI/automation may only run preflight or display this instruction and must not provide or enter a password'
  fi
}

reload_guacamole_catalog() {
  local guacamole_port
  guacamole_port="$(env_value GUACAMOLE_BIND_PORT)"
  guacamole_port="${guacamole_port:-8180}"

  # Recreate only Guacamole so its extension reloads the atomically replaced
  # catalog.  Never pull, build, recreate dependencies, or print catalog data.
  "${COMPOSE[@]}" up -d --pull never --no-build --no-deps --force-recreate guacamole

  local attempt
  for attempt in $(seq 1 60); do
    if "${COMPOSE[@]}" ps --status running --services guacamole | grep -Fxq guacamole && \
      http_proxy= https_proxy= all_proxy= HTTP_PROXY= HTTPS_PROXY= ALL_PROXY= \
      curl --noproxy '*' --silent --show-error --fail --max-time 3 \
        "http://127.0.0.1:${guacamole_port}/guacamole/" >/dev/null 2>&1; then
      echo "RESULT: PASS"
      echo "ACTION: reload-guacamole-catalog"
      echo "CHECK: guacamole-catalog-reloaded"
      return 0
    fi
    sleep 1
  done
  fail "Guacamole did not become healthy after catalog reload"
}

cleanup_empty_database_probe() {
  "${COMPOSE[@]}" --profile validation rm -sf \
    p2-003e-empty-validator p2-003e-empty-mysql >/dev/null 2>&1 || true
}

run_empty_database_probe() {
  cleanup_empty_database_probe
  if ! "${COMPOSE[@]}" --profile validation up -d --pull never --no-build \
    --no-deps --wait --wait-timeout 120 p2-003e-empty-mysql; then
    cleanup_empty_database_probe
    fail "disposable P2-003E MySQL 8.4 did not become healthy"
  fi
  local result=0
  "${COMPOSE[@]}" --profile validation run --rm --no-deps --pull never \
    p2-003e-empty-validator || result=$?
  cleanup_empty_database_probe
  (( result == 0 )) || fail "disposable migrated MySQL 8.4 empty-data probe failed"
  echo "RESULT: PASS"
  echo "CHECK: p2-003e-empty-mysql84-fail-closed"
}

load_images() {
  local image_dir="${OFFLINE_IMAGE_DIR:-$ROOT_DIR/offline-images}"
  [[ -d "$image_dir" ]] || fail "offline image directory is missing"
  shopt -s nullglob
  local archives=("$image_dir"/*.tar)
  (( ${#archives[@]} > 0 )) || fail "no offline image TAR files found"
  for archive in "${archives[@]}"; do
    echo "Loading offline image archive: $(basename "$archive")"
    docker load --input "$archive" >/dev/null || fail "docker load failed"
  done
  local source_commit
  source_commit="$(tr -d '[:space:]' < "$image_dir/SOURCE-COMMIT.txt")"
  bash "$ROOT_DIR/scripts/validate-image-provenance.sh" loaded "$image_dir/MANIFEST.json" "$source_commit" \
    || fail "loaded image provenance contract was rejected"
}

case "${1:-}" in
  bind-extension-jar)
    bash "$ROOT_DIR/scripts/bind-extension-jar.sh"
    ;;
  preflight) run_preflight ;;
  config) run_preflight; "${COMPOSE[@]}" config >/dev/null; echo "RESULT: PASS"; echo "ACTION: config" ;;
  load-images) run_preflight; load_images; echo "RESULT: PASS"; echo "ACTION: load-images" ;;
  deploy)
    run_preflight
    load_images
    "${COMPOSE[@]}" up -d --no-build --remove-orphans
    echo "RESULT: PASS"; echo "ACTION: deploy"
    ;;
  status)
    run_preflight
    "${COMPOSE[@]}" ps -a
    echo "RESULT: PASS"; echo "ACTION: status"
    ;;
  logs)
    run_preflight
    "${COMPOSE[@]}" logs --tail="${2:-100}" --no-color
    ;;
  validate)
    run_preflight
    bash "$ROOT_DIR/scripts/ubuntu-validate.sh"
    run_empty_database_probe
    ;;
  p2-003e-empty-db-test)
    run_preflight
    run_empty_database_probe
    ;;
  p2-003e-precheck)
    run_preflight
    bash "$ROOT_DIR/scripts/p2-003e-precheck.sh"
    ;;
  p2-003e-record-readiness)
    run_preflight
    bash "$ROOT_DIR/scripts/p2-003e-record-readiness.sh"
    ;;
  reload-guacamole-catalog)
    run_preflight
    reload_guacamole_catalog
    ;;
  bootstrap-admin)
    require_interactive_tty
    run_preflight
    "${COMPOSE[@]}" --profile admin run --rm --interactive --tty admin-cli
    ;;
  sync-now)
    run_preflight
    # Recreate the sole Feishu-egress member so all current .env values are in
    # force before the controlled run.  The command executes inside that same
    # persistent container; no second network member is created.
    "${COMPOSE[@]}" up -d --pull never --no-build --no-deps --force-recreate sync-worker
    "${COMPOSE[@]}" exec -T sync-worker /usr/local/bin/remote-ops-runtime-env \
      python -m app.tasks.feishu_sync
    ;;
  rollback)
    bash "$ROOT_DIR/scripts/rollback.sh" "${2:-${PREVIOUS_PACKAGE_DIR:-}}"
    ;;
  *)
    echo "Usage: $0 {bind-extension-jar|preflight|config|load-images|deploy|status|logs [N]|validate|p2-003e-empty-db-test|reload-guacamole-catalog|p2-003e-precheck|p2-003e-record-readiness|bootstrap-admin|sync-now|rollback [PREVIOUS_PACKAGE_DIR]}"
    exit 2
    ;;
esac
