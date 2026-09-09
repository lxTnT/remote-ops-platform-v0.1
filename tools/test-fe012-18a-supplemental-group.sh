#!/usr/bin/env bash
set -euo pipefail

# FE-012-18A-FIX-01 direct Linux permission probe.
#
# Run from the deployed P2-003 directory with either:
#   bash tools/test-fe012-18a-supplemental-group.sh baseline
#   bash tools/test-fe012-18a-supplemental-group.sh candidate
#
# The probe uses a private /tmp directory inside the Guacamole container for
# the 0770 permission test. It never creates a business lease or uses a real
# filename. The candidate mode also checks Docker's resolved transfer mounts.

mode="${1:-}"
case "$mode" in
  baseline|candidate) ;;
  *)
    echo 'USAGE: test-fe012-18a-supplemental-group.sh baseline|candidate' >&2
    exit 2
    ;;
esac

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

fail() {
  echo "RESULT: FAIL"
  echo "REASON: $*"
  exit 1
}

env_value() {
  local key="$1" value
  value="$(awk -F= -v key="$key" '$1 == key {sub(/^[^=]*=/, ""); print; exit}' "$ROOT_DIR/.env")"
  value="${value%$'\r'}"
  printf '%s' "$value"
}

[[ -r "$ROOT_DIR/.env" ]] || fail '.env is missing or unreadable'
project_name="$(env_value COMPOSE_PROJECT_NAME)"
project_name="${project_name:-remote-ops-p2-003}"
COMPOSE=(docker compose
  --project-directory "$ROOT_DIR"
  --project-name "$project_name"
  --env-file "$ROOT_DIR/.env"
  -f "$ROOT_DIR/docker-compose.yml")

container_id() {
  local service="$1" id
  id="$("${COMPOSE[@]}" ps -q "$service" | tr -d '\r' | sed '/^[[:space:]]*$/d')"
  [[ -n "$id" ]] || fail "service has no container: $service"
  printf '%s' "$id"
}

transfer_gid="$(env_value APP_FILE_TRANSFER_DIRECTORY_GID)"
transfer_gid="${transfer_gid:-1000}"
[[ "$transfer_gid" =~ ^[1-9][0-9]*$ ]] || fail "transfer GID is invalid: $transfer_gid"

guacamole_id="$(container_id guacamole)"
guacd_id="$(container_id guacd)"
transfer_group="$(docker exec --user 0 "$guacamole_id" getent group "$transfer_gid" | awk -F: 'NR == 1 {print $1}')"
[[ "$transfer_group" =~ ^[A-Za-z_][A-Za-z0-9_.-]*$ ]] \
  || fail "transfer GID does not resolve to one in-container group: $transfer_gid"

java_identity="$(docker exec --user 0 "$guacamole_id" sh -ec '
  set -eu
  java_pid=""
  for status in /proc/[0-9]*/status; do
    pid="${status#/proc/}"
    pid="${pid%/status}"
    [ "$pid" != "$$" ] || continue
    cmdline="$(tr "\\000" " " < "/proc/$pid/cmdline" 2>/dev/null || true)"
    case "$cmdline" in
      *org.apache.catalina.startup.Bootstrap*) java_pid="$pid"; break ;;
    esac
  done
  [ -n "$java_pid" ]
  uid="$(grep "^Uid:" "/proc/$java_pid/status" | cut -f2)"
  gid="$(grep "^Gid:" "/proc/$java_pid/status" | cut -f2)"
  groups="$(grep "^Groups:" "/proc/$java_pid/status" | cut -f2-)"
  printf "%s|%s|%s|%s\\n" "$java_pid" "$uid" "$gid" "$groups"
')"
IFS='|' read -r java_pid java_uid java_gid java_groups <<< "$java_identity"
[[ "$java_pid" =~ ^[0-9]+$ && "$java_uid" =~ ^[0-9]+$ && "$java_gid" =~ ^[0-9]+$ ]] \
  || fail 'Guacamole Java process identity could not be read'

probe_dir="/tmp/fe012-18a-permission-probe-$$"
cleanup() {
  docker exec --user 0 "$guacamole_id" rm -rf -- "$probe_dir" >/dev/null 2>&1 || true
}
trap cleanup EXIT

docker exec --user 0 "$guacamole_id" sh -ec '
  set -eu
  dir="$1"
  gid="$2"
  rm -rf -- "$dir"
  mkdir -- "$dir"
  chown "0:$gid" "$dir"
  chmod 0770 "$dir"
  printf "fe012-18a-probe\\n" > "$dir/source"
  chown "0:$gid" "$dir/source"
  chmod 0660 "$dir/source"
' sh "$probe_dir" "$transfer_gid"

