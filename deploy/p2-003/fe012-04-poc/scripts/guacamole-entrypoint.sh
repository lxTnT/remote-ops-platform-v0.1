#!/usr/bin/env sh
set -eu

# The official Guacamole image starts as root and drops to its application
# user. Read the POC secret before that drop, then expose only the exact Java
# environment contract. The secret is never placed in a Compose file or URL.
runtime_root=/poc-runtime
secret_file="${runtime_root}/secrets/poc_redeem_secret"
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
export REMOTE_OPS_FE01204_POC_RUNTIME_ROOT="$runtime_root"
export REMOTE_OPS_FE01204_POC_CATALOG_PATH="${runtime_root}/catalog/connection-catalog.properties"
export REMOTE_OPS_FE01204_POC_AUDIT_PATH="${runtime_root}/audit/audit.jsonl"
export REMOTE_OPS_FE01204_POC_TRANSFER_ROOT="${runtime_root}/transfer"
export REMOTE_OPS_FE01204_POC_REDEEM_CA="${runtime_root}/ca/companion-ca.pem"

exec /opt/guacamole/bin/entrypoint.sh "$@"
