#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=common.sh
source "${SCRIPT_DIR}/common.sh"

require_command docker
require_env_file

evidence_dir="${POC_DIR}/evidence"
install -d -m 0700 "${evidence_dir}"
output="${evidence_dir}/technical-evidence.txt"

{
  printf 'Guacamole POC technical evidence (sanitized)\n'
  printf 'collected_at_utc=%s\n' "$(date -u +'%Y-%m-%dT%H:%M:%SZ')"
  printf 'os_version='
  if [[ -r /etc/os-release ]]; then
    . /etc/os-release
    printf '%s_%s\n' "${ID:-unknown}" "${VERSION_ID:-unknown}"
  else
    printf 'unknown\n'
  fi
  printf 'architecture=%s\n' "$(uname -m)"
  printf 'docker_version=%s\n' "$(docker version --format '{{.Server.Version}}')"
  printf 'compose_version=%s\n' "$(docker compose version --short)"
  printf '\nresolved_images:\n'
  compose images --format json | sed -E 's/"ID":"[^"]+"/"ID":"REDACTED"/g'
  printf '\nservice_state:\n'
  for service in mysql guacd guacamole; do
    container_id="$(compose ps -q "${service}")"
    running=false
    health=not-configured
    if [[ -n "${container_id}" ]]; then
      running="$(docker inspect -f '{{.State.Running}}' "${container_id}")"
      health="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}not-configured{{end}}' "${container_id}")"
    fi
    printf '%s running=%s health=%s\n' "${service}" "${running}" "${health}"
  done
  printf '\nnetwork_exposure:\n'
  printf 'guacamole=%s\n' "$(compose port guacamole 8080 2>/dev/null | sed -E 's/[0-9]+$/PORT/')"
  printf 'guacd=not-published\n'
  printf 'mysql=not-published\n'
  printf '\nverification:\n'
  "${SCRIPT_DIR}/verify.sh"
} >"${output}"

chmod 0600 "${output}"
printf 'WROTE: %s\n' "${output}"
printf 'Review the file manually before moving it off the company network.\n'
