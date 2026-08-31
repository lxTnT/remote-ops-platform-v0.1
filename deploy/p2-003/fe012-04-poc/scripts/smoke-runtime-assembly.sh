#!/usr/bin/env bash
set -Eeuo pipefail

# Runtime-only assembly gate.  It deliberately proves only the container,
# database and Guacamole startup boundary.  The browser handoff and ROOT tree
# contract are verified by smoke-rest-tree.sh immediately afterwards.
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
source "${SCRIPT_DIR}/common.sh"

require_isolated_runtime
require_command grep
require_command mktemp
require_command python3
assert_runtime_paths
transfer_source="$(runtime_path FE012_04_POC_TRANSFER_ROOT_HOST_PATH "$(env_value FE012_04_POC_TRANSFER_ROOT_HOST_PATH)")"

scratch_dir="$(mktemp -d "${runtime_root}/.runtime-assembly.XXXXXX")"
trap 'rm -rf -- "${scratch_dir}"' EXIT
compose_error="${scratch_dir}/compose.error"
network_error="${scratch_dir}/network.error"
db_error="${scratch_dir}/database.error"
guacamole_logs="${scratch_dir}/guacamole.log"
guacamole_log_error="${scratch_dir}/guacamole-log.error"
guacd_inspect="${scratch_dir}/guacd.inspect.json"

running_services="$(compose ps --status running --services 2>"${compose_error}")" \
  || fail 'isolated Compose service status cannot be read'
for service in mysql guacd guacamole companion; do
  grep -Fqx "${service}" <<<"${running_services}" \
    || fail "isolated Compose service is not running: ${service}"
done

# Prove the running guacd container kept the exact writable surfaces needed by
# FreeRDP.  The inspect payload stays in the protected scratch directory; the
# validator emits only a PASS/FAIL contract result and never echoes sources,
# IDs, or runtime environment details.
guacd_id="$(compose ps -q guacd 2>"${compose_error}")" \
  || fail 'isolated Compose guacd container ID cannot be read'
[[ "${guacd_id}" =~ ^[0-9a-f]{64}$ ]] \
  || fail 'isolated Compose guacd container ID is not exact'
docker inspect "${guacd_id}" >"${guacd_inspect}" 2>"${compose_error}" \
  || fail 'isolated Compose guacd inspect cannot be read'
python3 "${ROOT_DIR}/tools/validate_guacd_mounts.py" \
  --inspect "${guacd_inspect}" \
  --transfer-source "${transfer_source}" \
  --expected-network remote-ops-fe012-04-poc-v0-5-5-rc1-guac-backend \
  --expected-network remote-ops-fe012-04-poc-v0-5-5-rc1-rdp-egress \
  || fail 'guacd mount or hardening contract is not exact'

# Docker inspect confirms the mount shape, while this real container probe
# proves uid 1000 can write, create and remove markers on both tmpfs surfaces
# used by FreeRDP.
compose exec -T --user 1000:1000 guacd /bin/sh -c '
  set -eu
  for path in /tmp /home/guacd; do
    mode="$(stat -c "%a" "${path}")"
    [ "${mode}" = "1777" ]
    probe="${path}/.remoteops-fe01204-tmpfs-probe"
    (umask 077; : > "${probe}")
    rm -f "${probe}"
  done
' >/dev/null 2>"${compose_error}" \
  || fail 'guacd uid1000 tmpfs write probe failed'

database="$(env_value FE012_04_POC_MYSQL_DATABASE)"
[[ "${database}" == guacamole_db ]] || fail 'runtime database must be guacamole_db'

# Prove the same DNS/TCP path that the JDBC provider uses.  Keep resolver and
# socket diagnostics in the protected scratch directory so addresses and
# environment details are not copied into the validation output.
compose exec -T guacamole /usr/bin/bash -c '
  set -eu
  getent hosts mysql >/dev/null
  timeout 5 /usr/bin/bash -c "exec 3<>/dev/tcp/mysql/3306; exec 3>&-; exec 3<&-"
' >/dev/null 2>"${network_error}" \
  || fail 'Guacamole cannot resolve or connect to the isolated MySQL service'

# Read the protected root password only inside the MySQL container.  It is
# passed through MYSQL_PWD to the child mysql process and is never emitted in
# command output, logs, or a failure message.
table_count="$(compose exec -T mysql sh -c '
  set -eu
  password="$(cat /run/secrets/mysql_root_password)"
  [ -n "${password}" ]
  MYSQL_PWD="${password}" mysql --protocol=socket --user=root --database=guacamole_db \
    --batch --skip-column-names \
    --execute="SELECT COUNT(*) FROM information_schema.tables WHERE table_schema=DATABASE();"
' 2>"${db_error}")" \
  || fail 'Guacamole database table-count query failed'
[[ "${table_count}" =~ ^23$ ]] \
  || fail "Guacamole database schema must contain exactly 23 tables (observed ${table_count})"

# Do not print logs.  Match only explicit JDBC/SQL/database/schema startup
# failures; ordinary successful provider initialization and unrelated warnings
# must not fail this gate.
compose logs --no-color --no-log-prefix guacamole >"${guacamole_logs}" 2>"${guacamole_log_error}" \
  || fail 'Guacamole runtime logs cannot be read'
if grep -Eiq \
  '(org\.apache\.guacamole\.auth\.jdbc.*(error|exception|fail|unable|cannot|refus)|JDBC.*(error|exception|fail|unable|cannot|refus)|SQL(State|Exception)?.*(error|exception|fail|unable|cannot|refus|denied)|MySQL.*(error|exception|fail|unable|cannot|refus|denied)|database.*(error|exception|fail|unable|cannot|refus|denied|missing|not found|does not exist|doesn.t exist)|schema.*(error|exception|fail|unable|cannot|refus|denied|missing|not found|does not exist|doesn.t exist)|(error|exception|failed|failure|unable|cannot|refused|denied).*(JDBC|SQL|MySQL|database|schema)|Communications link failure|Access denied for user|Unknown database|No suitable driver|Table .*doesn.t exist)' \
  "${guacamole_logs}"; then
  fail 'Guacamole logs contain an explicit JDBC/database initialization error'
else
  grep_status=$?
  [[ "${grep_status}" -eq 1 ]] || fail 'Guacamole runtime logs cannot be inspected safely'
fi

printf 'RESULT: PASS\nREASON: mysql, guacamole and companion are running; Guacamole resolved and reached MySQL over TCP; guacamole_db has exactly 23 tables and no explicit JDBC/database startup error was logged\n'
