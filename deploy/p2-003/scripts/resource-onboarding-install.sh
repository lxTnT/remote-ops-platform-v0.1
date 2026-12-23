#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
unit_name='remote-ops-resource-onboarding.service'
unit_path="/etc/systemd/system/$unit_name"
profile_dir='/etc/remote-ops/resource-onboarding'
profile_path="$profile_dir/profile.json"
action='install'
runtime_root=''; profile_source=''; source_commit=''; socket_parent=''; socket_path=''
job_root=''; registry_root=''; environment_name=''; api_project=''; api_working_dir=''
api_uid=''; api_gid=''; socket_gid=''; catalog_path=''
high_lock_path='/run/lock/remote-ops-v2-operations.lock'
control_lock_path='/run/lock/remote-ops-p2-003-proxmox-refresh-control.lock'

fail() { echo "RESOURCE_ONBOARDING_INSTALL_ERROR=$1" >&2; exit 1; }
usage() { echo 'resource-onboarding-install.sh install --runtime-root PATH --profile-source PATH --source-commit SHA --socket-parent PATH --socket-path PATH --job-root PATH --registry-root PATH --environment NAME --api-project NAME --api-working-dir PATH --api-uid UID --api-gid GID --socket-gid GID --catalog-path PATH' >&2; echo 'resource-onboarding-install.sh rollback' >&2; exit 64; }
[[ "$(id -u)" == 0 ]] || fail ROOT_REQUIRED

if (( $# > 0 )) && [[ "$1" != --* ]]; then action="$1"; shift; fi
while (( $# > 0 )); do
  case "$1" in
    --runtime-root) runtime_root="${2:-}"; shift 2 ;;
    --profile-source) profile_source="${2:-}"; shift 2 ;;
    --source-commit) source_commit="${2:-}"; shift 2 ;;
    --socket-parent) socket_parent="${2:-}"; shift 2 ;;
    --socket-path) socket_path="${2:-}"; shift 2 ;;
    --job-root) job_root="${2:-}"; shift 2 ;;
    --registry-root) registry_root="${2:-}"; shift 2 ;;
    --environment) environment_name="${2:-}"; shift 2 ;;
    --api-project) api_project="${2:-}"; shift 2 ;;
    --api-working-dir) api_working_dir="${2:-}"; shift 2 ;;
    --api-uid) api_uid="${2:-}"; shift 2 ;;
    --api-gid) api_gid="${2:-}"; shift 2 ;;
    --socket-gid) socket_gid="${2:-}"; shift 2 ;;
    --catalog-path) catalog_path="${2:-}"; shift 2 ;;
    *) usage ;;
  esac
done

if [[ "$action" == rollback ]]; then
  systemctl disable --now "$unit_name"
  systemctl reset-failed "$unit_name" || true
  exit 0
fi
[[ "$action" == install ]] || usage

for value in runtime_root profile_source source_commit socket_parent socket_path job_root registry_root environment_name api_project api_working_dir api_uid api_gid socket_gid catalog_path; do
  [[ -n "${!value}" ]] || fail "${value^^}_REQUIRED"
