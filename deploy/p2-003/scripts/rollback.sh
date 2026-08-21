#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

fail() {
  echo "RESULT: FAIL"
  echo "REASON: explicit previous approved package is required"
  exit 1
}

[[ -f .env ]] || fail
command -v realpath >/dev/null 2>&1 || fail

previous_package_dir="${1:-${PREVIOUS_PACKAGE_DIR:-}}"
[[ -n "$previous_package_dir" ]] || fail
previous_package_dir="$(realpath -e "$previous_package_dir")" || fail
current_package_dir="$(realpath -e "$ROOT_DIR/../..")" || fail
[[ "$previous_package_dir" != "$current_package_dir" ]] || fail
previous_root="$previous_package_dir/deploy/p2-003"
[[ -d "$previous_root" ]] || fail
[[ -f "$previous_root/scripts/bind-extension-jar.sh" ]] || fail
[[ -f "$previous_root/scripts/ubuntu-deploy.sh" ]] || fail

# Stop the current package before entering the explicitly selected approved
# package. Named volumes are intentionally retained for database, audit,
# outbox, release-fence and retry state.
COMPOSE=(docker compose --project-directory "$ROOT_DIR" --env-file "$ROOT_DIR/.env" -f "$ROOT_DIR/docker-compose.yml")
"${COMPOSE[@]}" down --remove-orphans

(
  cd "$previous_root"
  bash ./scripts/bind-extension-jar.sh
  bash ./scripts/ubuntu-deploy.sh deploy
  bash ./scripts/ubuntu-deploy.sh status
  bash ./scripts/ubuntu-deploy.sh validate
)

echo "RESULT: PASS"
echo "ACTION: rollback"
echo "NOTE: named volumes were retained; previous approved package was selected explicitly"
