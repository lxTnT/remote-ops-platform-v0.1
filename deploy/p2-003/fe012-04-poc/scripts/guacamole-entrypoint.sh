#!/usr/bin/env sh
set -eu

# The official Guacamole image understands MYSQL_PASSWORD, not the Docker
# Compose-style MYSQL_PASSWORD_FILE name. Read the mounted secret here and
# translate it only into the child process environment. Never print it, put it
# in a URL, or persist it in the POC runtime.
runtime_root=/poc-runtime
mysql_secret_file=/run/secrets/mysql_password
secret_file=/run/secrets/poc_redeem_secret
activity_secret_file=/run/secrets/poc_activity_secret

read_secret() {
    path=$1
    label=$2
    [ -r "$path" ] || {
        echo "FE012-04 POC ${label} secret is missing" >&2
        exit 78
    }
    line_count=$(awk 'END { print NR }' "$path") || {
        echo "FE012-04 POC ${label} secret cannot be read" >&2
        exit 78
    }
    [ "$line_count" -eq 1 ] || {
        echo "FE012-04 POC ${label} secret must contain exactly one line" >&2
        exit 78
    }
    value=$(awk 'NR == 1 { print; exit }' "$path") || {
        echo "FE012-04 POC ${label} secret cannot be read" >&2
        exit 78
    }
    [ -n "$value" ] || {
        echo "FE012-04 POC ${label} secret is empty" >&2
        exit 78
    }
    case "$value" in
        *"$(printf '\r')"*)
            echo "FE012-04 POC ${label} secret contains CR" >&2
            exit 78
            ;;
    esac
    if printf '%s' "$value" | LC_ALL=C grep -q '[[:cntrl:]]'; then
        echo "FE012-04 POC ${label} secret contains a control character" >&2
        exit 78
    fi
    printf '%s' "$value"
}

mysql_password=$(read_secret "$mysql_secret_file" mysql)
export MYSQL_PASSWORD="$mysql_password"
# Prevent the official image from attempting to interpret the unsupported
# *_FILE variable after the safe translation above.
unset MYSQL_PASSWORD_FILE

redeem_secret=$(read_secret "$secret_file" redeem)
export REMOTE_OPS_FE01204_POC_REDEEM_SECRET="$redeem_secret"
activity_secret=$(read_secret "$activity_secret_file" activity)
export REMOTE_OPS_FE01204_POC_ACTIVITY_SECRET="$activity_secret"
export REMOTE_OPS_FE01204_POC_RUNTIME_ROOT="$runtime_root"
export REMOTE_OPS_FE01204_POC_CATALOG_PATH="${runtime_root}/catalog/connection-catalog.properties"
export REMOTE_OPS_FE01204_POC_AUDIT_PATH="${runtime_root}/audit/audit.jsonl"
export REMOTE_OPS_FE01204_POC_TRANSFER_ROOT="${runtime_root}/transfer"
export REMOTE_OPS_FE01204_POC_AUDIT_FAULT_GENERATION="${runtime_root}/audit-fault/generation"
export REMOTE_OPS_FE01204_POC_REDEEM_CA="${runtime_root}/ca/companion-ca.pem"

exec /opt/guacamole/bin/entrypoint.sh "$@"
