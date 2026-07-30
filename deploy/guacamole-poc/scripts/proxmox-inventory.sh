#!/usr/bin/env bash
set -Eeuo pipefail

# Run directly on an authorized Proxmox shell. All calls are read-only and the
# output contains aggregate counts only: no node names, VM IDs/names, addresses,
# storage names, users, or tokens.

for command_name in pveversion pvesh jq; do
  command -v "${command_name}" >/dev/null 2>&1 || {
    printf 'ERROR: required command is missing: %s\n' "${command_name}" >&2
    exit 1
  }
done

nodes_json="$(pvesh get /nodes --output-format json)"
resources_json="$(pvesh get /cluster/resources --output-format json)"

printf 'Proxmox POC inventory (sanitized)\n'
printf 'collected_at_utc=%s\n' "$(date -u +'%Y-%m-%dT%H:%M:%SZ')"
printf 'pve_manager_version=%s\n' "$(pveversion | awk -F/ 'NR == 1 {print $2}')"
printf 'node_count=%s\n' "$(jq 'length' <<<"${nodes_json}")"
printf 'qemu_vm_count=%s\n' "$(jq '[.[] | select(.type == "qemu")] | length' <<<"${resources_json}")"
printf 'qemu_vm_running_count=%s\n' "$(jq '[.[] | select(.type == "qemu" and .status == "running")] | length' <<<"${resources_json}")"
printf 'qemu_vm_stopped_count=%s\n' "$(jq '[.[] | select(.type == "qemu" and .status == "stopped")] | length' <<<"${resources_json}")"
printf 'storage_resource_count=%s\n' "$(jq '[.[] | select(.type == "storage")] | length' <<<"${resources_json}")"
