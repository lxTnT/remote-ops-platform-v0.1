#!/usr/bin/env bash
# Shared flat-v2/explicit-legacy path resolution for deployed shell consumers.
# The helper prints only fixed identity fields; failures are fixed-code exits.

layout_script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
layout_helper="$layout_script_dir/runtime-layout.py"
layout_bootstrap_python=/usr/bin/python3
if [[ ! -x "$layout_bootstrap_python" ]]; then
  layout_bootstrap_python=/usr/local/bin/python3
fi
if [[ ! -x "$layout_bootstrap_python" ]]; then
  echo 'RUNTIME_LAYOUT_ERROR=BOOTSTRAP_UNAVAILABLE' >&2
  return 1 2>/dev/null || exit 1
fi
if [[ ! -r "$layout_helper" ]]; then
  echo 'RUNTIME_LAYOUT_ERROR=HELPER_MISSING' >&2
  return 1 2>/dev/null || exit 1
fi
layout_package_root="$(cd "$layout_script_dir/.." && pwd)"
layout_manifest_helper_path='scripts/runtime-layout.py'
if [[ "$(basename "$layout_package_root")" == p2-003 && "$(basename "$(dirname "$layout_package_root")")" == deploy ]]; then
  layout_package_root="$(cd "$layout_script_dir/../../.." && pwd)"
  layout_manifest_helper_path='deploy/p2-003/scripts/runtime-layout.py'
fi
if ! "$layout_bootstrap_python" -I -B - "$layout_package_root" "$layout_manifest_helper_path" "$layout_helper" <<'PY'
import hashlib
import os
import re
import stat
import sys
from pathlib import Path


def reject(code: str) -> None:
    print(f"RUNTIME_LAYOUT_ERROR={code}", file=sys.stderr)
    raise SystemExit(1)


package_root = Path(sys.argv[1])
manifest_relative = sys.argv[2]
helper = Path(sys.argv[3])
manifest = package_root / "MANIFEST-SHA256.txt"


def regular(path: Path, *, executable: bool = False) -> os.stat_result:
    try:
        info = path.lstat()
    except OSError:
        reject("HELPER_TRUST_INVALID")
    if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_nlink != 1:
        reject("HELPER_TRUST_INVALID")
    if os.name == "posix" and info.st_uid != 0:
        reject("HELPER_OWNER_INVALID")
    mode = stat.S_IMODE(info.st_mode)
    if executable:
        if mode != 0o755:
            reject("HELPER_PERMISSIONS_INVALID")
    elif mode & 0o022:
        reject("HELPER_PERMISSIONS_INVALID")
    return info


regular(manifest)
regular(helper, executable=True)
try:
    if helper.resolve(strict=True) != (package_root / manifest_relative).resolve(strict=True):
        reject("HELPER_TRUST_INVALID")
except OSError:
    reject("HELPER_TRUST_INVALID")

try:
    text = manifest.read_bytes().decode("ascii")
except (OSError, UnicodeDecodeError):
    reject("MANIFEST_INVALID")
if "\r" in text:
    reject("MANIFEST_INVALID")
expected = None
for line in text.splitlines():
    if not line:
        continue
    match = re.fullmatch(r"([0-9a-f]{64})  ([^/].*)", line)
    if match is None:
        reject("MANIFEST_INVALID")
    digest, relative = match.groups()
    parts = relative.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        reject("MANIFEST_INVALID")
    if relative == manifest_relative:
        if expected is not None:
            reject("MANIFEST_INVALID")
        expected = digest
if expected is None:
    reject("MANIFEST_HASH_MISMATCH")
try:
    actual = hashlib.sha256(helper.read_bytes()).hexdigest()
except OSError:
    reject("HELPER_TRUST_INVALID")
if actual != expected:
    reject("MANIFEST_HASH_MISMATCH")
PY
then
  return 1 2>/dev/null || exit 1
fi
layout_resolve_json() {
  "$layout_bootstrap_python" -I -B "$layout_helper" --allow-legacy "${1:-$layout_script_dir}"
}
layout_json="$(layout_resolve_json "$layout_script_dir")" || return 1 2>/dev/null || exit 1
layout_value_from() {
  "$layout_bootstrap_python" -I -B - "$1" "$2" <<'PY'
import json
import sys
value = json.loads(sys.argv[2]).get(sys.argv[1])
if value is None:
    raise SystemExit(1)
print(value)
PY
}
layout_value() {
  layout_value_from "$1" "$layout_json"
}
LAYOUT_JSON="$layout_json"
LAYOUT_PACKAGE_ROOT="$(layout_value root)" || return 1 2>/dev/null || exit 1
LAYOUT_RUNTIME_ROOT="$(layout_value runtime_root)" || return 1 2>/dev/null || exit 1
LAYOUT_SCRIPT_ROOT="$(layout_value script_root)" || return 1 2>/dev/null || exit 1
LAYOUT_ENV_FILE="$LAYOUT_RUNTIME_ROOT/.env"
LAYOUT_COMPOSE_FILE="$LAYOUT_RUNTIME_ROOT/docker-compose.yml"
LAYOUT_IMAGE_DIR="$LAYOUT_RUNTIME_ROOT/offline-images"
layout_env_value_file() {
  "$layout_bootstrap_python" -I -B - "$1" "$2" "$LAYOUT_SCRIPT_ROOT/runtime_release" "$LAYOUT_PACKAGE_ROOT" <<'PY'
import hashlib
import os
import stat
import sys
import types
from pathlib import Path

env_path = Path(sys.argv[1])
key = sys.argv[2]
runtime_package = Path(sys.argv[3])
try:
    metadata = env_path.lstat()
    if (
        not stat.S_ISREG(metadata.st_mode)
        or stat.S_ISLNK(metadata.st_mode)
        or metadata.st_nlink != 1
        or (os.name == "posix" and metadata.st_uid != 0)
        or stat.S_IMODE(metadata.st_mode) & 0o022
    ):
        raise ValueError
    package_root = Path(sys.argv[4])
    manifest = package_root / 'MANIFEST-SHA256.txt'
    declared = dict(line.split('  ', 1)[::-1] for line in manifest.read_text(encoding='ascii').splitlines())
    sources = []
    for stem in ('__init__', 'core', 'config'):
        path = runtime_package / (stem + '.py')
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != 0 or info.st_mode & 0o022):
            raise ValueError
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, 'rb') as stream:
            payload = stream.read()
        if hashlib.sha256(payload).hexdigest() != declared.get(path.relative_to(package_root).as_posix()):
            raise ValueError
        sources.append((stem, path, payload))
    for stem, path, payload in sources:
        name = 'runtime_release' if stem == '__init__' else 'runtime_release.' + stem
        module = types.ModuleType(name)
        module.__file__ = str(path)
        module.__package__ = 'runtime_release'
        if stem == '__init__':
            module.__path__ = []
        sys.modules[name] = module
        exec(compile(payload, str(path), 'exec', dont_inherit=True), module.__dict__)
    parse_env = sys.modules['runtime_release.config'].parse_env
    read_ordinary = sys.modules['runtime_release.core'].read_ordinary

    values = parse_env(
        read_ordinary(env_path, expected_uid=0).decode("utf-8"),
        schema=None,
    )
except Exception:
    raise SystemExit(2)
if key in values:
    print(values[key], end="")
PY
}
layout_env_value() {
  layout_env_value_file "$LAYOUT_ENV_FILE" "$1"
}