done
[[ "$runtime_root" == /* && "$profile_source" == /* && "$socket_parent" == /* && "$socket_path" == /* && "$job_root" == /* && "$registry_root" == /* && "$api_working_dir" == /* && "$catalog_path" == /* ]] || fail ABSOLUTE_PATH_REQUIRED
[[ "$source_commit" =~ ^[0-9a-f]{40}$ ]] || fail SOURCE_COMMIT_INVALID
[[ "$api_uid" =~ ^[0-9]+$ && "$api_gid" =~ ^[0-9]+$ && "$socket_gid" =~ ^[1-9][0-9]*$ ]] || fail NUMERIC_ID_REQUIRED
[[ "$(basename "$socket_path")" == control.sock && "$(dirname "$socket_path")" == "$socket_parent" ]] || fail SOCKET_PATH_INVALID
for shared_lock in "$high_lock_path" "$control_lock_path"; do
  [[ -f "$shared_lock" && ! -L "$shared_lock" ]] || fail SHARED_LOCK_MISSING
  shared_meta="$(stat -c '%u:%a:%h' "$shared_lock")"
  IFS=: read -r shared_uid shared_mode shared_nlink <<<"$shared_meta"
  [[ "$shared_uid" == 0 && "$shared_nlink" == 1 && "$shared_mode" =~ ^[0-7]{3}$ ]] || fail SHARED_LOCK_INVALID
  case "$shared_mode" in
    6??|7??) ;;
    *) fail SHARED_LOCK_INVALID ;;
  esac
  case "${shared_mode:1:2}" in
    *[2367]*) fail SHARED_LOCK_INVALID ;;
  esac
done

runtime_layout="$runtime_root/scripts/runtime-layout.py"
[[ -f "$runtime_layout" && ! -L "$runtime_layout" ]] || fail RUNTIME_LAYOUT_HELPER_MISSING
/usr/bin/python3 -I -B "$runtime_layout" "$runtime_root" --json --expected-source "$source_commit" >/dev/null || fail RUNTIME_MANIFEST_INVALID

/usr/bin/python3 -I -B - "$runtime_root" "$source_commit" "$profile_source" "$socket_path" "$job_root" "$registry_root" "$environment_name" "$api_project" "$api_working_dir" "$api_uid" "$api_gid" "$socket_gid" "$catalog_path" "$high_lock_path" "$control_lock_path" <<'PY'
import json, os, re, stat, sys
from pathlib import Path
root=Path(sys.argv[1]); source_commit=sys.argv[2]; profile_path=Path(sys.argv[3])
expected={"socket_path":sys.argv[4],"job_root":sys.argv[5],"registry_root":sys.argv[6],"environment":sys.argv[7],"api_project":sys.argv[8],"api_working_dir":sys.argv[9],"api_uid":int(sys.argv[10]),"api_gid":int(sys.argv[11]),"socket_gid":int(sys.argv[12]),"catalog_path":sys.argv[13]}
shared_locks=(Path(sys.argv[14]),Path(sys.argv[15]))
required={"version","socket_path","job_root","hmac_key_path","registry_root","runtime_root","environment","source_commit","catalog_path","api_project","api_working_dir","api_uid","api_gid","socket_gid","provider_values","pve_host_mapping","docker"}
def regular(path, mode=None):
    info=path.lstat()
    if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_nlink != 1: raise SystemExit(1)
    if os.name=="posix" and (info.st_uid != 0 or mode is not None and stat.S_IMODE(info.st_mode) != mode): raise SystemExit(1)
if not root.is_absolute() or root.is_symlink(): raise SystemExit(1)
for path in (root,root/"scripts",root/"scripts"/"runtime_release"):
    info=path.lstat()
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode) or os.name=="posix" and (info.st_uid != 0 or stat.S_IMODE(info.st_mode)&0o022): raise SystemExit(1)
for path in (root/"VERSION.json",root/"MANIFEST-SHA256.txt",root/"SOURCE-COMMIT.txt"): regular(path)
for relative in ("scripts/p2-003e-generate-catalog.py","scripts/runtime_release/onboarding.py","scripts/runtime_release/onboarding_service.py","scripts/runtime_release/onboarding_contract.py"): regular(root/relative)
for lock in shared_locks:
    info=lock.lstat()
    if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_nlink != 1 or info.st_uid != 0 or stat.S_IMODE(info.st_mode) & 0o022: raise SystemExit(1)
regular(profile_path,0o600)
if "\r" in profile_path.read_bytes().decode("utf-8"): raise SystemExit(1)
profile=json.loads(profile_path.read_text(encoding="utf-8"))
if not isinstance(profile,dict) or set(profile) != required or profile.get("version") != 1: raise SystemExit(1)
if profile.get("runtime_root") != str(root) or profile.get("source_commit") != source_commit: raise SystemExit(1)
for key,value in expected.items():
    if profile.get(key) != value: raise SystemExit(1)
for key in ("socket_path","job_root","hmac_key_path","registry_root","runtime_root","catalog_path","api_working_dir"):
    if not isinstance(profile.get(key),str) or not Path(profile[key]).is_absolute(): raise SystemExit(1)
if Path(profile["hmac_key_path"]) != Path(profile["job_root"]) / "hmac.key": raise SystemExit(1)
if not isinstance(profile.get("provider_values"),dict) or not isinstance(profile.get("pve_host_mapping"),dict): raise SystemExit(1)
if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}",str(profile.get("environment"))): raise SystemExit(1)
if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}",str(profile.get("api_project"))): raise SystemExit(1)
for key in ("api_uid","api_gid"):
    if type(profile.get(key)) is not int or profile[key] < 0: raise SystemExit(1)
if type(profile.get("socket_gid")) is not int or profile["socket_gid"] <= 0: raise SystemExit(1)
PY
[[ $? == 0 ]] || fail PROFILE_INVALID

if [[ -e "$job_root" || -L "$job_root" ]]; then
  [[ -d "$job_root" && ! -L "$job_root" ]] || fail JOB_ROOT_INVALID
  [[ "$(stat -c '%u:%a' "$job_root")" == '0:700' ]] || fail JOB_ROOT_PERMISSIONS_INVALID
else
  install -d -o root -g root -m 0700 "$job_root"
fi
if [[ -e "$socket_parent" || -L "$socket_parent" ]]; then
  [[ -d "$socket_parent" && ! -L "$socket_parent" ]] || fail SOCKET_PARENT_INVALID
  [[ "$(stat -c '%u:%g:%a' "$socket_parent")" == "0:${socket_gid}:710" ]] || fail SOCKET_PARENT_PERMISSIONS_INVALID
else
  install -d -o root -g "$socket_gid" -m 0710 "$socket_parent"
fi

profile_base='/etc/remote-ops'
if [[ -e "$profile_base" || -L "$profile_base" ]]; then
  [[ -d "$profile_base" && ! -L "$profile_base" ]] || fail PROFILE_BASE_INVALID
  [[ "$(stat -c '%u:%a' "$profile_base")" == '0:700' ]] || fail PROFILE_BASE_PERMISSIONS_INVALID
else
  install -d -o root -g root -m 0700 "$profile_base"
fi

if [[ -e "$profile_dir" || -L "$profile_dir" ]]; then
  [[ -d "$profile_dir" && ! -L "$profile_dir" ]] || fail PROFILE_DIR_INVALID
  [[ "$(stat -c '%u:%a' "$profile_dir")" == '0:700' ]] || fail PROFILE_DIR_PERMISSIONS_INVALID
else
  install -d -o root -g root -m 0700 "$profile_dir"
fi
[[ ! -L "$profile_path" ]] || fail PROFILE_PATH_SYMLINK
[[ ! -L "$unit_path" ]] || fail UNIT_PATH_SYMLINK
profile_tmp="$profile_dir/.profile.json.$$"
install -o root -g root -m 0600 "$profile_source" "$profile_tmp"
mv -f -- "$profile_tmp" "$profile_path"

unit_tmp="$profile_dir/.${unit_name}.$$"
/usr/bin/python3 -I -B - "$script_dir/../systemd/$unit_name" "$unit_tmp" "$runtime_root" "$profile_path" "$source_commit" "$job_root" "$socket_parent" "$profile_dir" "$registry_root" <<'PY'
from pathlib import Path
import sys
source=Path(sys.argv[1]); target=Path(sys.argv[2]); runtime=Path(sys.argv[3]); profile=Path(sys.argv[4]); commit=sys.argv[5]; jobs=Path(sys.argv[6]); socket_parent=Path(sys.argv[7]); profile_dir=Path(sys.argv[8]); registry=Path(sys.argv[9])
text=source.read_text(encoding="utf-8")
import json,re
project=json.loads(profile.read_bytes())["api_project"]
if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}",project): raise SystemExit(1)
text=text.replace("@ASSET_PROJECT@",project)
for old,new in {"@RUNTIME_ROOT@":str(runtime),"@PROFILE_PATH@":str(profile),"@SOURCE_COMMIT@":commit,"@JOB_ROOT@":str(jobs),"@SOCKET_PARENT@":str(socket_parent),"@PROFILE_DIR@":str(profile_dir),"@REGISTRY_ROOT@":str(registry)}.items(): text=text.replace(old,new)
if "@" in text: raise SystemExit(1)
with target.open("w",encoding="utf-8",newline="\n") as stream:
    stream.write(text)
PY
install -o root -g root -m 0644 "$unit_tmp" "$unit_path"
rm -f -- "$unit_tmp"
systemctl daemon-reload
systemctl enable --now "$unit_name"
