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

assert_non_root_identity() {
  local label="$1" uid="$2" gid="$3" uid_number gid_number
  [[ "${uid}" =~ ^[0-9]{1,10}$ && "${gid}" =~ ^[0-9]{1,10}$ ]] \
    || fail "${label} UID/GID must be positive numeric values"
  uid_number=$((10#${uid}))
  gid_number=$((10#${gid}))
  (( uid_number > 0 && uid_number <= 2147483647 \
      && gid_number > 0 && gid_number <= 2147483647 )) \
    || fail "${label} UID/GID must be non-root values between 1 and 2147483647"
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
runtime_root=""
runtime_real=""
load_project_name() {
  project_name="$(env_value FE012_04_POC_COMPOSE_PROJECT_NAME)"
  [[ "${project_name}" == remote-ops-fe012-04-poc-v0-5-5-rc3 ]] \
    || fail 'Compose project name must be the isolated FE012-04 v0.5.5-rc3 name'
}

compose() {
  docker compose --project-directory "${ROOT_DIR}" --env-file "${ENV_FILE}" \
    --project-name "${project_name}" -f "${ROOT_DIR}/docker-compose.yml" "$@"
}

require_isolated_runtime() {
  require_command docker
  require_command awk
  require_command realpath
  require_env_file
  load_project_name
  if ! docker info >/dev/null 2>&1; then
    printf 'LOCAL_RUNTIME_PENDING=PENDING\n'
    fail 'Docker daemon is not accessible'
  fi
  docker compose version >/dev/null 2>&1 || fail 'Docker Compose plugin is unavailable'
}

assert_relative_runtime_value() {
  local value="$1"
  [[ "${value}" != /* && "${value}" != [A-Za-z]:/* && "${value}" != [A-Za-z]:\\* && "${value}" != *'..'* ]] \
    || fail 'runtime host paths must be relative, single-root paths without traversal'
}

load_runtime_paths() {
  local value resolved
  value="$(env_value FE012_04_POC_RUNTIME_ROOT_HOST_PATH)"
  assert_relative_runtime_value "${value}"
  [[ "${value}" == runtime ]] || fail 'runtime host root must be exactly runtime'
  runtime_root="${ROOT_DIR}/${value}"
  [[ -d "${runtime_root}" && ! -L "${runtime_root}" ]] \
    || fail 'runtime root must be an existing non-symlink directory'
  runtime_real="$(realpath -e -- "${runtime_root}")" || fail 'runtime root realpath failed'
  [[ "${runtime_real}" == "${ROOT_DIR}/runtime" ]] \
    || fail 'runtime root must resolve inside this POC package'
}

runtime_path() {
  local key="$1" value="$2" expected resolved
  assert_relative_runtime_value "${value}"
  expected="${runtime_root}/${value#runtime/}"
  if [[ "${value}" == runtime ]]; then
    expected="${runtime_root}"
  elif [[ "${value}" != runtime/* ]]; then
    fail "${key} must be below runtime/"
  fi
  [[ -e "${expected}" && ! -L "${expected}" ]] \
    || fail "${key} is missing or is a symlink"
  resolved="$(realpath -e -- "${expected}")" || fail "${key} realpath failed"
  [[ "${resolved}" == "${expected}" || "${resolved}" == "${runtime_real}"/* ]] \
    || fail "${key} escapes runtime/"
  [[ "${resolved}" == "${expected}" ]] || fail "${key} contains a symlink"
  printf '%s' "${resolved}"
}

assert_runtime_paths() {
  local key path
  load_runtime_paths
  for key in \
    FE012_04_POC_EXTENSION_JAR_HOST_PATH \
    FE012_04_POC_CATALOG_HOST_PATH \
    FE012_04_POC_AUDIT_HOST_PATH \
    FE012_04_POC_TRANSFER_ROOT_HOST_PATH \
    FE012_04_POC_AUDIT_FAULT_HOST_PATH \
    FE012_04_POC_REDEEM_SECRET_HOST_PATH \
    FE012_04_POC_ACTIVITY_SECRET_HOST_PATH \
    FE012_04_POC_REDEEM_CA_HOST_PATH \
    FE012_04_POC_COMPANION_TLS_KEY_HOST_PATH \
    FE012_04_POC_GUACAMOLE_TLS_KEY_HOST_PATH; do
    path="$(runtime_path "${key}" "$(env_value "${key}")")"
    case "${key}" in
      FE012_04_POC_TRANSFER_ROOT_HOST_PATH|FE012_04_POC_AUDIT_FAULT_HOST_PATH) [[ -d "${path}" ]] || fail "${key} is not a directory" ;;
      FE012_04_POC_AUDIT_HOST_PATH) [[ -f "${path}" ]] || fail "${key} is not a file" ;;
      *) [[ -f "${path}" ]] || fail "${key} is not a file" ;;
    esac
  done
  path="$(runtime_path FE012_04_POC_INPUT_ROOT_HOST_PATH "$(env_value FE012_04_POC_INPUT_ROOT_HOST_PATH)")"
  [[ -d "${path}" ]] || fail 'POC input root is not a directory'
}

assert_generated_secret() {
  local key="$1" path value
  path="$(runtime_path "${key}" "$(env_value "${key}")")"
  [[ -f "${path}" && ! -L "${path}" ]] || fail "${key} is not a regular file"
  value="$(tr -d '\r\n' <"${path}")"
  [[ "${value}" =~ ^[0-9a-f]{64}$ ]] || fail "${key} is not a generated 256-bit secret"
  [[ "${value}" != *POC-FIXTURE* ]] || fail "${key} contains a fixture secret"
}

assert_poc_resource_names() {
  local rendered="$1"
  grep -q 'remote-ops-fe012-04-poc-' <<<"${rendered}" \
    || fail 'rendered Compose resources are not POC namespaced'
  if grep -Eq 'remote-ops-p2-003|guac-mysql-data|guac-transfer|app-mysql-data|remote-ops-guacamole.jar' <<<"${rendered}"; then
    fail 'formal P2-003 resource or JAR name found in isolated POC Compose'
  fi
  grep -q '^  companion:' <<<"${rendered}" || fail 'POC companion service is missing'
  grep -q '^  guacd:' <<<"${rendered}" || fail 'guacd service is missing'
  image_count="$(grep -c '^[[:space:]]*image:' <<<"${rendered}")"
  [[ "${image_count}" == 4 ]] || fail 'rendered Compose must contain four runtime images'
  if grep -Eiq 'image:.*:(latest|main|dev)([[:space:]]|$)' <<<"${rendered}"; then
    fail 'rendered Compose contains a floating runtime tag'
  fi
}
