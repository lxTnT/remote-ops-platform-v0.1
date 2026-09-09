#!/usr/bin/env bash
# Compatibility filename; D-104 uses the existing daemon, never starts a daemon.
set -Eeuo pipefail
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
# This helper owns the snapshot, archive checks and atomic evidence publication.
exec python3 "${script_dir}/existing-host-native-load.py" "$@"
