#!/usr/bin/env bash
set -Eeuo pipefail

# Runtime-only gate.  This deliberately follows the same browser handoff
# boundary as the UI: companion issues opaque HttpOnly cookies first, then the
# Guacamole token endpoint authenticates using those cookies.  The token and
# cookie jar never leave this process or appear in output.
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
source "${SCRIPT_DIR}/common.sh"

require_isolated_runtime
require_command curl
require_command python3
assert_runtime_paths

ca_path="$(runtime_path FE012_04_POC_REDEEM_CA_HOST_PATH "$(env_value FE012_04_POC_REDEEM_CA_HOST_PATH)")"
companion_port="$(env_value FE012_04_POC_COMPANION_BIND_PORT)"
guacamole_port="$(env_value FE012_04_POC_BIND_PORT)"
cookie_jar="$(mktemp "${ROOT_DIR}/runtime/.rest-tree-cookie.XXXXXX")"
trap 'rm -f -- "${cookie_jar}"' EXIT

curl_common=(
  --fail --silent --show-error --proto '=https' --tlsv1.2
  --cacert "${ca_path}"
)

wait_for_https() {
    url=$1
    label=$2
    attempt=1
    while [ "$attempt" -le 30 ]; do
        if curl "${curl_common[@]}" "$url" >/dev/null 2>&1; then
            return 0
        fi
        sleep 1
        attempt=$((attempt + 1))
    done
    fail "${label} did not become ready within 30 seconds"
}

# Wait before issuing the one-time handoff.  Retrying the token request after a
# redeem would be incorrect because the lease ticket is intentionally single-use.
wait_for_https "https://127.0.0.1:${companion_port}/healthz" 'companion HTTPS'
wait_for_https "https://127.0.0.1:${guacamole_port}/guacamole/" 'Guacamole HTTPS'

# Do not emit the response: it contains the opaque ticket/session cookies.
curl "${curl_common[@]}" \
  --cookie-jar "${cookie_jar}" \
  "https://127.0.0.1:${companion_port}/v1/browser/handoff" \
  >/dev/null

token_payload="$(curl "${curl_common[@]}" \
  --cookie "${cookie_jar}" \
  --request POST \
  --data-urlencode 'username=fe012-04-poc-smoke' \
  --data-urlencode 'password=fe012-04-poc-smoke' \
  "https://127.0.0.1:${guacamole_port}/guacamole/api/tokens")"
auth_token="$(printf '%s' "${token_payload}" | python3 -c '
import json
import sys

try:
    payload = json.load(sys.stdin)
except (TypeError, ValueError):
    raise SystemExit("TOKEN_RESPONSE_INVALID")
token = payload.get("authToken")
if not isinstance(token, str) or not token:
    raise SystemExit("TOKEN_NOT_ISSUED")
print(token, end="")
')" || fail 'Guacamole token endpoint did not issue an opaque auth token'

tree_payload="$(curl "${curl_common[@]}" \
  --cookie "${cookie_jar}" \
  --get \
  --data-urlencode "token=${auth_token}" \
  --data-urlencode 'permission=READ' \
  "https://127.0.0.1:${guacamole_port}/guacamole/api/session/data/remote-ops-fe012-04-poc/connectionGroups/ROOT/tree")"

if ! printf '%s' "${tree_payload}" | python3 -c '
import json
import sys

try:
    tree = json.load(sys.stdin)
except (TypeError, ValueError):
    raise SystemExit("ROOT_TREE_INVALID")
if tree.get("identifier") != "ROOT":
    raise SystemExit("ROOT_TREE_ROOT_MISSING")
connections = tree.get("childConnections")
# Guacamole 1.6 omits childConnectionGroups when the ROOT has no groups.
# Missing is equivalent to an empty list; a present value must still be an
# array and must be empty for this flat POC directory.
groups_present = "childConnectionGroups" in tree
groups = tree.get("childConnectionGroups")
if not isinstance(connections, list) or (groups_present and not isinstance(groups, list)):
    raise SystemExit("ROOT_TREE_SHAPE_INVALID")
identifiers = sorted(
    item.get("identifier") for item in connections
    if isinstance(item, dict) and isinstance(item.get("identifier"), str)
)
if len(connections) != 1 or identifiers != ["poc-connection"] or (groups_present and groups):
    raise SystemExit("ROOT_TREE_CONNECTION_SCOPE_INVALID")
'; then
  fail 'ROOT tree did not expose exactly the current poc-connection'
fi

printf 'RESULT: PASS\nREASON: handoff cookies authenticated the Guacamole token request and the READ-filtered ROOT tree contained only poc-connection\n'
