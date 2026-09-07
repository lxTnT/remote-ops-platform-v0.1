#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
fixture="$(mktemp -d "${TMPDIR:-/tmp}/fe012-16ad-test.XXXXXXXX")"
cleanup() { rm -rf -- "$fixture"; }
trap cleanup EXIT INT TERM
mkdir -p "$fixture/root/scripts" "$fixture/bin"
cp "$REPO_ROOT/deploy/p2-003/scripts/fe012-16a-transfer-volume-diagnostic.sh" "$fixture/root/scripts/"
cp "$REPO_ROOT/deploy/p2-003/scripts/fe012-16a-guacd-probe.sh" "$fixture/root/scripts/"
printf 'COMPOSE_PROJECT_NAME=fictional\n' > "$fixture/root/.env"
printf 'services: {}\n' > "$fixture/root/docker-compose.yml"

cat > "$fixture/bin/docker" <<'MOCK'
#!/usr/bin/env bash
set -eu
case_name="${FE012_TEST_CASE:-pass}"
if [[ "${1:-}" == compose ]]; then
  printf '%064d\n' 0 | tr '0' 'a'
  exit 0
fi
if [[ "${1:-}" == inspect ]]; then
  format="${3:-}"
  if [[ "$format" == *Config.User* ]]; then
    echo '1000:1000'
  elif [[ "$format" == *Mounts* ]]; then
    case "$case_name" in
      extra_mount) printf '/transfer|volume|true|/fictional/source\n/extra|bind|true|/fictional/extra\n' ;;
      read_only) printf '/transfer|volume|false|/fictional/source\n' ;;
      *) printf '/transfer|volume|true|/fictional/source\n' ;;
    esac
  fi
  exit 0
fi
if [[ "${1:-}" == exec ]]; then
  if [[ " $* " == *' sh -ec '* ]]; then
    echo '1000:1000'
    exit 0
  fi
  cat >/dev/null
  case "$case_name" in
    wrong_group) printf 'LEASE_STAT=0:2000:770\nDOWNLOAD_STAT=0:2000:770\nPROBE_REASON=PASS\n' ;;
    wrong_mode) printf 'LEASE_STAT=0:1000:750\nDOWNLOAD_STAT=0:1000:750\nPROBE_REASON=PASS\n' ;;
    missing_download) printf 'PROBE_REASON=DOWNLOAD_DIRECTORY_MISSING\n'; exit 22 ;;
    *) printf 'LEASE_STAT=0:1000:770\nDOWNLOAD_STAT=0:1000:770\nPROBE_REASON=PASS\n' ;;
  esac
  exit 0
fi
exit 90
MOCK
chmod +x "$fixture/bin/docker"

script="$fixture/root/scripts/fe012-16a-transfer-volume-diagnostic.sh"
drive='/transfer/abcdefghijklmnopqrstuvwx'
lease='00000000-0000-0000-0000-000000000123'
connection='0123456789abcdef'

run_case() {
  local case_name="$1" expected_status="$2" expected_reason="${3:-}"
  set +e
  output="$(PATH="$fixture/bin:$PATH" FE012_TEST_CASE="$case_name" bash "$script" "$drive" "$lease" "$connection" 2>&1)"
  status=$?
  set -e
  [[ "$status" -eq "$expected_status" ]] || { echo "unexpected status for $case_name: $status"; exit 1; }
  if [[ -n "$expected_reason" ]]; then
    grep -Fq "REASON_CODE: $expected_reason" <<<"$output" || { echo "missing reason for $case_name"; exit 1; }
  else
    grep -Fq 'RESULT: PASS' <<<"$output" || { echo "missing pass for $case_name"; exit 1; }
    grep -Eq '^LEASE_ID_DIGEST: [0-9a-f]{16}$' <<<"$output" || { echo 'lease digest missing'; exit 1; }
    ! grep -Fq "$lease" <<<"$output" || { echo 'raw lease leaked'; exit 1; }
    ! grep -Fq "$drive" <<<"$output" || { echo 'raw drive path leaked'; exit 1; }
  fi
}

run_case pass 0
run_case extra_mount 1 GUACD_EXTRA_MOUNT_REJECTED
run_case read_only 1 TRANSFER_MOUNT_CONTRACT_MISMATCH
run_case wrong_group 1 LEASE_NUMERIC_PERMISSION_MISMATCH
run_case wrong_mode 1 LEASE_NUMERIC_PERMISSION_MISMATCH
run_case missing_download 1 DOWNLOAD_DIRECTORY_MISSING

real_probe="$REPO_ROOT/deploy/p2-003/scripts/fe012-16a-guacd-probe.sh"
probe_root="$fixture/probe-root"
probe_lease='abcdefghijklmnopqrstuvwx'
mkdir -p "$probe_root/$probe_lease/Download"
chmod 0770 "$probe_root/$probe_lease" "$probe_root/$probe_lease/Download"
printf 'do-not-touch' > "$probe_root/$probe_lease/Download/.fe012-diag.00000000"
probe_output="$(sh "$real_probe" "$probe_lease" "$probe_root")"
grep -Fq 'PROBE_REASON=PASS' <<<"$probe_output"
[[ "$(cat "$probe_root/$probe_lease/Download/.fe012-diag.00000000")" == 'do-not-touch' ]]
[[ "$(find "$probe_root/$probe_lease/Download" -mindepth 1 -maxdepth 1 ! -name '.fe012-diag.00000000' -print -quit)" == '' ]]
set +e
realpath_output="$(sh "$real_probe" "$probe_lease" "$probe_root/../probe-root" 2>&1)"
realpath_status=$?
set -e
[[ "$realpath_status" -ne 0 ]] && grep -Fq 'TRANSFER_ROOT_REALPATH_MISMATCH' <<<"$realpath_output"
mkdir -p "$fixture/symlink-target"
rm "$probe_root/$probe_lease/Download/.fe012-diag.00000000"
rmdir "$probe_root/$probe_lease/Download"
ln -s "$fixture/symlink-target" "$probe_root/$probe_lease/Download"
set +e
symlink_output="$(sh "$real_probe" "$probe_lease" "$probe_root" 2>&1)"
symlink_status=$?
set -e
[[ "$symlink_status" -ne 0 ]] && grep -Fq 'DOWNLOAD_DIRECTORY_SYMLINK' <<<"$symlink_output"

observer="$REPO_ROOT/deploy/p2-003/scripts/fe012-16d-control-path-observer.sh"
set +e
invalid_output="$(bash "$observer" 59 0123456789abcdef 2>&1)"
invalid_status=$?
set -e
[[ "$invalid_status" -ne 0 ]] && grep -Fq 'DURATION_OUT_OF_RANGE' <<<"$invalid_output"

echo 'RESULT: PASS'
echo 'CHECK: FE012_16AD_RUNTIME_SCRIPT_NEGATIVES'
