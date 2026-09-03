#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
source "${SCRIPT_DIR}/common.sh"

require_isolated_runtime
require_command openssl
require_command install
require_command stat
require_command awk
require_command cmp
[[ "$(id -u)" -eq 0 ]] || fail 'prepare.sh must run as root to establish fixed runtime ownership'
load_runtime_paths

runtime_dir="${runtime_root}"
catalog_dir="${runtime_dir}/catalog"
secret_dir="${runtime_dir}/secrets"
ca_dir="${runtime_dir}/ca"
audit_dir="${runtime_dir}/audit"
audit_fault_dir="$(runtime_path FE012_04_POC_AUDIT_FAULT_HOST_PATH "$(env_value FE012_04_POC_AUDIT_FAULT_HOST_PATH)")"
transfer_root="${runtime_dir}/transfer"
input_root="$(runtime_path FE012_04_POC_INPUT_ROOT_HOST_PATH "$(env_value FE012_04_POC_INPUT_ROOT_HOST_PATH)")"
guacd_uid="$(env_value FE012_04_POC_GUACD_UID)"
guacd_gid="$(env_value FE012_04_POC_GUACD_GID)"
guacamole_uid="$(env_value FE012_04_POC_GUACAMOLE_UID)"
guacamole_gid="$(env_value FE012_04_POC_GUACAMOLE_GID)"
assert_non_root_identity "guacd" "${guacd_uid}" "${guacd_gid}"
assert_non_root_identity "Guacamole" "${guacamole_uid}" "${guacamole_gid}"

for path in "${catalog_dir}" "${secret_dir}" "${ca_dir}" "${audit_dir}" "${audit_fault_dir}" "${transfer_root}"; do
  [[ -d "${path}" && ! -L "${path}" ]] || fail "runtime directory is not a real directory: ${path}"
done
[[ -d "${input_root}" && ! -L "${input_root}" ]] || fail 'runtime input root is not a real directory'

read_input() {
  local key="$1" value path line_count
  path="$(runtime_path "${key}" "$(env_value "${key}")")"
  [[ -f "${path}" && ! -L "${path}" ]] || fail "missing input file: ${key}"
  line_count="$(wc -l <"${path}")"
  [[ "${line_count}" -le 1 ]] || fail "input file must contain one line: ${key}"
  if LC_ALL=C grep -q $'\r' "${path}"; then
    fail "input file contains CR: ${key}"
  fi
  value="$(tr -d '\n' <"${path}")"
  [[ -n "${value}" ]] || fail "input file is empty: ${key}"
  if printf '%s' "${value}" | LC_ALL=C grep -q '[[:cntrl:]]'; then
    fail "input file contains a control character: ${key}"
  fi
  printf '%s' "${value}"
}

rdp_host="$(read_input FE012_04_POC_RDP_HOST_FILE)"
rdp_username="$(read_input FE012_04_POC_RDP_USERNAME_FILE)"
rdp_password="$(read_input FE012_04_POC_RDP_PASSWORD_FILE)"
for input_file in \
  "$(runtime_path FE012_04_POC_RDP_HOST_FILE "$(env_value FE012_04_POC_RDP_HOST_FILE)")" \
  "$(runtime_path FE012_04_POC_RDP_USERNAME_FILE "$(env_value FE012_04_POC_RDP_USERNAME_FILE)")" \
  "$(runtime_path FE012_04_POC_RDP_PASSWORD_FILE "$(env_value FE012_04_POC_RDP_PASSWORD_FILE)")"; do
  chmod 0600 "${input_file}"
done
[[ "${rdp_host}" =~ ^[A-Za-z0-9][A-Za-z0-9._:-]{0,253}$ ]] \
  || fail 'RDP host must be a real hostname or address without path syntax'
case "${rdp_host,,}" in
  *synthetic*|*.invalid|localhost|127.*|0.0.0.0|::1)
    fail 'synthetic or loopback RDP host is forbidden'
    ;;
esac
[[ "${rdp_username}" =~ ^[A-Za-z0-9._@-]{1,128}$ ]] \
  || fail 'RDP username contains unsupported characters'
