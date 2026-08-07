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
}

case "${1:-}" in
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
    ;;
  p2-003e-precheck)
    run_preflight
    bash "$ROOT_DIR/scripts/p2-003e-precheck.sh"
    ;;
  bootstrap-admin)
    run_preflight
    "${COMPOSE[@]}" --profile admin run --rm admin-cli
    ;;
  sync-now)
    run_preflight
    "${COMPOSE[@]}" restart sync-worker
    echo "RESULT: PASS"
    echo "ACTION: sync-now"
    echo "NOTE: inspect sync-worker through the controlled status API or redacted company logs; do not copy source payloads or credentials"
    ;;
  rollback)
    bash "$ROOT_DIR/scripts/rollback.sh"
    ;;
  *)
    echo "Usage: $0 {preflight|config|load-images|deploy|status|logs [N]|validate|p2-003e-precheck|bootstrap-admin|sync-now|rollback}"
    exit 2
    ;;
esac
