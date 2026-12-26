#!/usr/bin/env bash
set -euo pipefail

# The pinned image copies this template into a private CATALINA_BASE at
# startup. Its default access valve records the complete tunnel request.
# Remove only that valve; host ingress logs only a fixed route class.
tomcat_xml=/usr/local/tomcat/conf/server.xml
if [[ ! -f "$tomcat_xml" || -L "$tomcat_xml" ]]; then
  echo 'remote-ops-guacamole-entrypoint: Tomcat logging template unavailable' >&2
  exit 78
fi
if grep -q 'org.apache.catalina.valves.AccessLogValve' "$tomcat_xml"; then
  sed -i '/<Valve className="org.apache.catalina.valves.AccessLogValve" directory="logs"$/,+2d' "$tomcat_xml"
fi
if grep -q 'AccessLogValve' "$tomcat_xml" || ! grep -q '</Server>' "$tomcat_xml"; then
  echo 'remote-ops-guacamole-entrypoint: unexpected Tomcat logging configuration' >&2
  exit 78
fi

# Guacamole 1.6.0 supports the MYSQL_PASSWORD_FILE environment-property
# contract. Docker Compose may bind a local Secret with mode 0600 and root
# ownership, so this tiny wrapper deliberately starts as root, copies all
# read-only runtime inputs into a private container-temporary directory owned
# by the guacamole user, and then drops privileges before invoking the official
# entrypoint. The official MYSQL_PASSWORD_FILE contract is retained; only its
# path is redirected to a readable temporary file. Nothing is written to a host
# mount, image layer, log, command argument, or ordinary environment template.

secret_file=/run/secrets/guac_db_password
if [[ ! -r "$secret_file" ]]; then
  echo 'remote-ops-guacamole-entrypoint: database Secret is missing or unreadable' >&2
  exit 78
fi

if [[ -z "$(tr -d '\r\n' < "$secret_file")" ]]; then
  echo 'remote-ops-guacamole-entrypoint: database Secret is empty' >&2
  exit 78
fi

# Some Guacamole 1.6.0 runtime paths consume the conventional environment
# property even when MYSQL_PASSWORD_FILE is configured.  Read the controlled
# Secret into an unexported shell variable; export it only immediately before
# the in-container official entrypoint is started, never to a helper or setup
# child process and never into a host mount, image layer, command argument, or
# template.
mysql_password="$(tr -d '\r\n' < "$secret_file")"

runtime_dir="$(mktemp -d /tmp/remote-ops-guacamole-secrets.XXXXXXXXXX)"
chmod 0700 "$runtime_dir"
chown guacamole:guacamole "$runtime_dir"
cleanup() {
  rm -rf -- "$runtime_dir"
}
trap cleanup EXIT

copy_runtime_file() {
  local source_path="$1" target_name="$2" target_path="$runtime_dir/$2"
  if [[ ! -r "$source_path" ]]; then
    echo 'remote-ops-guacamole-entrypoint: runtime input is missing or unreadable' >&2
    exit 78
  fi
  install -o guacamole -g guacamole -m 0400 "$source_path" "$target_path"
  printf '%s' "$target_path"
}

# The extension reads these paths after the process has dropped privileges.
# Local Compose Secret bind mounts can retain root-only mode, so do not pass
# their host paths directly into the non-root Java process.
export REMOTE_OPS_EXTENSION_KEY_FILE="$(copy_runtime_file /run/secrets/extension_key extension_key)"
export REMOTE_OPS_GATEWAY_CA_FILE="$(copy_runtime_file /run/secrets/gateway_tls_ca gateway_tls_ca)"
export REMOTE_OPS_CONNECTION_CATALOG_FILE="$(copy_runtime_file /run/secrets/guac_connection_catalog connection_catalog)"
export REMOTE_OPS_ASSET_STORE_DIR=/run/remote-ops/assets
export REMOTE_OPS_ASSET_KEY_FILE=/run/secrets/remote_ops_asset_key
[[ -f "$REMOTE_OPS_ASSET_STORE_DIR/index.bin" && -f "$REMOTE_OPS_ASSET_KEY_FILE" ]] || exit 78
export MYSQL_PASSWORD_FILE="$(copy_runtime_file "$secret_file" guac_db_password)"

# Docker's group_add is applied before this wrapper starts, but runuser resets
# supplementary groups unless they are passed explicitly.  Resolve the one
# approved transfer group before exporting the database password so all
# identity checks remain outside the Secret-bearing child process.
transfer_gid="${REMOTE_OPS_TRANSFER_GID:-}"
if [[ "$transfer_gid" != 1000 ]]; then
  echo 'remote-ops-guacamole-entrypoint: transfer GID must be the approved 1000 contract' >&2
  exit 78
fi

transfer_group_record="$(getent group "$transfer_gid" 2>/dev/null || true)"
if [[ -z "$transfer_group_record" || "$transfer_group_record" == *$'\n'* ]]; then
  echo 'remote-ops-guacamole-entrypoint: transfer GID does not resolve to one group' >&2
  exit 78
fi
IFS=: read -r transfer_group _ transfer_group_gid _ <<< "$transfer_group_record"
if [[ ! "$transfer_group" =~ ^[A-Za-z_][A-Za-z0-9_.-]*$ || "$transfer_group_gid" != "$transfer_gid" ]]; then
  echo 'remote-ops-guacamole-entrypoint: transfer group mapping is invalid' >&2
  exit 78
fi

if ! guacamole_uid="$(id -u guacamole 2>/dev/null)" || \
   ! guacamole_gid="$(id -g guacamole 2>/dev/null)" || \
   ! guacamole_group="$(id -gn guacamole 2>/dev/null)" || \
   [[ "$guacamole_uid" != 1001 || "$guacamole_gid" != 1001 || \
      ! "$guacamole_group" =~ ^[A-Za-z_][A-Za-z0-9_.-]*$ ]]; then
  echo 'remote-ops-guacamole-entrypoint: guacamole user must resolve to 1001:1001' >&2
  exit 78
fi

# Compose retains the official image Cmd when an entrypoint is overridden, so
# remove that duplicate command if it is supplied.  No caller-controlled shell
# string is evaluated.
if [[ "${1:-}" == "/opt/guacamole/bin/entrypoint.sh" ]]; then
  shift
fi

child_pid=0
forward_signal() {
  if (( child_pid > 0 )); then
    kill -TERM "$child_pid" 2>/dev/null || true
  fi
}
trap forward_signal INT TERM

# No subprocess is started after this export except runuser and the official
# entrypoint it launches.  Keeping the value unexported during all setup work
# prevents `tr`, `install`, and cleanup helpers from inheriting the password.
export MYSQL_PASSWORD="$mysql_password"
runuser --preserve-environment --group "$guacamole_group" --supp-group "$transfer_group" --user guacamole -- \
  /opt/guacamole/bin/entrypoint.sh "$@" &
child_pid=$!
set +e
wait "$child_pid"
status=$?
set -e
trap - INT TERM
exit "$status"
