#!/usr/bin/env sh
set -eu

# The official Guacamole image runs as its fixed unprivileged application UID.
# Docker secrets are therefore read from /run/secrets directly; they are never
# placed in a Compose environment value or URL. Expose only the exact Java
# environment contract.
runtime_root=/poc-runtime
secret_file=/run/secrets/poc_redeem_secret
activity_secret_file=/run/secrets/poc_activity_secret
[ -r "$secret_file" ] || {
    echo 'FE012-04 POC redeem secret is missing' >&2
    exit 78
}
redeem_secret=$(tr -d '\r\n' <"$secret_file")
[ -n "$redeem_secret" ] || {
    echo 'FE012-04 POC redeem secret is empty' >&2
    exit 78
}
export REMOTE_OPS_FE01204_POC_REDEEM_SECRET="$redeem_secret"
[ -r "$activity_secret_file" ] || {
    echo 'FE012-04 POC activity secret is missing' >&2
    exit 78
}
activity_secret=$(tr -d '\r\n' <"$activity_secret_file")
[ -n "$activity_secret" ] || {
    echo 'FE012-04 POC activity secret is empty' >&2
    exit 78
}
export REMOTE_OPS_FE01204_POC_ACTIVITY_SECRET="$activity_secret"
export REMOTE_OPS_FE01204_POC_RUNTIME_ROOT="$runtime_root"
export REMOTE_OPS_FE01204_POC_CATALOG_PATH="${runtime_root}/catalog/connection-catalog.properties"
export REMOTE_OPS_FE01204_POC_AUDIT_PATH="${runtime_root}/audit/audit.jsonl"
export REMOTE_OPS_FE01204_POC_TRANSFER_ROOT="${runtime_root}/transfer"
export REMOTE_OPS_FE01204_POC_REDEEM_CA="${runtime_root}/ca/companion-ca.pem"

exec /opt/guacamole/bin/entrypoint.sh "$@"
