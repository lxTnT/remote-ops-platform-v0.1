#!/usr/bin/env bash
# Shared flat-v2/explicit-legacy path resolution for deployed shell consumers.
# The helper prints only fixed identity fields; failures are fixed-code exits.

layout_script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
layout_helper="$layout_script_dir/runtime-layout.py"
if [[ ! -r "$layout_helper" ]]; then
  echo 'RUNTIME_LAYOUT_ERROR=HELPER_MISSING' >&2
  return 1 2>/dev/null || exit 1
fi
layout_json="$(python3 "$layout_helper" --allow-legacy "$layout_script_dir")" || return 1 2>/dev/null || exit 1
layout_value() {
  python3 - "$1" "$layout_json" <<'PY'
import json
import sys
value = json.loads(sys.argv[2]).get(sys.argv[1])
if value is None:
    raise SystemExit(1)
print(value)
PY
}
LAYOUT_PACKAGE_ROOT="$(layout_value root)" || return 1 2>/dev/null || exit 1
LAYOUT_RUNTIME_ROOT="$(layout_value runtime_root)" || return 1 2>/dev/null || exit 1
LAYOUT_SCRIPT_ROOT="$(layout_value script_root)" || return 1 2>/dev/null || exit 1
LAYOUT_ENV_FILE="$LAYOUT_RUNTIME_ROOT/.env"
LAYOUT_COMPOSE_FILE="$LAYOUT_RUNTIME_ROOT/docker-compose.yml"
LAYOUT_IMAGE_DIR="$LAYOUT_RUNTIME_ROOT/offline-images"
