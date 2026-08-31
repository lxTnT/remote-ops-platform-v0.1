#!/usr/bin/env bash
set -Eeuo pipefail

# POC-only control.  The marker is read-only inside Guacamole; this script is
# the sole supported way to arm one deterministic next-START audit failure.
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
source "${SCRIPT_DIR}/common.sh"

[[ "$(id -u)" -eq 0 ]] || fail 'arm-audit-fault.sh must run as root'
[[ "$#" -eq 1 ]] || fail 'usage: arm-audit-fault.sh <ASCII-generation>'
generation="$1"
[[ "${generation}" =~ ^[A-Za-z0-9._-]{1,64}$ ]] \
  || fail 'generation must be 1..64 restricted ASCII characters'

require_env_file
require_command mktemp
require_command stat
require_command mv
require_command chmod
require_command chown
load_project_name
load_runtime_paths
audit_fault_dir="$(runtime_path FE012_04_POC_AUDIT_FAULT_HOST_PATH "$(env_value FE012_04_POC_AUDIT_FAULT_HOST_PATH)")"
[[ -d "${audit_fault_dir}" && ! -L "${audit_fault_dir}" ]] \
  || fail 'audit fault directory is missing or is a symlink'
[[ "$(stat -c '%u:%a' "${audit_fault_dir}")" == '0:555' ]] \
  || fail 'audit fault directory must be root-owned mode 0555'
marker="${audit_fault_dir}/generation"
[[ ! -L "${marker}" ]] || fail 'audit fault generation marker is a symlink'
temporary="$(mktemp "${marker}.tmp.XXXXXX")"
trap 'rm -f -- "${temporary}"' EXIT
umask 077
# Keep the marker byte-exact: the JVM consumes the restricted ASCII generation
# without treating a line terminator as part of the generation identity.
printf '%s' "${generation}" >"${temporary}"
chmod 0644 "${temporary}"
chown 0:0 "${temporary}"
mv -f -- "${temporary}" "${marker}"
trap - EXIT
printf 'RESULT: PASS\nREASON: one ASCII audit-fault generation armed atomically for the next file START\n'
