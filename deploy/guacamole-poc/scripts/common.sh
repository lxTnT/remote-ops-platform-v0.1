#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
POC_DIR="$(cd -- "${SCRIPT_DIR}/.." && pwd)"

die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

info() {
  printf 'INFO: %s\n' "$*"
}

require_command() {
  command -v "$1" >/dev/null 2>&1 || die "required command is missing: $1"
}

compose() {
  docker compose --project-directory "${POC_DIR}" --env-file "${POC_DIR}/.env" "$@"
}

require_env_file() {
  [[ -f "${POC_DIR}/.env" ]] || die "copy .env.example to .env and populate random secrets"
  [[ ! -L "${POC_DIR}/.env" ]] || die ".env must not be a symbolic link"
  local mode
  mode="$(stat -c '%a' "${POC_DIR}/.env")"
  [[ "${mode}" == "600" ]] || die ".env permissions must be 600 (current: ${mode})"
  if grep -Eq 'REPLACE_WITH|CHANGE_ME|PASSWORD=' "${POC_DIR}/.env"; then
    die ".env contains a placeholder or password; secrets belong in runtime/secrets"
  fi
}