[[ "${#rdp_password}" -le 1024 ]] || fail 'RDP password is too long'

escape_property() {
  printf '%s' "$1" | sed -e 's/[\\:=]/\\&/g' -e 's/^ /\\ /'
}

write_atomic() {
  local target="$1" value="$2" temporary
  [[ ! -L "${target}" ]] || fail "refusing to replace symlink: ${target}"
  temporary="$(mktemp "${target}.tmp.XXXXXX")"
  trap 'rm -f -- "${temporary}"' RETURN
  umask 077
  printf '%s\n' "${value}" >"${temporary}"
  chmod 0600 "${temporary}"
  mv -f -- "${temporary}" "${target}"
  trap - RETURN
}

write_random_secret() {
  local target="$1" value
  if [[ -e "${target}" ]]; then
    [[ ! -L "${target}" && -f "${target}" ]] || fail 'secret path is not a regular file'
    value="$(tr -d '\r\n' <"${target}")"
    [[ "${value}" =~ ^[0-9a-f]{64}$ ]] || fail 'secret must be a generated 256-bit value'
    return
  fi
  value="$(openssl rand -hex 32)" || fail 'CSPRNG secret generation failed'
  write_atomic "${target}" "${value}"
}

write_random_secret "${secret_dir}/mysql_password"
write_random_secret "${secret_dir}/mysql_root_password"
write_random_secret "${secret_dir}/poc_redeem_secret"
write_random_secret "${secret_dir}/poc_activity_secret"

# Local Compose file secrets are bind-mounted and preserve the source file's
# ownership/mode. Keep the root password root-only, while the three secrets
# consumed by non-root POC containers are readable only by the fixed guacd
# group (Guacamole receives that group through group_add).
chown 0:0 "${secret_dir}/mysql_root_password"
chmod 0600 "${secret_dir}/mysql_root_password"
for shared_secret in \
  "${secret_dir}/mysql_password" \
  "${secret_dir}/poc_redeem_secret" \
  "${secret_dir}/poc_activity_secret"; do
  chown "0:${guacd_gid}" "${shared_secret}"
  chmod 0440 "${shared_secret}"
done

assert_tls_names() {
  local san
  san="$(openssl x509 -in "${ca_dir}/companion-ca.pem" -noout -ext subjectAltName 2>/dev/null)" \
    || fail 'TLS certificate SAN extension is unavailable'
  grep -Eq 'DNS:companion' <<<"${san}" \
    || fail 'TLS certificate must contain DNS:companion SAN'
  grep -Eq 'IP Address:127\.0\.0\.1' <<<"${san}" \
    || fail 'TLS certificate must contain IP:127.0.0.1 SAN'
}

for key_file in "${ca_dir}/companion-ca.pem" "${ca_dir}/companion-key.pem"; do
  [[ ! -L "${key_file}" ]] || fail "TLS path is a symlink: ${key_file}"
done
if [[ -e "${ca_dir}/companion-ca.pem" || -e "${ca_dir}/companion-key.pem" ]]; then
  [[ -f "${ca_dir}/companion-ca.pem" && -f "${ca_dir}/companion-key.pem" ]] \
    || fail 'TLS certificate and key must be provisioned together'
  openssl x509 -in "${ca_dir}/companion-ca.pem" -noout >/dev/null 2>&1 \
    || fail 'TLS certificate is invalid'
  openssl rsa -in "${ca_dir}/companion-key.pem" -check -noout >/dev/null 2>&1 \
    || fail 'TLS private key is invalid'
else
  tls_tmp="$(mktemp -d "${ca_dir}/.tls.XXXXXX")"
  trap 'rm -rf -- "${tls_tmp}"' RETURN
  umask 077
  openssl req -x509 -newkey rsa:2048 -nodes -days 2 \
    -keyout "${tls_tmp}/companion-key.pem" \
    -out "${tls_tmp}/companion-ca.pem" \
    -subj '/CN=companion' \
    -addext 'subjectAltName=DNS:companion,IP:127.0.0.1' >/dev/null 2>&1 \
    || fail 'CSPRNG TLS certificate generation failed'
  chmod 0600 "${tls_tmp}/companion-key.pem"
  chmod 0644 "${tls_tmp}/companion-ca.pem"
  mv -- "${tls_tmp}/companion-ca.pem" "${ca_dir}/companion-ca.pem"
  mv -- "${tls_tmp}/companion-key.pem" "${ca_dir}/companion-key.pem"
  rmdir -- "${tls_tmp}"
  trap - RETURN
