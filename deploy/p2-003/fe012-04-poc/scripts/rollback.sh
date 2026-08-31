#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
source "${SCRIPT_DIR}/common.sh"

require_isolated_runtime
assert_runtime_paths
rendered="$(compose config)" || fail 'Compose configuration cannot be rendered'
assert_poc_resource_names "${rendered}"

audit_export_value() {
  awk -F= '$1 == "FE012_04_POC_AUDIT_EXPORT_HOST_PATH" {sub(/^[^=]*=/, ""); print; exit}' "${ENV_FILE}"
}

assert_export_destination() {
  local destination="$1" parent destination_real
  [[ -n "${destination}" && "${destination}" != *$'\r'* && "${destination}" != *$'\n'* ]] \
    || fail 'audit export destination must be explicit and contain no controls'
  [[ "${destination}" == /* ]] || fail 'audit export destination must be an absolute path'
  [[ "${destination}" != *'..'* ]] || fail 'audit export destination traversal is forbidden'
  parent="$(dirname -- "${destination}")"
  [[ -d "${parent}" && ! -L "${parent}" ]] \
    || fail 'audit export parent must be an existing non-symlink directory'
  destination_real="$(realpath -e -- "${parent}")/$(basename -- "${destination}")" \
    || fail 'audit export realpath failed'
  [[ "${destination_real}" != "${runtime_real}"/* && "${destination_real}" != "${ROOT_DIR}"/* \
      && "${destination_real}" != "${ROOT_DIR}" ]] \
    || fail 'audit export must not target package/runtime material'
  printf '%s' "${destination_real}"
}

remove_lease_contents() {
  local lease="$1" entry
  [[ -d "${lease}" && ! -L "${lease}" ]] || fail 'lease directory is not a real directory'
  while IFS= read -r -d '' entry; do
    [[ ! -L "${entry}" ]] || fail 'symlink found under transfer lease; refusing cleanup'
  done < <(find "${lease}" -mindepth 1 -print0)
  while IFS= read -r -d '' entry; do
    rm -rf -- "${entry}"
  done < <(find "${lease}" -mindepth 1 -maxdepth 1 -print0)
}

remove_generated_runtime() {
  local path lease
  for path in \
    "${runtime_root}/catalog/connection-catalog.properties" \
    "${runtime_root}/secrets/mysql_password" \
    "${runtime_root}/secrets/mysql_root_password" \
    "${runtime_root}/secrets/poc_redeem_secret" \
    "${runtime_root}/secrets/poc_activity_secret" \
    "${runtime_root}/ca/companion-ca.pem" \
    "${runtime_root}/ca/companion-key.pem" \
    "${runtime_root}/ca/guacamole-key.pem" \
    "${runtime_root}/audit/audit.jsonl" \
    "${runtime_root}/audit-fault/generation" \
    "${runtime_root}/input/rdp_host" \
    "${runtime_root}/input/rdp_username" \
    "${runtime_root}/input/rdp_password"; do
    [[ ! -L "${path}" ]] || fail "refusing to remove symlink: ${path}"
    rm -f -- "${path}"
  done
  while IFS= read -r -d '' lease; do
    [[ ! -L "${lease}" ]] || fail 'transfer lease is a symlink'
    remove_lease_contents "${lease}"
    rmdir -- "${lease}" || fail 'failed to remove opaque lease directory'
  done < <(find "${runtime_root}/transfer" -mindepth 1 -maxdepth 1 -type d -print0)
}

case "${1:-}" in
  --stop)
    compose down --remove-orphans
    printf 'RESULT: PASS\nREASON: isolated containers and networks stopped; runtime and named POC volume retained\n'
    ;;
  --remove-data)
    [[ "$(id -u)" -eq 0 ]] || fail 'rollback --remove-data must run as root'
    [[ "${CONFIRM_FE012_04_REMOVE_DATA:-}" == 'REMOVE-FE012-04-POC-DATA' ]] \
      || fail 'set the exact confirmation variable to remove POC data'
    export_value="$(audit_export_value)"
    export_path="$(assert_export_destination "${export_value}")"
    audit_path="${runtime_root}/audit/audit.jsonl"
    [[ -f "${audit_path}" && ! -L "${audit_path}" ]] || fail 'audit file must exist before data removal'
    export_tmp="$(mktemp "${export_path}.tmp.XXXXXX")"
    trap 'rm -f -- "${export_tmp}"' EXIT
    cp -- "${audit_path}" "${export_tmp}"
    chmod 0600 "${export_tmp}"
    mv -f -- "${export_tmp}" "${export_path}"
    trap - EXIT
    compose down --remove-orphans --volumes
    remove_generated_runtime
    printf 'RESULT: PASS\nREASON: POC containers/volume stopped, audit exported, generated runtime contents and opaque lease directories removed\nAUDIT_EXPORT=%s\n' "${export_path}"
    ;;
  *)
    printf 'RESULT: PASS\nACTION: DRY_RUN\nREASON: no changes made; use --stop or explicitly confirmed --remove-data\n'
    ;;
esac
