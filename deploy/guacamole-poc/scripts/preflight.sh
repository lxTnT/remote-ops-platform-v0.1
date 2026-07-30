#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=common.sh
source "${SCRIPT_DIR}/common.sh"

TARGETS_FILE="${1:-/etc/remote-ops-poc/targets.conf}"
failures=0
pending=0

pass() { printf 'PASS: %s\n' "$*"; }
fail() { printf 'FAIL: %s\n' "$*" >&2; failures=$((failures + 1)); }
pending() { printf 'PENDING: %s\n' "$*"; pending=$((pending + 1)); }

read_target() {
  local key="$1"
  local value
  value="$(awk -F= -v wanted="${key}" '$1 == wanted { sub(/^[^=]*=/, ""); print; exit }' "${TARGETS_FILE}")"
  [[ "${value}" =~ ^[A-Za-z0-9._-]+$ ]] || die "${key} is missing or contains unsupported characters"
  printf '%s' "${value}"
}

printf 'Guacamole POC read-only preflight\n'
printf 'UTC time: %s\n' "$(date -u +'%Y-%m-%dT%H:%M:%SZ')"

if [[ -r /etc/os-release ]]; then
  # Output only the product/version, never host identity or addresses.
  . /etc/os-release
  printf 'OS: %s %s\n' "${NAME:-unknown}" "${VERSION_ID:-unknown}"
else
  fail '/etc/os-release is unavailable'
fi

[[ "$(uname -m)" == "x86_64" ]] && pass 'x86_64 architecture' || fail 'x86_64 architecture is required'

for command_name in docker curl awk grep stat ss timeout openssl unzip zip rsync jq nc; do
  if command -v "${command_name}" >/dev/null 2>&1; then
    pass "command available: ${command_name}"
  else
    fail "command missing: ${command_name}"
  fi
done

if systemctl is-active --quiet qemu-guest-agent 2>/dev/null; then
  pass 'qemu-guest-agent is active'
else
  fail 'qemu-guest-agent is not active; verify the Proxmox VM Guest Agent device'
fi

if command -v docker >/dev/null 2>&1; then
  docker info >/dev/null 2>&1 && pass 'Docker daemon is accessible' || fail 'Docker daemon is not accessible'
  docker compose version >/dev/null 2>&1 && pass 'Docker Compose plugin is available' || fail 'Docker Compose plugin is unavailable'
fi

available_kib="$(df -Pk "${POC_DIR}" | awk 'NR == 2 {print $4}')"
if [[ "${available_kib}" =~ ^[0-9]+$ ]] && (( available_kib >= 10485760 )); then
  pass 'at least 10 GiB free for the minimal POC'
else
  fail 'less than 10 GiB free; production-sized transfer storage is not part of this minimal POC'
fi

if ss -ltnH | awk '{print $4}' | grep -Eq '(^|:)8080$'; then
  fail 'TCP port 8080 is already listening'
else
  pass 'TCP port 8080 is free'
fi

if timedatectl show -p NTPSynchronized --value 2>/dev/null | grep -qx yes; then
  pass 'system clock reports NTP synchronization'
else
  pending 'system clock does not report NTP synchronization; complete before final P0 acceptance'
fi

if [[ -r "${TARGETS_FILE}" ]]; then
  mode="$(stat -c '%a' "${TARGETS_FILE}")"
  [[ "${mode}" == "600" ]] && pass 'target file permissions are 600' || fail 'target file permissions must be 600'

  win_vm1="$(read_target WIN_VM1_HOST)"
  win_vm2="$(read_target WIN_VM2_HOST)"
  [[ "${win_vm1}" != "${win_vm2}" ]] && pass 'two distinct Windows targets are configured' || fail 'Windows targets must be distinct'

  for key in WIN_VM1_HOST WIN_VM2_HOST; do
    target="$(read_target "${key}")"
    if timeout 5 bash -c "</dev/tcp/${target}/3389" 2>/dev/null; then
      pass "${key} resolves and accepts TCP/3389"
    else
      fail "${key} does not accept TCP/3389 from Ubuntu"
    fi
  done
else
  fail "target file is not readable: ${TARGETS_FILE}"
fi

if (( failures > 0 )); then
  printf 'RESULT: FAIL (%d failed, %d pending)\n' "${failures}" "${pending}" >&2
  exit 1
fi
if (( pending > 0 )); then
  printf 'RESULT: PASS WITH PENDING (%d checks)\n' "${pending}"
else
  printf 'RESULT: PASS\n'
fi
