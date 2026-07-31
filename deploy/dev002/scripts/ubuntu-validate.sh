#!/usr/bin/env bash
set -Eeuo pipefail

fail() {
  printf 'RESULT: FAIL\nREASON: %s\n' "$1" >&2
  exit 1
}

root_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
cd "$root_dir"
[[ -f .env ]] || fail '.env is missing; create it with mode 600 and real company-only values'
[[ "$(stat -c '%a' .env)" == '600' ]] || fail '.env must have mode 600'
grep -q 'local-development-only\|local-root-development-only' .env && fail 'example passwords remain in .env'

env_value() {
  local key="$1"
  awk -F= -v key="$key" '$1 == key {sub(/^[^=]*=/, ""); print; exit}' .env
}

expected_project="${COMPOSE_PROJECT_NAME:-$(env_value COMPOSE_PROJECT_NAME)}"
expected_project="${expected_project:-remote-ops-dev002}"
expected_database="${MYSQL_DATABASE:-$(env_value MYSQL_DATABASE)}"
expected_database="${expected_database:-remote_ops_dev002}"
app_database_url="${APP_DATABASE_URL:-$(env_value APP_DATABASE_URL)}"
configured_volume="$(env_value MYSQL_VOLUME_NAME)"
[[ "$expected_project" != 'remote-ops-dev' ]] || fail 'refusing the P1 Compose project remote-ops-dev'
[[ "$expected_database" != 'remote_ops' ]] || fail 'refusing the P1 database remote_ops'
[[ "$configured_volume" != 'mysql84-data' ]] || fail 'refusing the P1 volume mysql84-data'
[[ ! "$app_database_url" =~ /remote_ops([?]|$) ]] || fail 'refusing an APP_DATABASE_URL for remote_ops'

compose() {
  docker compose --env-file .env -f deploy/dev002/docker-compose.yml "$@"
}

compose config --quiet
configured_volumes="$(compose config --volumes)"
grep -Fxq 'dev002-mysql84-data' <<<"$configured_volumes" || fail 'Compose does not select dev002-mysql84-data'
! grep -Fxq 'mysql84-data' <<<"$configured_volumes" || fail 'Compose selected the P1 volume mysql84-data'
compose up -d mysql

container_id="$(compose ps -q mysql)"
[[ -n "$container_id" ]] || fail 'MySQL container was not created'
actual_project="$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}}' "$container_id")"
[[ "$actual_project" == "$expected_project" ]] || fail "unexpected Compose project: $actual_project"
[[ "$actual_project" != 'remote-ops-dev' ]] || fail 'refusing the P1 Compose project remote-ops-dev'
health='starting'
for _ in $(seq 1 60); do
  health="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}starting{{end}}' "$container_id")"
  [[ "$health" == 'healthy' ]] && break
  sleep 2
done
[[ "$health" == 'healthy' ]] || fail "MySQL healthcheck did not reach healthy: $health"

compose exec -T mysql sh -c \
  'mysql -uroot -p"$MYSQL_ROOT_PASSWORD" -NBe "SELECT VERSION(), @@default_storage_engine, @@character_set_server, @@collation_server, @@session.time_zone"' \
  | tee /tmp/remote-ops-dev002-mysql-version.txt
grep -q '^8\.4' /tmp/remote-ops-dev002-mysql-version.txt || fail 'MySQL is not 8.4'
grep -q 'InnoDB' /tmp/remote-ops-dev002-mysql-version.txt || fail 'default storage engine is not InnoDB'
grep -q 'utf8mb4' /tmp/remote-ops-dev002-mysql-version.txt || fail 'server character set is not utf8mb4'
grep -Eq '\+00:00$' /tmp/remote-ops-dev002-mysql-version.txt || fail 'MySQL session time_zone is not +00:00'
actual_database="$(compose exec -T mysql sh -c 'mysql -uroot -p"$MYSQL_ROOT_PASSWORD" "$MYSQL_DATABASE" -NBe "SELECT DATABASE()"')"
[[ "$actual_database" == "$expected_database" ]] || fail "unexpected MySQL database: $actual_database"

compose --profile validation run --rm backend-validator alembic -c alembic.ini upgrade head
compose --profile validation run --rm backend-validator alembic -c alembic.ini downgrade base
compose --profile validation run --rm backend-validator alembic -c alembic.ini upgrade head
compose --profile validation run --rm backend-validator alembic -c alembic.ini current

backup_file="/tmp/remote-ops-dev002-$(date -u +%Y%m%dT%H%M%SZ).sql"
compose exec -T mysql sh -c \
  'mysqldump --single-transaction --routines --triggers --events --set-gtid-purged=OFF -uroot -p"$MYSQL_ROOT_PASSWORD" "$MYSQL_DATABASE"' > "$backup_file"
[[ -s "$backup_file" ]] || fail 'mysqldump produced an empty backup'
compose exec -T mysql sh -c \
  'mysqladmin -uroot -p"$MYSQL_ROOT_PASSWORD" --force drop "$MYSQL_DATABASE" && mysqladmin -uroot -p"$MYSQL_ROOT_PASSWORD" --default-character-set=utf8mb4 create "$MYSQL_DATABASE"'
compose exec -T mysql sh -c \
  'mysql -uroot -p"$MYSQL_ROOT_PASSWORD" "$MYSQL_DATABASE"' < "$backup_file"
compose --profile validation run --rm backend-validator alembic -c alembic.ini current
compose --profile validation run --rm \
  -e RUN_MYSQL_RUNTIME_TESTS=1 backend-validator python -m pytest
rm -f -- "$backup_file" /tmp/remote-ops-dev002-mysql-version.txt
printf 'RESULT: PASS\n'
