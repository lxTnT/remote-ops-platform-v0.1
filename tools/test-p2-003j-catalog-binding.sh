#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source_script="$repo_root/deploy/p2-003/scripts/verify-guacamole-catalog-binding.sh"
[[ -f "$source_script" ]] || {
  echo 'RESULT: FAIL'
  echo 'REASON: catalog binding verifier is missing'
  exit 1
}

tmp_root="$(mktemp -d)"
cleanup() { rm -rf -- "$tmp_root"; }
trap cleanup EXIT

deploy_root="$tmp_root/deploy/p2-003"
mkdir -p "$deploy_root/scripts" "$tmp_root/bin" "$tmp_root/runtime"
cp "$source_script" "$deploy_root/scripts/verify-guacamole-catalog-binding.sh"
printf '%s\n' 'services: {}' > "$deploy_root/docker-compose.yml"
printf '%s\n' 'COMPOSE_PROJECT_NAME=remote-ops-catalog-test' \
  'GUACAMOLE_CONNECTION_CATALOG_HOST_PATH=../../runtime/catalog.properties' \
  > "$deploy_root/.env"
printf '%s\n' 'connection.test.protocol=rdp' > "$tmp_root/runtime/catalog.properties"

host_digest="$(sha256sum "$tmp_root/runtime/catalog.properties" | awk '{print $1}')"
cat > "$tmp_root/bin/docker" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
case " $* " in
  *' config --quiet '*) exit 0 ;;
  *' ps --status running --services guacamole '*) printf '%s\n' guacamole ;;
  *' exec -T guacamole '*) printf '%s  %s\n' "${FAKE_CONTAINER_DIGEST:?}" /tmp/connection_catalog ;;
  *) echo "unexpected docker invocation" >&2; exit 97 ;;
esac
SH
chmod +x "$tmp_root/bin/docker" "$deploy_root/scripts/verify-guacamole-catalog-binding.sh"

output="$(PATH="$tmp_root/bin:$PATH" FAKE_CONTAINER_DIGEST="$host_digest" \
  bash "$deploy_root/scripts/verify-guacamole-catalog-binding.sh")"
grep -Fq 'RESULT: PASS' <<<"$output"
grep -Fq 'CHECK: guacamole-running-catalog-matches-host' <<<"$output"
if grep -Eq '[0-9a-f]{64}' <<<"$output"; then
  echo 'RESULT: FAIL'
  echo 'REASON: catalog digest was disclosed'
  exit 1
fi

if PATH="$tmp_root/bin:$PATH" FAKE_CONTAINER_DIGEST="$(printf 'f%.0s' {1..64})" \
  bash "$deploy_root/scripts/verify-guacamole-catalog-binding.sh" >"$tmp_root/mismatch.out" 2>&1; then
  echo 'RESULT: FAIL'
  echo 'REASON: stale Guacamole catalog was accepted'
  exit 1
fi
grep -Fq 'RESULT: FAIL' "$tmp_root/mismatch.out"
grep -Fq 'reload-guacamole-catalog' "$tmp_root/mismatch.out"
if grep -Eq '[0-9a-f]{64}' "$tmp_root/mismatch.out"; then
  echo 'RESULT: FAIL'
  echo 'REASON: mismatch output disclosed a catalog digest'
  exit 1
fi

echo 'RESULT: PASS'
echo 'CHECK: p2-003j-running-catalog-binding-positive-negative'
