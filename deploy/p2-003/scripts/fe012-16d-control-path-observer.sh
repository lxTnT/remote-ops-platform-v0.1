#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"
duration="${1:-480}"
lease_digest="${2:-}"
[[ "$duration" =~ ^[0-9]+$ ]] || { echo 'RESULT: FAIL'; echo 'REASON_CODE: DURATION_INVALID'; exit 1; }
(( duration >= 60 && duration <= 600 )) || { echo 'RESULT: FAIL'; echo 'REASON_CODE: DURATION_OUT_OF_RANGE'; exit 1; }
[[ "$lease_digest" =~ ^[0-9a-f]{16}$ ]] || { echo 'RESULT: FAIL'; echo 'REASON_CODE: LEASE_DIGEST_INVALID'; exit 1; }
[[ -f "$ROOT_DIR/.env" ]] || { echo 'RESULT: FAIL'; echo 'REASON_CODE: ENV_FILE_MISSING'; exit 1; }

project_name="$(awk -F= '$0 !~ /^[[:space:]]*#/ && $1 == "COMPOSE_PROJECT_NAME" {sub(/^[^=]*=/, ""); print; exit}' "$ROOT_DIR/.env")"
project_name="${project_name:-remote-ops-p2-003}"
compose=(docker compose --project-name "$project_name" --project-directory "$ROOT_DIR" --env-file "$ROOT_DIR/.env" -f "$ROOT_DIR/docker-compose.yml")
monotonic_ms() { awk '{printf "%.0f", $1 * 1000}' /proc/uptime; }
origin_monotonic_ms="$(monotonic_ms)"
diagnostic_key="$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')"
safe_log="$(mktemp "${TMPDIR:-/tmp}/fe012-16d-safe.XXXXXXXX")"
cleanup() { rm -f -- "$safe_log"; }
trap cleanup EXIT INT TERM

digest() { printf '%s' "$1" | sha256sum | awk '{print substr($1,1,16)}'; }
container_id() { "${compose[@]}" ps -q "$1" 2>/dev/null || true; }
container_state() {
  local service="$1" cid state health
  cid="$(container_id "$service")"
  if [[ ! "$cid" =~ ^[0-9a-f]{64}$ ]]; then printf 'MISSING|UNKNOWN'; return; fi
  state="$(docker inspect --format '{{.State.Status}}' "$cid" 2>/dev/null || true)"
  health="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$cid" 2>/dev/null || true)"
  printf '%s|%s:%s' "$(digest "$cid")" "${state:-unknown}" "${health:-unknown}"
}
gateway_probe() {
  local cid
  cid="$(container_id gateway)"
  [[ "$cid" =~ ^[0-9a-f]{64}$ ]] || { printf 'GATEWAY_MISSING|GATEWAY_MISSING'; return; }
  docker exec -e FE012_DIAGNOSTIC_KEY="$diagnostic_key" "$cid" python -c 'import hashlib,hmac,socket,ssl,urllib.request,os
try:
 a=socket.gethostbyname("api")
 d=hmac.new(os.environ["FE012_DIAGNOSTIC_KEY"].encode(),a.encode(),hashlib.sha256).hexdigest()[:16]
except Exception:
 print("DNS_UNAVAILABLE|API_HEALTH_UNAVAILABLE"); raise SystemExit(0)
try:
 c=ssl.create_default_context(cafile="/run/secrets/api_tls_ca")
 urllib.request.urlopen("https://api:8443/health",context=c,timeout=1).read(1024)
 print(d+"|PASS")
except Exception:
 print(d+"|FAIL")' 2>/dev/null || printf 'DNS_UNAVAILABLE|API_HEALTH_UNAVAILABLE'
}
collect_safe_logs() {
  local cid
  cid="$(container_id guacamole)"
  if [[ "$cid" =~ ^[0-9a-f]{64}$ ]]; then
    docker logs --since 5s --timestamps "$cid" 2>/dev/null \
      | sed -nE 's/^([^ ]+) .*LEASE_TRANSFER_DIAGNOSTIC (event=STATUS_POLL.*)$/LOG_UTC=\1 LAYER=JAVA_MONITOR \2/p' \
      | grep -F "protocol=$lease_digest" >> "$safe_log" || true
  fi
  cid="$(container_id gateway)"
  if [[ "$cid" =~ ^[0-9a-f]{64}$ ]]; then
    docker logs --since 5s --timestamps "$cid" 2>/dev/null \
      | sed -nE 's/^([^ ]+) .*"POST \/v1\/extension\/transfer-status HTTP\/1\.[01]" ([0-9]{3}).*$/LOG_UTC=\1 LAYER=GATEWAY_ROUTE STATUS=\2/p' \
      >> "$safe_log" || true
  fi
  cid="$(container_id api)"
  if [[ "$cid" =~ ^[0-9a-f]{64}$ ]]; then
    docker logs --since 5s --timestamps "$cid" 2>/dev/null \
      | sed -nE 's/^([^ ]+) .*"POST \/api\/v1\/guacamole\/transfer-status HTTP\/1\.[01]" ([0-9]{3}).*$/LOG_UTC=\1 LAYER=API_CONTROL STATUS=\2/p' \
      >> "$safe_log" || true
  fi
}

echo 'MODE: DIAGNOSTIC_ONLY'
echo 'CHECK: FE012_16D_CONTROL_PATH'
echo 'INTERVAL_SECONDS: 2'
echo "LEASE_ID_DIGEST: $lease_digest"
while (( $(monotonic_ms) - origin_monotonic_ms <= duration * 1000 )); do
  current_monotonic_ms="$(monotonic_ms)"
  elapsed_ms=$(( current_monotonic_ms - origin_monotonic_ms ))
  epoch_ms="$(date +%s%3N)"
  observed_utc="$(date -u +%Y-%m-%dT%H:%M:%S.%3NZ)"
  api="$(container_state api)"
  gateway="$(container_state gateway)"
  guacamole="$(container_state guacamole)"
  gateway_probe_result="$(gateway_probe)"
  echo "MONOTONIC_MS=$current_monotonic_ms OBSERVED_EPOCH_MS=$epoch_ms OBSERVED_UTC=$observed_utc T_PLUS_MS=$elapsed_ms API=$api GATEWAY=$gateway GUACAMOLE=$guacamole GATEWAY_API_DNS_HMAC=${gateway_probe_result%%|*} GATEWAY_TO_API_HEALTH=${gateway_probe_result#*|}"
  collect_safe_logs
  sleep 2
done

echo 'CONTROL_PATH_EVENTS_BEGIN'
sort -u "$safe_log" | head -n 768
echo 'CONTROL_PATH_EVENTS_END'
echo 'RESULT: PASS'
echo 'NOTE: observation completed; PASS means collection succeeded, not defect closure'