fi
assert_tls_names

guacamole_key_path="${ca_dir}/guacamole-key.pem"
if [[ -e "${guacamole_key_path}" ]]; then
  [[ -f "${guacamole_key_path}" && ! -L "${guacamole_key_path}" ]] \
    || fail 'Guacamole TLS private key is not a regular file'
  cmp -s "${ca_dir}/companion-key.pem" "${guacamole_key_path}" \
    || fail 'Guacamole TLS key does not match the companion key'
else
  guacamole_key_tmp="$(mktemp "${ca_dir}/.guacamole-key.XXXXXX")"
  trap 'rm -f -- "${guacamole_key_tmp}"' RETURN
  install -m 0600 "${ca_dir}/companion-key.pem" "${guacamole_key_tmp}"
  mv -- "${guacamole_key_tmp}" "${guacamole_key_path}"
  trap - RETURN
fi
chmod 0600 "${ca_dir}/companion-key.pem" "${guacamole_key_path}"
if [[ "$(id -u)" -eq 0 ]]; then
  chown "${guacd_uid}:${guacd_gid}" "${ca_dir}/companion-key.pem"
  chown "${guacamole_uid}:${guacamole_gid}" "${guacamole_key_path}"
fi

catalog_path="${catalog_dir}/connection-catalog.properties"
catalog_tmp="$(mktemp "${catalog_path}.tmp.XXXXXX")"
trap 'rm -f -- "${catalog_tmp}"' RETURN
umask 077
{
  printf 'connection.poc-connection.protocol=rdp\n'
  printf 'connection.poc-connection.parameter.security=nla\n'
  # D-054: this short-lived certificate exception is only for the isolated
  # company Windows test VM; it must never be copied to a formal catalog.
  printf 'connection.poc-connection.parameter.ignore-cert=true\n'
  printf 'connection.poc-connection.parameter.port=3389\n'
  printf 'connection.poc-connection.parameter.guacd-host=guacd\n'
  printf 'connection.poc-connection.parameter.guacd-port=4822\n'
  printf 'connection.poc-connection.parameter.hostname=%s\n' "$(escape_property "${rdp_host}")"
  printf 'connection.poc-connection.parameter.username=%s\n' "$(escape_property "${rdp_username}")"
  printf 'connection.poc-connection.parameter.password=%s\n' "$(escape_property "${rdp_password}")"
} >"${catalog_tmp}"
chmod 0600 "${catalog_tmp}"
mv -f -- "${catalog_tmp}" "${catalog_path}"
trap - RETURN
chown "${guacamole_uid}:${guacamole_gid}" "${catalog_path}"
chmod 0400 "${catalog_path}"

[[ ! -L "${audit_dir}" && ! -L "${audit_dir}/audit.jsonl" ]] \
  || fail 'audit path is a symlink'
touch "${audit_dir}/audit.jsonl"
chmod 0660 "${audit_dir}/audit.jsonl"
if [[ "$(id -u)" -eq 0 ]]; then
  chown "${guacd_uid}:${guacd_gid}" "${audit_dir}/audit.jsonl"
fi

# The audit-fault control is a narrow, read-only directory.  It starts
# unarmed (no generation marker); the separately controlled arm script writes
# one ASCII generation atomically for the next START only.
[[ ! -L "${audit_fault_dir}" ]] || fail 'audit fault directory is a symlink'
chmod 0555 "${audit_fault_dir}"
if [[ "$(id -u)" -eq 0 ]]; then
  chown 0:0 "${audit_fault_dir}"
