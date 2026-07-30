#!/usr/bin/env bash
set -Eeuo pipefail

# Sanitized, read-only inventory. Deliberately excludes host names, addresses,
# routes, DNS suffixes, users, environment variables, and configuration files.

printf 'Ubuntu POC inventory (sanitized)\n'
printf 'collected_at_utc=%s\n' "$(date -u +'%Y-%m-%dT%H:%M:%SZ')"
if [[ -r /etc/os-release ]]; then
  . /etc/os-release
  printf 'os=%s_%s\n' "${ID:-unknown}" "${VERSION_ID:-unknown}"
fi
printf 'architecture=%s\n' "$(uname -m)"
printf 'cpu_logical_count=%s\n' "$(getconf _NPROCESSORS_ONLN)"
awk '/MemTotal:/ {printf "memory_total_gib=%.1f\n", $2 / 1024 / 1024}' /proc/meminfo
df -Pk / | awk 'NR == 2 {printf "root_disk_total_gib=%.1f\nroot_disk_free_gib=%.1f\n", $2 / 1024 / 1024, $4 / 1024 / 1024}'
if command -v timedatectl >/dev/null 2>&1; then
  printf 'ntp_synchronized=%s\n' "$(timedatectl show -p NTPSynchronized --value 2>/dev/null || printf unknown)"
else
  printf 'ntp_synchronized=unknown\n'
fi
if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  printf 'docker_server_version=%s\n' "$(docker version --format '{{.Server.Version}}')"
  if docker compose version >/dev/null 2>&1; then
    printf 'docker_compose_version=%s\n' "$(docker compose version --short)"
  else
    printf 'docker_compose_version=unavailable\n'
  fi
else
  printf 'docker_server_version=unavailable\n'
  printf 'docker_compose_version=unavailable\n'
fi
