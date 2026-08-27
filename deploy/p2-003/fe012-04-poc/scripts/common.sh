#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
ROOT_DIR="$(cd -- "${SCRIPT_DIR}/.." && pwd -P)"
ENV_FILE="${ROOT_DIR}/.env"

fail() {
  printf 'RESULT: FAIL\nREASON: %s\n' "$*" >&2
  exit 1
}

info() { printf 'INFO: %s\n' "$*"; }

require_command() {
  command -v "$1" >/dev/null 2>&1 || fail "required command is missing: $1"
}

require_env_file() {
  [[ -f "${ENV_FILE}" && -r "${ENV_FILE}" ]] || fail 'copy .env.example to .env first'
}

env_value() {
  local key="$1" value
  value="$(awk -F= -v key="${key}" '$1 == key {sub(/^[^=]*=/, ""); print; exit}' "${ENV_FILE}")"
  [[ -n "${value}" ]] || fail "missing ${key} in .env"
  printf '%s' "${value}"
}

project_name=""
load_project_name() {
  project_name="$(env_value FE012_04_POC_COMPOSE_PROJECT_NAME)"
  [[ "${project_name}" =~ ^remote-ops-fe012-04-poc([a-z0-9-]*)$ ]] \
    || fail 'Compose project name must stay inside the FE012-04 POC namespace'
}

compose() {
  docker compose --project-directory "${ROOT_DIR}" --env-file "${ENV_FILE}" \
    --project-name "${project_name}" -f "${ROOT_DIR}/docker-compose.yml" "$@"
}

require_isolated_runtime() {
  require_command docker
  require_command awk
  require_env_file
  load_project_name
  docker info >/dev/null 2>&1 || fail 'Docker daemon is not accessible'
  docker compose version >/dev/null 2>&1 || fail 'Docker Compose plugin is unavailable'
}

exact_path() {
  local value="$1"
  case "${value}" in
    /*) realpath -m -- "${value}" ;;
    *) realpath -m -- "${ROOT_DIR}/${value}" ;;
  esac
}

assert_poc_resource_names() {
  local rendered="$1"
  grep -q 'remote-ops-fe012-04-poc-' <<<"${rendered}" \
    || fail 'rendered Compose resources are not POC namespaced'
  if grep -Eq 'remote-ops-p2-003|guac-mysql-data|guac-transfer|app-mysql-data' <<<"${rendered}"; then
    fail 'formal P2-003 resource name found in isolated POC Compose'
  fi
}