fi
if [[ -e "${audit_fault_dir}/generation" ]]; then
  [[ -f "${audit_fault_dir}/generation" && ! -L "${audit_fault_dir}/generation" ]] \
    || fail 'audit fault generation marker is not a regular file'
  generation_value="$(tr -d '\r\n' <"${audit_fault_dir}/generation")"
  [[ "${generation_value}" =~ ^[A-Za-z0-9._-]{1,64}$ ]] \
    || fail 'audit fault generation marker must be restricted ASCII'
  chmod 0644 "${audit_fault_dir}/generation"
  if [[ "$(id -u)" -eq 0 ]]; then
    chown 0:0 "${audit_fault_dir}/generation"
  fi
fi

# The transfer parent is immutable to guacd. A small pool of opaque lease
# directories is created once by this controlled init step; companion and
# guacd can only write their contents, never replace a child directory. The
# fixed Download child is part of the RDPDR contract and must exist before a
# Windows client can write a file into that virtual directory.
ensure_download_directory() {
  local lease="$1"
  local download="${lease}/Download"
  [[ ! -L "${download}" ]] || fail 'lease Download directory is a symlink'
  if [[ -e "${download}" ]]; then
    [[ -d "${download}" ]] || fail 'lease Download entry is not a directory'
  else
    install -d -m 0750 "${download}"
  fi
  chmod 0750 "${download}"
  if [[ "$(id -u)" -eq 0 ]]; then
    chown "${guacd_uid}:${guacd_gid}" "${download}"
  fi
}
while IFS= read -r -d '' entry; do
  name="$(basename "${entry}")"
  [[ ! -L "${entry}" ]] || fail 'transfer root contains a symlink'
  if [[ "${name}" == '.keep' ]]; then
    [[ -f "${entry}" ]] || fail 'transfer root placeholder is not a file'
    continue
  fi
  [[ -d "${entry}" ]] || fail 'transfer root contains a non-directory entry'
  [[ "${name}" =~ ^[A-Za-z0-9_-]{24,64}$ ]] \
    || fail 'transfer root contains a non-opaque lease directory'
done < <(find "${transfer_root}" -mindepth 1 -maxdepth 1 -print0)
lease_count=0
while IFS= read -r -d '' lease; do
  [[ ! -L "${lease}" && -d "${lease}" ]] || fail 'lease directory is not real'
  name="$(basename "${lease}")"
  [[ "${name}" =~ ^[A-Za-z0-9_-]{24,64}$ ]] || fail 'lease directory name is not opaque'
  chmod 0750 "${lease}"
  if [[ "$(id -u)" -eq 0 ]]; then
    chown "${guacd_uid}:${guacd_gid}" "${lease}"
  fi
  ensure_download_directory "${lease}"
  lease_count=$((lease_count + 1))
done < <(find "${transfer_root}" -mindepth 1 -maxdepth 1 -type d -print0)
while [[ "${lease_count}" -lt 8 ]]; do
  lease_name="$(openssl rand -hex 16)" || fail 'CSPRNG lease generation failed'
  lease_path="${transfer_root}/${lease_name}"
  if [[ -e "${lease_path}" ]]; then
    continue
  fi
  install -d -m 0750 "${lease_path}"
  if [[ "$(id -u)" -eq 0 ]]; then
    chown "${guacd_uid}:${guacd_gid}" "${lease_path}"
  fi
  ensure_download_directory "${lease_path}"
  lease_count=$((lease_count + 1))
done
chmod 0555 "${transfer_root}"

# Ensure scripts remain executable when an operator extracts a ZIP without
# preserving archive mode bits. Guacamole itself invokes the wrapper via sh.
chmod 0755 "${SCRIPT_DIR}"/*.sh

jar_path="$(runtime_path FE012_04_POC_EXTENSION_JAR_HOST_PATH "$(env_value FE012_04_POC_EXTENSION_JAR_HOST_PATH)")"
[[ -r "${jar_path}" ]] || fail 'POC extension JAR is missing or unreadable'
assert_runtime_paths
rendered="$(compose config)" || fail 'Compose configuration cannot be rendered'
assert_poc_resource_names "${rendered}"
printf 'RESULT: PASS\nREASON: generated CSPRNG secrets/TLS, bound real RDP input, catalog and immutable lease pool\n'
