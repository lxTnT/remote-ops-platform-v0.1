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

docker compose --env-file .env -f deploy/dev/docker-compose.yml config --quiet
docker compose --env-file .env -f deploy/dev/docker-compose.yml up -d mysql

container_id="$(docker compose --env-file .env -f deploy/dev/docker-compose.yml ps -q mysql)"
[[ -n "$container_id" ]] || fail 'MySQL container was not created'
health='starting'
for _ in $(seq 1 60); do
  health="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}starting{{end}}' "$container_id")"
  [[ "$health" == 'healthy' ]] && break
  sleep 2
done
[[ "$health" == 'healthy' ]] || fail "MySQL healthcheck did not reach healthy: $health"

docker compose --env-file .env -f deploy/dev/docker-compose.yml exec -T mysql sh -c \
  'mysql -uroot -p"$MYSQL_ROOT_PASSWORD" -NBe "SELECT VERSION(), @@default_storage_engine, @@character_set_server, @@collation_server, @@session.time_zone"' \
  | tee /tmp/remote-ops-mysql-version.txt
grep -q '^8\.4' /tmp/remote-ops-mysql-version.txt || fail 'MySQL is not 8.4'
grep -q 'InnoDB' /tmp/remote-ops-mysql-version.txt || fail 'default storage engine is not InnoDB'
grep -q 'utf8mb4' /tmp/remote-ops-mysql-version.txt || fail 'server character set is not utf8mb4'

docker compose --profile validation --env-file .env -f deploy/dev/docker-compose.yml build backend-validator
docker compose --profile validation --env-file .env -f deploy/dev/docker-compose.yml run --rm backend-validator alembic -c alembic.ini upgrade head
docker compose --profile validation --env-file .env -f deploy/dev/docker-compose.yml run --rm backend-validator alembic -c alembic.ini downgrade base
docker compose --profile validation --env-file .env -f deploy/dev/docker-compose.yml run --rm backend-validator alembic -c alembic.ini upgrade head
docker compose --profile validation --env-file .env -f deploy/dev/docker-compose.yml run --rm backend-validator alembic -c alembic.ini current

backup_file="/tmp/remote-ops-dev-$(date -u +%Y%m%dT%H%M%SZ).sql"
docker compose --env-file .env -f deploy/dev/docker-compose.yml exec -T mysql sh -c \
  'mysqldump --single-transaction --routines --triggers --events --set-gtid-purged=OFF -uroot -p"$MYSQL_ROOT_PASSWORD" "$MYSQL_DATABASE"' > "$backup_file"
[[ -s "$backup_file" ]] || fail 'mysqldump produced an empty backup'
docker compose --env-file .env -f deploy/dev/docker-compose.yml exec -T mysql sh -c \
  'mysqladmin -uroot -p"$MYSQL_ROOT_PASSWORD" --force drop "$MYSQL_DATABASE" && mysqladmin -uroot -p"$MYSQL_ROOT_PASSWORD" --default-character-set=utf8mb4 create "$MYSQL_DATABASE"'
docker compose --env-file .env -f deploy/dev/docker-compose.yml exec -T mysql sh -c \
  'mysql -uroot -p"$MYSQL_ROOT_PASSWORD" "$MYSQL_DATABASE"' < "$backup_file"
docker compose --profile validation --env-file .env -f deploy/dev/docker-compose.yml run --rm backend-validator alembic -c alembic.ini current
docker compose --profile validation --env-file .env -f deploy/dev/docker-compose.yml run --rm backend-validator pytest
rm -f -- "$backup_file" /tmp/remote-ops-mysql-version.txt
printf 'RESULT: PASS\n'
