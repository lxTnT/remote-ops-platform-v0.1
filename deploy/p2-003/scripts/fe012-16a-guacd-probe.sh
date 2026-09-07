#!/usr/bin/env sh
set -eu

lease_dir="${1:-}"
transfer_root="${2:-/transfer}"
case "$lease_dir" in (*[!A-Za-z0-9_-]*|'') echo 'PROBE_REASON=LEASE_DIRECTORY_ARGUMENT_INVALID'; exit 19;; esac
[ ! -L "$transfer_root" ] || { echo 'PROBE_REASON=TRANSFER_ROOT_SYMLINK'; exit 20; }
root_real="$(readlink -f "$transfer_root")"
[ "$root_real" = "$transfer_root" ] || { echo 'PROBE_REASON=TRANSFER_ROOT_REALPATH_MISMATCH'; exit 21; }
lease_path="$transfer_root/$lease_dir"
download_path="$lease_path/Download"
[ -d "$lease_path" ] || { echo 'PROBE_REASON=LEASE_DIRECTORY_MISSING'; exit 22; }
[ ! -L "$lease_path" ] || { echo 'PROBE_REASON=LEASE_DIRECTORY_SYMLINK'; exit 23; }
[ -d "$download_path" ] || { echo 'PROBE_REASON=DOWNLOAD_DIRECTORY_MISSING'; exit 24; }
[ ! -L "$download_path" ] || { echo 'PROBE_REASON=DOWNLOAD_DIRECTORY_SYMLINK'; exit 25; }
lease_real="$(readlink -f "$lease_path")"
download_real="$(readlink -f "$download_path")"
[ "$lease_real" = "$lease_path" ] || { echo 'PROBE_REASON=LEASE_REALPATH_MISMATCH'; exit 26; }
[ "$download_real" = "$download_path" ] || { echo 'PROBE_REASON=DOWNLOAD_REALPATH_MISMATCH'; exit 27; }
echo "LEASE_STAT=$(stat -c '%u:%g:%a' "$lease_path")"
echo "DOWNLOAD_STAT=$(stat -c '%u:%g:%a' "$download_path")"
probe="$(mktemp "$download_path/.fe012-diag.XXXXXXXX")" \
  || { echo 'PROBE_REASON=DOWNLOAD_PROBE_CREATE_REFUSED'; exit 28; }
cleanup() { rm -f -- "$probe"; }
trap cleanup EXIT INT TERM
umask 007
printf 'x' > "$probe" || { echo 'PROBE_REASON=DOWNLOAD_OPEN_REFUSED'; exit 29; }
[ "$(wc -c < "$probe")" -eq 1 ] || { echo 'PROBE_REASON=DOWNLOAD_WRITE_MISMATCH'; exit 30; }
rm -f -- "$probe" || { echo 'PROBE_REASON=DOWNLOAD_DELETE_REFUSED'; exit 31; }
trap - EXIT INT TERM
echo 'PROBE_REASON=PASS'