plain_access=0
if docker exec --user 0 "$guacamole_id" sh -ec '
  set -eu
  dir="$1"
  runuser --user guacamole -- sh -ec "test -x \"$dir\" && test -r \"$dir/source\""
' sh "$probe_dir"; then
  plain_access=1
fi

supplemented_access=0
if docker exec --user 0 "$guacamole_id" sh -ec '
  set -eu
  dir="$1"
  group="$2"
  runuser --user guacamole --group guacamole --supp-group "$group" -- sh -ec "test -x \"$dir\" && test -r \"$dir/source\""
' sh "$probe_dir" "$transfer_group"; then
  supplemented_access=1
fi

case "$mode" in
  baseline)
    [[ "$java_groups" != *" $transfer_gid"* && "$java_groups" != "$transfer_gid"* ]] \
      || fail "baseline unexpectedly retains transfer GID in Java Groups: $java_groups"
    [[ "$plain_access" == 0 ]] || fail 'baseline unexpectedly traverses/reads the 0770 probe'
    [[ "$supplemented_access" == 1 ]] || fail 'supplementary-group control probe did not pass'
    echo 'RESULT: PASS'
    echo 'MODE: baseline'
    echo "JAVA_PID=$java_pid"
    echo "JAVA_UID_GID=$java_uid:$java_gid"
    echo "JAVA_GROUPS=$java_groups"
    echo "TRANSFER_GID=$transfer_gid"
    echo 'JAVA_CURRENT_GROUPS_DIRECTORY_ACCESS=FAIL_EXPECTED'
    echo 'EXPLICIT_SUPPLEMENTARY_GROUP_DIRECTORY_ACCESS=PASS'
    ;;
  candidate)
    [[ "$java_uid" == 1001 && "$java_gid" == 1001 ]] \
      || fail "Java process must remain 1001:1001, got $java_uid:$java_gid"
    group_tokens=" $java_groups "
    [[ "$group_tokens" == *" $transfer_gid "* ]] \
      || fail "Java Groups does not contain transfer GID $transfer_gid: $java_groups"
    expected_groups="1001 $transfer_gid"
    actual_groups="$(printf '%s\n' $java_groups | sort -n | tr '\n' ' ' | sed 's/[[:space:]]*$//')"
    expected_groups="$(printf '%s\n' $expected_groups | tr ' ' '\n' | sort -n | uniq | tr '\n' ' ' | sed 's/[[:space:]]*$//')"
    [[ "$actual_groups" == "$expected_groups" ]] \
      || fail "Java process has an unexpected supplementary group set: $java_groups"
    [[ "$plain_access" == 0 ]] || fail 'plain runuser probe unexpectedly retains a group outside the wrapper contract'
    [[ "$supplemented_access" == 1 ]] || fail 'controlled supplementary-group directory access failed'

    guacd_user="$(docker inspect -f '{{.Config.User}}' "$guacd_id" | tr -d '\r')"
    [[ "$guacd_user" == 1000:1000 ]] || fail "guacd must remain 1000:1000, got $guacd_user"
    guac_mount="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/transfer"}}{{.Name}}|{{.RW}}{{end}}{{end}}' "$guacamole_id" | tr -d '\r')"
    guacd_mount="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/transfer"}}{{.Name}}|{{.RW}}{{end}}{{end}}' "$guacd_id" | tr -d '\r')"
    guac_volume="${guac_mount%%|*}"
    guacd_volume="${guacd_mount%%|*}"
    [[ -n "$guac_volume" && "$guac_volume" == "$guacd_volume" ]] \
      || fail 'Guacamole and guacd do not use the same transfer volume'
    [[ "$guac_mount" == *'|false' ]] || fail 'Guacamole transfer mount is not read-only'
    [[ "$guacd_mount" == *'|true' ]] || fail 'guacd transfer mount is not read-write'
    if docker exec --user 0 "$guacamole_id" sh -ec '
      set -eu
      dir="$1"
      group="$2"
      runuser --user guacamole --group guacamole --supp-group "$group" -- sh -ec "touch \"$dir/should-not-write\""
    ' sh /transfer "$transfer_group"; then
      fail 'Guacamole identity can write to the read-only transfer mount'
    fi
    echo 'RESULT: PASS'
    echo 'MODE: candidate'
    echo "JAVA_PID=$java_pid"
    echo "JAVA_UID_GID=$java_uid:$java_gid"
    echo "JAVA_GROUPS=$java_groups"
    echo "TRANSFER_GID=$transfer_gid"
    echo 'JAVA_CURRENT_GROUPS_DIRECTORY_ACCESS=PASS'
    echo 'GUACAMOLE_TRANSFER_READ_ONLY=PASS'
    echo 'GUACD_TRANSFER_READ_WRITE=PASS'
    ;;
esac
