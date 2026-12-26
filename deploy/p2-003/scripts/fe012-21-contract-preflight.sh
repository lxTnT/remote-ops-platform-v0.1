#!/usr/bin/env bash
set -euo pipefail

# FE-012-21 is a forward-only schema contract. SERVICE and
# FORWARD_MIGRATION run in the image; --host-preflight is an independent,
# read-only validator and must prove the primary schema before Compose acts.
mode="${1:-SERVICE}"
# The native receipt must report the mode actually executed by this entrypoint.
export FE012_21_PREFLIGHT_MODE="$mode"
host_only=0
case "$mode" in
  FORWARD_MIGRATION|SERVICE) ;;
  *) echo "FE012_21_PREFLIGHT=FAIL REASON=INVALID_MODE" >&2; exit 64 ;;
esac
if (( $# > 2 )) || { (( $# == 2 )) && [[ "$2" != "--host-preflight" ]]; }; then
  echo "FE012_21_PREFLIGHT=FAIL REASON=INVALID_ARGUMENTS" >&2
  exit 64
fi
[[ "${2:-}" == "--host-preflight" ]] && host_only=1

# Only the host validator consumes a frozen package/layout. The image installs
# this same schema contract in /usr/local/bin without a host version directory.
if (( host_only )); then
layout_bootstrap_script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
layout_bootstrap_python=/usr/bin/python3
if [[ ! -x "$layout_bootstrap_python" ]]; then layout_bootstrap_python=/usr/local/bin/python3; fi
if [[ ! -x "$layout_bootstrap_python" ]]; then echo 'RUNTIME_LAYOUT_ERROR=BOOTSTRAP_UNAVAILABLE' >&2; exit 1; fi
"$layout_bootstrap_python" -I -B - "$layout_bootstrap_script_dir" <<'PY'
import hashlib, os, re, stat, sys
from pathlib import Path
def fail(code): print(f"RUNTIME_LAYOUT_ERROR={code}", file=sys.stderr); raise SystemExit(1)
scripts = Path(sys.argv[1]); runtime = scripts.parent
legacy = runtime.name == "p2-003" and runtime.parent.name == "deploy"
package = runtime.parent.parent if legacy else runtime
common_rel = "deploy/p2-003/scripts/layout_common.sh" if legacy else "scripts/layout_common.sh"
helper_rel = "deploy/p2-003/scripts/runtime-layout.py" if legacy else "scripts/runtime-layout.py"
if scripts != (package / "deploy/p2-003/scripts" if legacy else package / "scripts"): fail("LAYOUT_PARENT_INVALID")
def directory(path):
    try: info = path.lstat()
    except OSError: fail("HELPER_TRUST_INVALID")
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode): fail("HELPER_TRUST_INVALID")
    if os.name == "posix" and info.st_uid != 0: fail("HELPER_OWNER_INVALID")
    if stat.S_IMODE(info.st_mode) & 0o022: fail("HELPER_PERMISSIONS_INVALID")
def regular(path, executable=False):
    try: info = path.lstat()
    except OSError: fail("HELPER_TRUST_INVALID")
    if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_nlink != 1: fail("HELPER_TRUST_INVALID")
    if os.name == "posix" and info.st_uid != 0: fail("HELPER_OWNER_INVALID")
    mode = stat.S_IMODE(info.st_mode)
    if executable and mode != 0o755 or not executable and mode & 0o022: fail("HELPER_PERMISSIONS_INVALID")
directory(package)
if legacy: directory(package / "deploy"); directory(runtime)
directory(scripts)
manifest = package / "MANIFEST-SHA256.txt"; common = package / common_rel; helper = package / helper_rel
regular(manifest); regular(common, executable=True); regular(helper, executable=True)
try: text = manifest.read_bytes().decode("ascii")
except (OSError, UnicodeDecodeError): fail("MANIFEST_INVALID")
if "\r" in text: fail("MANIFEST_INVALID")
entries = {}
for line in text.splitlines():
    if not line: continue
    match = re.fullmatch(r"([0-9a-f]{64})  ([^/].*)", line)
    if match is None: fail("MANIFEST_INVALID")
    digest, relative = match.groups(); parts = relative.split("/")
    if relative in entries or relative == "MANIFEST-SHA256.txt" or any(part in {"", ".", ".."} for part in parts): fail("MANIFEST_INVALID")
    entries[relative] = digest
for relative, path in ((common_rel, common), (helper_rel, helper)):
    expected = entries.get(relative)
    if expected is None: fail("MANIFEST_HASH_MISMATCH")
    try: actual = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError: fail("HELPER_TRUST_INVALID")
    if actual != expected: fail("MANIFEST_HASH_MISMATCH")
PY
script_dir="$layout_bootstrap_script_dir"
source "$script_dir/layout_common.sh"
script_dir="$LAYOUT_SCRIPT_ROOT"
package_root="$LAYOUT_RUNTIME_ROOT"
fi

contract_version="${EVENT_CONTRACT_VERSION:-${FE012_21_EVENT_CONTRACT_VERSION:-}}"
[[ "$contract_version" == "v1" ]] \
  || { echo "FE012_21_PREFLIGHT=FAIL REASON=CAPABILITY_VERSION" >&2; exit 1; }

if (( host_only )); then
  [[ -r "$script_dir/fe012-21-contract-preflight.sh" ]] \
    || { echo "FE012_21_PREFLIGHT=FAIL REASON=SCRIPT_UNREADABLE" >&2; exit 1; }
  role="${FE012_21_HOST_ROLE:-}"
  [[ "$role" == "backend" || "$role" == "gateway" ]] \
    || { echo "FE012_21_PREFLIGHT=FAIL REASON=HOST_ROLE_REQUIRED" >&2; exit 1; }
  compose_file="$package_root/docker-compose.yml"
  compose_env="$package_root/.env"
  [[ -r "$compose_file" && -r "$compose_env" ]] \
    || { echo "FE012_21_PREFLIGHT=FAIL REASON=COMPOSE_PACKAGE_INPUT_MISSING" >&2; exit 1; }
  env_value() {
    layout_env_value_file "$compose_env" "$1"
  }
  collaboration_enabled="$(env_value REMOTE_OPS_COLLABORATION_ENABLED)"
  collaboration_enabled="${collaboration_enabled:-false}"
  [[ "$collaboration_enabled" == "false" || "$collaboration_enabled" == "true" ]] \
    || { echo "FE012_21_PREFLIGHT=FAIL REASON=COLLABORATION_SCHEMA_INVALID" >&2; exit 1; }
  if [[ "$collaboration_enabled" == "true" && "$(env_value BROWSER_TRANSPORT_MODE)" != "https" ]]; then
    echo "FE012_21_PREFLIGHT=FAIL REASON=COLLABORATION_SCHEMA_INVALID" >&2
    exit 1
  fi
  collaboration_files_enabled="$(env_value REMOTE_OPS_COLLABORATION_FILE_TRANSFER_ENABLED)"
  collaboration_files_enabled="${collaboration_files_enabled:-false}"
  guacd_image="$(env_value REMOTE_OPS_GUACD_IMAGE)"
  guacd_image="${guacd_image:-guacamole/guacd:1.6.0}"
  package_capabilities="$(env_value FE012_21_EVENT_CAPABILITIES)"
  package_capabilities="${package_capabilities:-v1,receipt,manual_hold}"
  [[ "$package_capabilities" == "v1,receipt,manual_hold" ]] \
    || { echo "FE012_21_PREFLIGHT=FAIL REASON=CONTRACT_CAPABILITY_MISMATCH" >&2; exit 1; }
  [[ -z "${FE012_21_EVENT_CAPABILITIES:-}" || "${FE012_21_EVENT_CAPABILITIES}" == "$package_capabilities" ]] \
    || { echo "FE012_21_PREFLIGHT=FAIL REASON=CALLER_CAPABILITY_OVERRIDE" >&2; exit 1; }
  revision="$(env_value FE012_21_IMAGE_REVISION)"
  [[ "$revision" =~ ^[0-9a-fA-F]{40}$ ]] \
    || { echo "FE012_21_PREFLIGHT=FAIL REASON=IMAGE_REVISION_MISSING" >&2; exit 1; }
  [[ -z "${FE012_21_IMAGE_REVISION:-}" || "${FE012_21_IMAGE_REVISION}" == "$revision" ]] \
    || { echo "FE012_21_PREFLIGHT=FAIL REASON=CALLER_IMAGE_REVISION_OVERRIDE" >&2; exit 1; }
  provenance="$(env_value FE012_21_PACKAGE_PROVENANCE_FILE)"
  if [[ "$provenance" != /* ]]; then
    provenance="$package_root/$provenance"
  fi
  [[ -r "$provenance" ]] \
    || { echo "FE012_21_PREFLIGHT=FAIL REASON=PACKAGE_PROVENANCE_MISSING" >&2; exit 1; }
  grep -q "^source_commit=$revision$" "$provenance" \
    || { echo "FE012_21_PREFLIGHT=FAIL REASON=PACKAGE_PROVENANCE_MISMATCH" >&2; exit 1; }
  for required_file in \
    "$package_root/Dockerfile.app" "$package_root/Dockerfile.gateway" \
    "$script_dir/app-entrypoint.sh" "$script_dir/gateway-entrypoint.sh"; do
    [[ -r "$required_file" ]] \
      || { echo "FE012_21_PREFLIGHT=FAIL REASON=ENTRYPOINT_CONTRACT_MISSING" >&2; exit 1; }
  done
  grep -q 'ENTRYPOINT \["/usr/local/bin/remote-ops-app-entrypoint"\]' "$package_root/Dockerfile.app" \
    || { echo "FE012_21_PREFLIGHT=FAIL REASON=APP_ENTRYPOINT_MISMATCH" >&2; exit 1; }
  grep -q 'ENTRYPOINT \["/usr/local/bin/remote-ops-gateway-entrypoint"\]' "$package_root/Dockerfile.gateway" \
    || { echo "FE012_21_PREFLIGHT=FAIL REASON=GATEWAY_ENTRYPOINT_MISMATCH" >&2; exit 1; }
  grep -q 'fe012-21-contract-preflight' "$script_dir/app-entrypoint.sh" \
    || { echo "FE012_21_PREFLIGHT=FAIL REASON=APP_PREFLIGHT_NOT_WIRED" >&2; exit 1; }
  grep -q 'fe012-21-contract-preflight' "$script_dir/gateway-entrypoint.sh" \
    || { echo "FE012_21_PREFLIGHT=FAIL REASON=GATEWAY_PREFLIGHT_NOT_WIRED" >&2; exit 1; }

  command -v docker >/dev/null 2>&1 \
    || { echo "FE012_21_PREFLIGHT=FAIL REASON=COMPOSE_RENDER_UNAVAILABLE" >&2; exit 1; }
  command -v python3 >/dev/null 2>&1 \
    || { echo "FE012_21_PREFLIGHT=FAIL REASON=SCHEMA_VALIDATOR_UNAVAILABLE" >&2; exit 1; }
  docker compose version >/dev/null 2>&1 \
    || { echo "FE012_21_PREFLIGHT=FAIL REASON=COMPOSE_RENDER_UNAVAILABLE" >&2; exit 1; }

  image_dir="$(env_value OFFLINE_IMAGE_DIR)"
  if [[ -z "$image_dir" ]]; then
    image_dir="$LAYOUT_IMAGE_DIR"
  elif [[ "$image_dir" != /* ]]; then
    image_dir="$package_root/$image_dir"
  fi
  manifest="$image_dir/MANIFEST.json"
  source_commit_file="$image_dir/SOURCE-COMMIT.txt"
  [[ -r "$manifest" && -r "$source_commit_file" ]] \
    || { echo "FE012_21_PREFLIGHT=FAIL REASON=IMAGE_MANIFEST_MISSING" >&2; exit 1; }
  [[ "$(tr -d '[:space:]' < "$source_commit_file")" == "$revision" ]] \
    || { echo "FE012_21_PREFLIGHT=FAIL REASON=IMAGE_SOURCE_COMMIT_MISMATCH" >&2; exit 1; }
  bash "$script_dir/validate-image-provenance.sh" manifest "$manifest" "$revision" >/dev/null \
    || { echo "FE012_21_PREFLIGHT=FAIL REASON=IMAGE_MANIFEST_INVALID" >&2; exit 1; }

  rendered_config="$(mktemp)"
  trap 'rm -f "$rendered_config"' EXIT
  docker compose \
    --project-directory "$package_root" \
    --env-file "$compose_env" \
    --file "$compose_file" \
    config --format json >"$rendered_config" \
    || { echo "FE012_21_PREFLIGHT=FAIL REASON=COMPOSE_RENDER_UNAVAILABLE" >&2; exit 1; }
  FE012_21_RENDERED_COMPOSE_CONFIG="$rendered_config" \
    FE010_PACKAGE_ENABLED="$collaboration_enabled" \
    FE010_PACKAGE_FILES_ENABLED="$collaboration_files_enabled" \
    FE010_PACKAGE_GUACD_IMAGE="$guacd_image" \
    FE012_21_MANIFEST_FILE="$manifest" \
    FE012_21_IMAGE_REVISION="$revision" \
    python3 - <<'PY'
import json
import os
import re
import sys


def reject(reason: str) -> None:
    print(f"FE012_21_PREFLIGHT=FAIL REASON={reason}", file=sys.stderr)
    raise SystemExit(1)


try:
    with open(os.environ["FE012_21_RENDERED_COMPOSE_CONFIG"], encoding="utf-8") as stream:
        compose = json.load(stream)
    with open(os.environ["FE012_21_MANIFEST_FILE"], encoding="utf-8") as stream:
        manifest = json.load(stream)
except (OSError, UnicodeDecodeError, json.JSONDecodeError):
    reject("COMPOSE_CONTRACT_INVALID")

services = compose.get("services")
if not isinstance(services, dict):
    reject("COMPOSE_CONTRACT_INVALID")

collaboration_enabled = os.environ.get("FE010_PACKAGE_ENABLED", "false")
collaboration_roles = {
    "api": "APP_COLLABORATION_ENABLED",
    "revoke-worker": "APP_COLLABORATION_ENABLED",
    "gateway": "GATEWAY_COLLABORATION_ENABLED",
    "guacamole": "REMOTE_OPS_COLLABORATION_ENABLED",
}
for role, key in collaboration_roles.items():
    configured = (services.get(role, {}).get("environment") or {}).get(key)
    if configured is None and collaboration_enabled == "false":
        continue  # Historical bundles had no collaboration role settings.
    if configured != collaboration_enabled:
        reject("COLLABORATION_SCHEMA_INVALID")

collaboration_files = os.environ["FE010_PACKAGE_FILES_ENABLED"]
guacd_image = os.environ["FE010_PACKAGE_GUACD_IMAGE"]
if collaboration_files not in {"true", "false"}:
    reject("COLLABORATION_FILES_INVALID")
if collaboration_files == "true":
    api_image = services.get("api", {}).get("image", "")
    if not api_image.startswith("remote-ops/api:") or guacd_image != (
        "remote-ops/guacd:" + api_image.removeprefix("remote-ops/api:")
    ):
        reject("COLLABORATION_FILES_INVALID")
    if not isinstance(manifest, list) or sum(
        isinstance(row, dict) and row.get("image") == guacd_image
        and row.get("build_mode") == "guacd-patched" for row in manifest
    ) != 1:
        reject("COLLABORATION_FILES_INVALID")
elif guacd_image != "guacamole/guacd:1.6.0":
    reject("COLLABORATION_FILES_INVALID")
if collaboration_files == "true" and services.get("guacd", {}).get("image") != guacd_image:
    reject("COLLABORATION_FILES_INVALID")
for role, service in services.items():
    configured = (service.get("environment") or {}).get("APP_COLLABORATION_FILE_TRANSFER_ENABLED")
    if role in {"api", "revoke-worker"}:
        if configured != collaboration_files and not (configured is None and collaboration_files == "false"):
            reject("COLLABORATION_FILES_INVALID")
    elif configured is not None:
        reject("COLLABORATION_FILES_INVALID")

contracts = {
    "app-migrate": ("api", ["alembic", "upgrade", "head"]),
    "api": ("api", ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8443"]),
    "revoke-worker": ("api", ["remote-ops-guacamole-revoke-worker"]),
    "sync-worker": ("api", ["python", "-m", "app.tasks.feishu_sync_scheduler"]),
    "proxmox-refresh-worker": (
        "api",
        ["python", "-m", "app.tasks.proxmox_refresh_scheduler"],
    ),
    "gateway-migrate": ("gateway", ["alembic", "upgrade", "head"]),
    "gateway": ("gateway", ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8443"]),
    "gateway-worker": ("gateway", ["python", "-m", "app.worker"]),
}

for name, (family, command) in contracts.items():
    service = services.get(name)
    if not isinstance(service, dict):
        reject("COMPOSE_SERVICE_MISSING")
    # Compose 2.40.3 renders an omitted entrypoint as the explicit JSON
    # member null.  That means "no override"; any non-null value, including
    # an empty string/list that clears the image entrypoint, remains forbidden.
    if service.get("entrypoint") is not None:
        reject("COMPOSE_ENTRYPOINT_OVERRIDE")
    if service.get("command") != command:
        reject("COMPOSE_COMMAND_OVERRIDE")
    environment = service.get("environment")
    if not isinstance(environment, dict):
        reject("COMPOSE_CAPABILITY_MISSING")
    if environment.get("EVENT_CONTRACT_VERSION") != "v1":
        reject("COMPOSE_CAPABILITY_MISSING")
    if environment.get("FE012_21_EVENT_CONTRACT_VERSION") != "v1":
        reject("COMPOSE_CAPABILITY_MISSING")
    if environment.get("FE012_21_EVENT_CAPABILITIES") != "v1,receipt,manual_hold":
        reject("COMPOSE_CAPABILITIES_MISSING")

api_image = services["api"].get("image")
gateway_image = services["gateway"].get("image")
if not isinstance(api_image, str) or not isinstance(gateway_image, str):
    reject("COMPOSE_IMAGE_REFERENCE_MISSING")
for name, (family, _command) in contracts.items():
    expected_image = api_image if family == "api" else gateway_image
    if services[name].get("image") != expected_image:
        reject("COMPOSE_IMAGE_REFERENCE_MISMATCH")

if not isinstance(manifest, list):
    reject("IMAGE_MANIFEST_BINDING_INVALID")
manifest_by_image = {
    item.get("image"): item for item in manifest if isinstance(item, dict) and isinstance(item.get("image"), str)
}
for image in (api_image, gateway_image):
    entry = manifest_by_image.get(image)
    if not isinstance(entry, dict):
        reject("IMAGE_MANIFEST_BINDING_INVALID")
    if entry.get("source_commit") != os.environ["FE012_21_IMAGE_REVISION"]:
        reject("IMAGE_MANIFEST_BINDING_INVALID")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", str(entry.get("image_id", ""))):
        reject("IMAGE_MANIFEST_BINDING_INVALID")
PY

  host_url="$(env_value "FE012_21_HOST_${role^^}_DATABASE_URL")"
  [[ -n "$host_url" ]] \
    || { echo "FE012_21_PREFLIGHT=FAIL REASON=SCHEMA_PREFLIGHT_UNAVAILABLE" >&2; exit 1; }
  [[ -z "${FE012_21_HOST_DATABASE_URL:-}" || "${FE012_21_HOST_DATABASE_URL}" == "$host_url" ]] \
    || { echo "FE012_21_PREFLIGHT=FAIL REASON=CALLER_DATABASE_OVERRIDE" >&2; exit 1; }

FE010_PACKAGE_ENABLED="$collaboration_enabled" \
FE012_21_HOST_ROLE="$role" FE012_21_HOST_DATABASE_URL="$host_url" python3 - <<'PY'
import os
import sys

try:
    from sqlalchemy import create_engine, inspect, text, types
    from sqlalchemy.dialects import mysql
    from sqlalchemy.engine import Connection
    from sqlalchemy.engine.reflection import Inspector
    from sqlalchemy.orm import Session
except Exception:
    print("FE012_21_PREFLIGHT=FAIL REASON=SCHEMA_VALIDATOR_UNAVAILABLE", file=sys.stderr)
    raise SystemExit(1)

role = os.environ["FE012_21_HOST_ROLE"]
if role not in {"backend", "gateway"}:
    print("FE012_21_PREFLIGHT=FAIL REASON=HOST_ROLE_REQUIRED", file=sys.stderr)
    raise SystemExit(1)
expected_revisions = ({"20261029_0027", "20261121_0028", "20261124_0029", "20261125_0030", "20261126_0031", "20261126_0032", "20261127_0033", "20261127_0034", "20261127_0035", "20261127_0036", "20261204_0037", "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"} if role == "backend"
                      else {"0003_fe01221_event_contract", "0004_fe010_collaboration"})
known_reasons = {
    "TABLE_MISSING",
    "SCHEMA_COLUMNS_MISSING",
    "SCHEMA_INDEX_INVALID",
    "SCHEMA_COLUMN_WIDTH_INVALID",
    "ALEMBIC_HEAD_MISMATCH",
    "REVOKE_STATE_UNKNOWN",
    "LEGACY_IDENTITY_BLOCKER",
    "LEGACY_RELEASING_FENCE_BLOCKER",
    "LEGACY_EVENT_IDENTITY_BLOCKER",
    "CONTROL_SCHEMA_UNAVAILABLE",
    "COLLABORATION_SCHEMA_INVALID",
    "ASSET_LIST_SCHEMA_INVALID",
    "SETTINGS_SCHEMA_INVALID",
    "VM_POWER_SCHEMA_INVALID",
    "VM_SNAPSHOT_SCHEMA_INVALID",
    "VM_SNAPSHOT_SCOPE_SCHEMA_INVALID",
    "HOSPITAL_GRANT_RULE_SCHEMA_INVALID",
    "LEASE_ALLOCATION_SCHEMA_INVALID",
    "ACCESS_INFO_SCHEMA_INVALID",
    "VM_CAPACITY_SCHEMA_INVALID",
}


BACKEND_SCHEMA_REVISIONS = frozenset({"20261029_0027", "20261121_0028", "20261124_0029", "20261125_0030", "20261126_0031", "20261126_0032", "20261127_0033", "20261127_0034", "20261127_0035", "20261127_0036", "20261204_0037", "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"})
_ONBOARDING_COLUMNS = {
    "resource_onboarding_operations": {
        "id",
        "actor_user_id",
        "operation_key",
        "mode",
        "proxmox_node",
        "proxmox_vm_id",
        "pve_selection_marker",
        "source_version_marker",
        "pool_id",
        "dedicated_environment_id",
        "compatibility_key",
        "instance_id",
        "active_reservation",
        "connection_id",
        "result_instance_id",
        "metadata_fingerprint",
        "retry_of",
        "status",
        "stage",
        "reason_code",
        "last_host_sequence",
        "credentials_received",
        "created_at",
        "updated_at",
    },
    "guacamole_maintenance_fence": {
        "scope",
        "holder_operation_id",
        "generation",
        "phase",
        "acquired_at",
        "released_at",
    },
}
_ONBOARDING_UNIQUES = {
    "resource_onboarding_operations": (
        ("id",),
        ("actor_user_id", "operation_key"),
        ("proxmox_node", "proxmox_vm_id", "active_reservation"),
        ("instance_id", "active_reservation"),
    ),
    "guacamole_maintenance_fence": (("scope",),),
}


def snapshot_schema_definition() -> tuple[
    dict[str, dict[str, str]],
    dict[str, dict[str, tuple[str, ...]]],
    dict[str, dict[str, str]],
    dict[str, dict[str, tuple[str, ...]]],
]:
    columns = {
        "vm_snapshot_capabilities": {
            "instance_id": "binary(16)",
            "target_digest": "varchar(64)",
            "observed_at": "datetime(6)",
            "error_code": "varchar(64)?",
        },
        "vm_snapshot_operations": {
            "id": "binary(16)",
            "snapshot_id": "binary(16)",
            "instance_id": "binary(16)",
            "active_instance_id": "binary(16)?",
            "environment_id": "binary(16)",
            "actor_id": "binary(16)",
            "target_digest": "varchar(64)",
            "action": "varchar(8)",
            "state": "varchar(16)",
            "purpose": "varchar(200)",
            "task_upid": "varchar(255)?",
            "original_running": "tinyint(1)?",
            "pve_snapshot_time": "bigint?",
            "error_code": "varchar(64)?",
            "created_at": "datetime(6)",
            "updated_at": "datetime(6)",
            "finished_at": "datetime(6)?",
        },
    }
    indexes: dict[str, dict[str, tuple[str, ...]]] = {
        "vm_snapshot_operations": {"ix_vm_snapshot_asset_time": ("instance_id", "created_at")}
    }
    parents = {
        "vm_snapshot_capabilities": {"instance_id": "workspace_instances"},
        "vm_snapshot_operations": {"instance_id": "workspace_instances", "actor_id": "users"},
    }
    uniques: dict[str, dict[str, tuple[str, ...]]] = {
        "vm_snapshot_operations": {"uq_vm_snapshot_active_asset": ("active_instance_id",)}
    }
    return columns, indexes, parents, uniques


def require_vm_snapshot_schema(inspector, revision: str) -> None:
    if revision not in {"20261127_0035", "20261127_0036", "20261204_0037", "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"}:
        return
    from sqlalchemy.dialects import mysql, sqlite

    columns, indexes, parents, uniques = snapshot_schema_definition()
    is_mysql = inspector.bind.dialect.name == "mysql"
    dialect = mysql.dialect() if is_mysql else sqlite.dialect()
    aliases = (
        {}
        if is_mysql
        else {"blob": "binary(16)", "datetime": "datetime(6)", "boolean": "tinyint(1)"}
    )
    for table, expected in columns.items():
        if not inspector.has_table(table):
            raise RuntimeError("VM_SNAPSHOT_SCHEMA_INVALID")
        if is_mysql:
            options = inspector.get_table_options(table)
            if str(options.get("mysql_engine")).lower() != "innodb" or not str(
                options.get("mysql_collate", options.get("mysql_charset", ""))
            ).startswith("utf8mb4"):
                raise RuntimeError("VM_SNAPSHOT_SCHEMA_INVALID")
        shape = {}
        for col in inspector.get_columns(table):
            typ = col["type"].compile(dialect=dialect).lower()
            shape[col["name"]] = aliases.get(typ, typ) + ("?" if col["nullable"] else "")
            if col.get("default") is not None:
                raise RuntimeError("VM_SNAPSHOT_SCHEMA_INVALID")
        if shape != expected or inspector.get_pk_constraint(table)["constrained_columns"] != [
            next(iter(expected))
        ]:
            raise RuntimeError("VM_SNAPSHOT_SCHEMA_INVALID")
        unique = {
            i["name"]: tuple(i["column_names"]) for i in inspector.get_unique_constraints(table)
        }
        present: dict[str, tuple[str, ...]] = {}
        for idx in inspector.get_indexes(table):
            if not isinstance(idx.get("name"), str) or idx.get("dialect_options", {}).get(
                "mysql_length"
            ):
                raise RuntimeError("VM_SNAPSHOT_SCHEMA_INVALID")
            names = tuple(c for c in idx["column_names"] if isinstance(c, str))
            if len(names) != len(idx["column_names"]):
                raise RuntimeError("VM_SNAPSHOT_SCHEMA_INVALID")
            (unique if idx.get("unique") else present)[str(idx["name"])] = names
        if (
            unique != uniques.get(table, {})
            or not indexes.get(table, {}).items() <= present.items()
        ):
            raise RuntimeError("VM_SNAPSHOT_SCHEMA_INVALID")
        refs = {}
        for fk in inspector.get_foreign_keys(table):
            options = fk.get("options", {})
            if (
                len(fk["constrained_columns"]) != 1
                or fk["referred_columns"] != ["id"]
                or fk.get("referred_schema")
                not in (None, getattr(inspector, "default_schema_name", None))
                or any(
                    options.get(key) not in (None, "NO ACTION", "RESTRICT")
                    for key in ("ondelete", "onupdate")
                )
            ):
                raise RuntimeError("VM_SNAPSHOT_SCHEMA_INVALID")
            refs[fk["constrained_columns"][0]] = fk["referred_table"]
        if refs != parents[table]:
            raise RuntimeError("VM_SNAPSHOT_SCHEMA_INVALID")


def require_access_info_schema(inspector, revision):
    if revision not in {"20261222_0039", "20261224_0040", "20261226_0041"}:
        return
    columns = {c["name"]: c for c in inspector.get_columns("remote_environments")}
    for name, length in (("access_vpn_entry", 512), ("bastion_name", 128), ("access_bastion_url", 2048)):
        c = columns.get(name)
        if (c is None or c["nullable"] is not True or not _null_default(c["default"])
                or c.get("computed") is not None or c.get("autoincrement") is True
                or c["type"].compile(dialect=inspector.bind.dialect).lower() != f"varchar({length})"):
            raise RuntimeError("ACCESS_INFO_SCHEMA_INVALID")


CAPACITY_REVISION = "20261224_0040"
NETWORK_REVISION = "20261226_0041"


def network_tables() -> dict[str, dict[str, str]]:
    return {
        "vm_asset_networks": {
            "instance_id": "binary(16)", "mode": "varchar(8)", "revision": "int",
            "node": "varchar(128)", "vm_id": "int", "connection_id": "varchar(255)",
            "vm_uuid": "binary(16)?", "mac": "varchar(17)?", "subnet": "varchar(18)?",
            "ipv4": "varchar(15)?", "observed_at": "datetime(6)?", "agent_enabled": "tinyint(1)?",
            "reason": "varchar(40)?", "failures": "int", "retry_at": "datetime(6)?",
            "cooldown_until": "datetime(6)?", "reservation": "binary(16)?",
            "recovery_start": "binary(16)?",
        },
        "vm_network_waits": {
            "request_id": "binary(16)", "instance_id": "binary(16)", "first_instance_id": "binary(16)",
            "started_at": "datetime(6)?", "due_at": "datetime(6)", "reason": "varchar(40)?",
            "address_seen": "tinyint(1)", "budget_seconds": "int",
            "cold": "tinyint(1)", "finished": "tinyint(1)",
        },
    }


def capacity_tables() -> dict[str, dict[str, str]]:
    return {
        "vm_capacity_nodes": {
            "node": "varchar(128)",
            "revision": "int",
            "policy": "json",
            "observation": "json",
            "sampled_at": "datetime(6)?",
            "dispatch": "json",
        },
        "vm_capacity_samples": {
            "node": "varchar(128)",
            "bucket_at": "datetime(6)",
            "metrics": "json",
        },
        "vm_power_enrollments": {
            "instance_id": "binary(16)",
            "mode": "varchar(16)",
            "target_digest": "varchar(64)",
            "environment_id": "binary(16)",
            "confirmed_at": "datetime(6)",
            "exclusive": "tinyint(1)",
        },
    }


def require_vm_capacity_schema(inspector, revision: str) -> None:
    if revision not in (CAPACITY_REVISION, NETWORK_REVISION):
        return
    dialect = inspector.bind.dialect
    aliases = {"integer": "int"}
    if dialect.name == "sqlite":
        aliases.update({"blob": "binary(16)", "datetime": "datetime(6)", "boolean": "tinyint(1)"})
    tables = capacity_tables()
    if revision == NETWORK_REVISION:
        tables.update(network_tables())
    for table, expected in tables.items():
        if not inspector.has_table(table):
            raise RuntimeError("VM_CAPACITY_SCHEMA_INVALID")
        if dialect.name == "mysql":
            options = inspector.get_table_options(table)
            if str(options.get("mysql_engine")).lower() != "innodb" or not str(
                options.get("mysql_collate", options.get("mysql_charset", ""))
            ).startswith("utf8mb4"):
                raise RuntimeError("VM_CAPACITY_SCHEMA_INVALID")
        observed = {}
        for column in inspector.get_columns(table):
            kind = column["type"].compile(dialect=dialect).lower()
            observed[column["name"]] = aliases.get(kind, kind) + ("?" if column["nullable"] else "")
            if (
                column["default"] is not None
                or column.get("computed") is not None
                or column.get("autoincrement") is True
            ):
                raise RuntimeError("VM_CAPACITY_SCHEMA_INVALID")
        primary = ["node", "bucket_at"] if table == "vm_capacity_samples" else [next(iter(expected))]
        if (
            observed != expected
            or inspector.get_pk_constraint(table)["constrained_columns"] != primary
            or inspector.get_unique_constraints(table)
            or inspector.get_indexes(table)
            or inspector.get_foreign_keys(table)
        ):
            raise RuntimeError("VM_CAPACITY_SCHEMA_INVALID")


def require_lease_allocation_schema(inspector, revision):
    if revision not in {"20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"}:
        return
    columns = {column["name"]: column for column in inspector.get_columns("workspace_leases")}
    for name, kinds in (
        ("allocated_proxmox_vm_id", {"integer", "int"}),
        ("allocated_vm_name", {"varchar(255)"}),
    ):
        column = columns.get(name)
        if (
            column is None
            or column["nullable"] is not True
            or not _null_default(column["default"])
            or column.get("computed") is not None
            or column.get("autoincrement") is True
            or column["type"].compile(dialect=inspector.bind.dialect).lower() not in kinds
        ):
            raise RuntimeError("LEASE_ALLOCATION_SCHEMA_INVALID")


def require_hospital_grant_rule_schema(inspector, revision):
    import re
    RULES = 'hospital_grant_rules'
    GRANTS = 'hospital_access_grants'
    ERROR = 'HOSPITAL_GRANT_RULE_SCHEMA_INVALID'
    if revision not in {"20261204_0037", "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"}:
        return
    mysql = inspector.bind.dialect.name == "mysql"
    if not inspector.has_table(RULES) or not inspector.has_table(GRANTS):
        raise RuntimeError(ERROR)
    id_type = "binary(16)" if mysql else "blob"
    date_type = "datetime(6)" if mysql else "datetime"
    expected = {
        "id": (id_type, False),
        "name": ("varchar(120)", False),
        "user_id": (id_type, True),
        "group_id": (id_type, True),
        "starts_at": (date_type, True),
        "expires_at": (date_type, True),
        "is_default": ("tinyint(1)" if mysql else "boolean", False),
    }
    columns = inspector.get_columns(RULES)
    if {c["name"] for c in columns} != set(expected):
        raise RuntimeError(ERROR)
    for col in columns:
        typ = col["type"].compile(dialect=inspector.bind.dialect).lower()
        if expected[col["name"]] != (typ, col["nullable"]):
            raise RuntimeError(ERROR)
        if col["name"] == "is_default":
            if str(col.get("default")).strip("'") != "0":
                raise RuntimeError(ERROR)
        elif col.get("default") is not None:
            raise RuntimeError(ERROR)
    child = next((c for c in inspector.get_columns(GRANTS) if c["name"] == "rule_id"), None)
    if (
        not child
        or not child["nullable"]
        or child["default"] is not None
        or (child["type"].compile(dialect=inspector.bind.dialect).lower() != id_type)
    ):
        raise RuntimeError(ERROR)
    if inspector.get_pk_constraint(RULES)["constrained_columns"] != ["id"]:
        raise RuntimeError(ERROR)
    for table, name, field in (
        (RULES, "ix_hospital_grant_rules_user", "user_id"),
        (RULES, "ix_hospital_grant_rules_group", "group_id"),
        (GRANTS, "ix_hospital_access_grants_rule", "rule_id"),
    ):
        if not any(
            i["name"] == name
            and not i.get("unique")
            and i["column_names"] == [field]
            and not i.get("dialect_options", {}).get("mysql_length")
            for i in inspector.get_indexes(table)
        ):
            raise RuntimeError(ERROR)
    if mysql:
        options = inspector.get_table_options(RULES)
        if str(options.get("mysql_engine")).lower() != "innodb" or not str(
            options.get("mysql_collate", options.get("mysql_charset", ""))
        ).startswith("utf8mb4"):
            raise RuntimeError(ERROR)
    for table, field, parent in (
        (RULES, "user_id", "users"),
        (RULES, "group_id", "access_groups"),
        (GRANTS, "rule_id", RULES),
    ):
        edges = [
            fk for fk in inspector.get_foreign_keys(table) if field in fk["constrained_columns"]
        ]
        if len(edges) != 1:
            raise RuntimeError(ERROR)
        fk = edges[0]
        if (
            fk["constrained_columns"] != [field]
            or fk["referred_table"] != parent
            or fk["referred_columns"] != ["id"]
            or fk.get("referred_schema") not in {None, inspector.default_schema_name}
            or any(
                fk.get("options", {}).get(key) not in {None, "RESTRICT", "NO ACTION"}
                for key in ("onupdate", "ondelete")
            )
        ):
            raise RuntimeError(ERROR)
    checks = {
        entry["name"]: re.sub(r"[\s`\(\)]+", "", entry["sqltext"]).lower()
        for entry in inspector.get_check_constraints(RULES)
    }
    if checks != {
        "ck_hospital_grant_rules_principal": (
            "user_idisnotnullandgroup_idisnulloruser_idisnullandgroup_idisnotnull"
        ),
        "ck_hospital_grant_rules_window": "starts_atisnullorexpires_atisnullorstarts_at<expires_at",
    }:
        raise RuntimeError(ERROR)

def require_snapshot_scope_schema(inspector, revision: str) -> None:
    if revision not in {"20261127_0036", "20261204_0037", "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"}:
        return
    from sqlalchemy.dialects import mysql, sqlite

    table = "vm_snapshot_scope_bindings"
    if not inspector.has_table(table):
        raise RuntimeError("VM_SNAPSHOT_SCOPE_SCHEMA_INVALID")
    is_mysql = inspector.bind.dialect.name == "mysql"
    dialect = mysql.dialect() if is_mysql else sqlite.dialect()
    if is_mysql:
        options = inspector.get_table_options(table)
        if str(options.get("mysql_engine")).lower() != "innodb" or not str(
            options.get("mysql_collate", options.get("mysql_charset", ""))
        ).startswith("utf8mb4"):
            raise RuntimeError("VM_SNAPSHOT_SCOPE_SCHEMA_INVALID")
    columns = {}
    for item in inspector.get_columns(table):
        if item["nullable"] or item.get("default") is not None:
            raise RuntimeError("VM_SNAPSHOT_SCOPE_SCHEMA_INVALID")
        columns[item["name"]] = item["type"].compile(dialect=dialect).lower()
    if columns != {
        "operation_id": "binary(16)" if is_mysql else "blob",
        "scope_fingerprint": "varchar(64)",
    }:
        raise RuntimeError("VM_SNAPSHOT_SCOPE_SCHEMA_INVALID")
    if (
        inspector.get_pk_constraint(table)["constrained_columns"] != ["operation_id"]
        or inspector.get_unique_constraints(table)
        or any(i.get("unique") for i in inspector.get_indexes(table))
    ):
        raise RuntimeError("VM_SNAPSHOT_SCOPE_SCHEMA_INVALID")
    edges = inspector.get_foreign_keys(table)
    if len(edges) != 1:
        raise RuntimeError("VM_SNAPSHOT_SCOPE_SCHEMA_INVALID")
    edge = edges[0]
    if (
        edge["constrained_columns"] != ["operation_id"]
        or edge["referred_table"] != "vm_snapshot_operations"
        or edge["referred_columns"] != ["id"]
        or edge.get("referred_schema")
        not in {None, getattr(inspector, "default_schema_name", None)}
        or any(
            edge.get("options", {}).get(key) not in {None, "RESTRICT", "NO ACTION"}
            for key in ("ondelete", "onupdate")
        )
    ):
        raise RuntimeError("VM_SNAPSHOT_SCOPE_SCHEMA_INVALID")


def power_schema_definition() -> tuple[
    dict[str, dict[str, str]], dict[str, dict[str, tuple[str, ...]]], dict[str, dict[str, str]]
]:
    # A trailing '?' denotes a nullable column. All four tables start empty.
    columns = {
        "vm_power_policy": {"id": "int", "revision": "int", "idle_minutes": "int"},
        "vm_power_controls": {
            "instance_id": "binary(16)",
            "enabled": "tinyint(1)",
            "revision": "int",
            "node": "varchar(128)",
            "vm_id": "int",
            "connection_id": "varchar(255)",
            "target_digest": "varchar(64)",
            "scope_environment_id": "binary(16)?",
            "capability_observed_at": "datetime(6)",
            "phase": "varchar(16)",
            "idle_due_at": "datetime(6)?",
            "wake_request_id": "binary(16)?",
            "operation_id": "binary(16)?",
            "last_error": "varchar(64)?",
        },
        "vm_power_operations": {
            "id": "binary(16)",
            "instance_id": "binary(16)",
            "node": "varchar(128)",
            "vm_id": "int",
            "target_digest": "varchar(64)",
            "action": "varchar(8)",
            "state": "varchar(16)",
            "issued_at": "datetime(6)",
            "completed_at": "datetime(6)?",
            "task_upid": "varchar(255)?",
            "error": "varchar(64)?",
        },
        "workspace_wake_requests": {
            "id": "binary(16)",
            "instance_id": "binary(16)",
            "environment_id": "binary(16)",
            "duration_minutes": "int",
            "reason": "varchar(500)",
            "ticket_no": "varchar(128)?",
            "deadline_at": "datetime(6)",
        },
    }
    indexes: dict[str, dict[str, tuple[str, ...]]] = {
        "vm_power_controls": {"ix_vm_power_due": ("phase", "idle_due_at")},
        "vm_power_operations": {"ix_vm_power_node_running": ("node", "action", "state")},
    }
    parents = {
        "vm_power_controls": {"instance_id": "workspace_instances"},
        "vm_power_operations": {"instance_id": "workspace_instances"},
        "workspace_wake_requests": {
            "id": "workspace_lease_acquisitions",
            "instance_id": "workspace_instances",
            "environment_id": "remote_environments",
        },
    }
    return columns, indexes, parents


def require_power_schema(inspector, revision: str) -> None:
    if revision not in {"20261127_0033", "20261127_0034", "20261127_0035", "20261127_0036", "20261204_0037", "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"}:
        return
    from sqlalchemy.dialects import mysql, sqlite

    columns, indexes, parents = power_schema_definition()
    is_mysql = inspector.bind.dialect.name == "mysql"
    dialect = mysql.dialect() if is_mysql else sqlite.dialect()
    aliases = {"integer": "int"}
    if not is_mysql:
        aliases.update({"blob": "binary(16)", "datetime": "datetime(6)", "boolean": "tinyint(1)"})
    if revision in {"20261127_0034", "20261127_0035", "20261127_0036", "20261204_0037", "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"}:
        for name, specs in (
            ("workspace_instances", {"vm_power_enabled": "1", "vm_power_revision": "0"}),
            ("resource_onboarding_operations", {"vm_power_enabled": "1"}),
        ):
            observed_columns = {c["name"]: c for c in inspector.get_columns(name)}
            for column, default in specs.items():
                require_preference_column(observed_columns.get(column), dialect, column, default)
    for table, expected in columns.items():
        if not inspector.has_table(table):
            raise RuntimeError("VM_POWER_SCHEMA_INVALID")
        if is_mysql:
            options = inspector.get_table_options(table)
            if str(options.get("mysql_engine")).lower() != "innodb" or not str(
                options.get("mysql_collate", options.get("mysql_charset", ""))
            ).startswith("utf8mb4"):
                raise RuntimeError("VM_POWER_SCHEMA_INVALID")
        observed = {}
        for col in inspector.get_columns(table):
            kind = col["type"].compile(dialect=dialect).lower()
            observed[col["name"]] = aliases.get(kind, kind) + ("?" if col["nullable"] else "")
            if col.get("default") is not None:
                raise RuntimeError("VM_POWER_SCHEMA_INVALID")
        if observed != expected or inspector.get_pk_constraint(table)["constrained_columns"] != [
            next(iter(expected))
        ]:
            raise RuntimeError("VM_POWER_SCHEMA_INVALID")
        present = {}
        for index in inspector.get_indexes(table):
            if index.get("unique") or index.get("dialect_options", {}).get("mysql_length"):
                raise RuntimeError("VM_POWER_SCHEMA_INVALID")
            present[index["name"]] = tuple(index["column_names"])
        if (
            inspector.get_unique_constraints(table)
            or not indexes.get(table, {}).items() <= present.items()
        ):
            raise RuntimeError("VM_POWER_SCHEMA_INVALID")
        edges = {}
        for fk in inspector.get_foreign_keys(table):
            options = fk.get("options") or {}
            allowed = {None, "RESTRICT", "NO ACTION"}
            if (
                fk["referred_columns"] != ["id"]
                or len(fk["constrained_columns"]) != 1
                or fk.get("referred_schema")
                not in {None, getattr(inspector, "default_schema_name", None)}
                or options.get("ondelete") not in allowed
                or options.get("onupdate") not in allowed
            ):
                raise RuntimeError("VM_POWER_SCHEMA_INVALID")
            edges[fk["constrained_columns"][0]] = fk["referred_table"]
        if edges != parents.get(table, {}):
            raise RuntimeError("VM_POWER_SCHEMA_INVALID")


def require_preference_column(column, dialect, name, default):
    if column is None or column["nullable"] or str(column["default"]).strip("'") != default:
        raise RuntimeError("VM_POWER_SCHEMA_INVALID")
    kind = column["type"].compile(dialect=dialect).lower()
    expected = ("tinyint(1)", "boolean") if name == "vm_power_enabled" else ("integer", "int")
    if kind not in expected:
        raise RuntimeError("VM_POWER_SCHEMA_INVALID")


def require_settings_schema(inspector, revision):
    if revision not in {"20261126_0032", "20261127_0033", "20261127_0034", "20261127_0035", "20261127_0036", "20261204_0037", "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"}:
        return
    from sqlalchemy import types

    shapes = {
        "workspace_duration_policy": {
            "id": "int",
            "revision": "int",
            "options_minutes": "json",
            "default_request_minutes": "int",
            "default_renew_minutes": "int",
            "max_minutes": "int",
        },
        "feishu_sync_schedule": {
            "id": "int",
            "revision": "int",
            "interval_seconds": "?int",
            "worker_default_seconds": "?int",
            "next_run_at": "?datetime",
            "pending_request_id": "?uuid",
            "pending_requested_at": "?datetime",
            "pending_actor_id": "?uuid",
            "last_run_id": "?uuid",
        },
        "browser_certificate_observations": {
            "id": "int",
            "observed_at": "datetime",
            "expires_at": "datetime",
        },
    }
    mysql = inspector.bind.dialect.name == "mysql"
    for name, shape in shapes.items():
        if not inspector.has_table(name) or inspector.get_pk_constraint(name)[
            "constrained_columns"
        ] != ["id"]:
            raise RuntimeError("SETTINGS_SCHEMA_INVALID")
        columns = {column["name"]: column for column in inspector.get_columns(name)}
        if columns.keys() != shape.keys():
            raise RuntimeError("SETTINGS_SCHEMA_INVALID")
        for key, spec in shape.items():
            column = columns[key]
            kind = column["type"]
            family = spec.lstrip("?")
            if (
                column["nullable"] != spec.startswith("?")
                or (family == "int" and not isinstance(kind, types.Integer))
                or (family == "json" and not isinstance(kind, types.JSON))
                or (
                    family == "uuid"
                    and not (
                        isinstance(kind, types.BINARY) and kind.length == 16
                        if mysql
                        else isinstance(kind, types.LargeBinary)
                    )
                )
                or (
                    family == "datetime"
                    and not (
                        isinstance(kind, types.DateTime)
                        and (not mysql or getattr(kind, "fsp", None) == 6)
                    )
                )
            ):
                raise RuntimeError("SETTINGS_SCHEMA_INVALID")
            default = column.get("default")
            zero = name == "feishu_sync_schedule" and key == "revision"
            if (zero and str(default).strip("'") != "0") or (not zero and default is not None):
                raise RuntimeError("SETTINGS_SCHEMA_INVALID")


def require_ldap_schema(inspector, connection, *, revision: str = "20261029_0027"):
    from sqlalchemy import text, types
    from sqlalchemy.dialects import mysql

    expected = {
        "ldap_identity_states": {
            "user_id": ("uuid", False),
            "directory_id": (36, False),
            "object_guid": ("uuid", False),
            "login_name": (320, False),
            "failed_attempts": ("int", False),
            "locked_until": ("datetime", True),
            "created_at": ("datetime", False),
            "updated_at": ("datetime", False),
        },
        "ldap_source_limits": {
            "source_hash": (64, False),
            "window_started_at": ("datetime", False),
            "attempts": ("int", False),
        },
        "auth_admin_guard": {"id": ("int", False)},
    }
    if revision in {"20261126_0031", "20261126_0032", "20261127_0033", "20261127_0034", "20261127_0035", "20261127_0036", "20261204_0037", "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"}:
        expected["ldap_identity_states"]["self_enrolled_at"] = ("datetime", True)
    dialect = getattr(getattr(inspector, "bind", None), "dialect", None)
    is_mysql = getattr(dialect, "name", None) == "mysql"

    def valid(column, kind, nullable):
        value = column["type"]
        if column.get("nullable") is not nullable:
            return False
        if type(kind) is int:
            return isinstance(value, types.String) and value.length == kind
        if kind == "uuid":
            return (
                (isinstance(value, types.BINARY) and value.length == 16)
                if is_mysql
                else isinstance(value, types.LargeBinary)
            )
        if kind == "int":
            return isinstance(value, types.Integer) and not getattr(value, "unsigned", False)
        if kind == "datetime":
            return (
                isinstance(value, mysql.DATETIME) and value.fsp == 6
                if is_mysql
                else isinstance(value, types.DateTime)
            )
        return False

    for table, fields in expected.items():
        if not inspector.has_table(table):
            raise RuntimeError("LDAP_SCHEMA_UNAVAILABLE")
        columns = {c["name"]: c for c in inspector.get_columns(table)}
        if set(columns) != set(fields) or any(
            not valid(columns[name], *kind) for name, kind in fields.items()
        ):
            raise RuntimeError("LDAP_SCHEMA_UNAVAILABLE")
        if "self_enrolled_at" in fields and "default" not in columns["self_enrolled_at"]:
            raise RuntimeError("LDAP_SCHEMA_UNAVAILABLE")
        pk = {
            "ldap_identity_states": ["user_id"],
            "ldap_source_limits": ["source_hash"],
            "auth_admin_guard": ["id"],
        }[table]
        if inspector.get_pk_constraint(table).get("constrained_columns") != pk:
            raise RuntimeError("LDAP_SCHEMA_UNAVAILABLE")
        for name,column in columns.items():
            default=column.get('default')
            default=str(default).strip("'\"").lower() if default is not None else None
            wanted='0' if name=='failed_attempts' else ('current_timestamp(6)' if is_mysql else 'current_timestamp') if name in ('created_at','updated_at') else None
            if default!=wanted:raise RuntimeError('LDAP_SCHEMA_UNAVAILABLE')
        if is_mysql:
            options=inspector.get_table_options(table)
            if str(options.get('mysql_engine','')).lower()!='innodb' or not str(options.get('mysql_collate','')).startswith('utf8mb4'):
                raise RuntimeError('LDAP_SCHEMA_UNAVAILABLE')
    columns = {c["name"]: c for c in inspector.get_columns("auth_sessions")}
    for name, kind in [("ldap_verified_at", "datetime"), ("ldap_identity_key", 73)]:
        column = columns.get(name)
        if column is None or not valid(column, kind, True) or column.get("default") is not None:
            raise RuntimeError("LDAP_SCHEMA_UNAVAILABLE")
    uniques = {
        tuple(c["column_names"]) for c in inspector.get_unique_constraints("ldap_identity_states")
    }
    if ("directory_id", "object_guid") not in uniques:
        raise RuntimeError("LDAP_SCHEMA_UNAVAILABLE")
    foreign = inspector.get_foreign_keys("ldap_identity_states")
    if not any(
        f["constrained_columns"] == ["user_id"]
        and f["referred_table"] == "users"
        and f["referred_columns"] == ["id"]
        and f.get("options", {}).get("ondelete") in (None, "RESTRICT", "NO ACTION")
        for f in foreign
    ):
        raise RuntimeError("LDAP_SCHEMA_UNAVAILABLE")
    rows = connection.execute(text("SELECT id FROM auth_admin_guard")).scalars().all()
    if rows != [1]:
        raise RuntimeError("LDAP_SCHEMA_UNAVAILABLE")

def require_onboarding_schema(inspector, connection, revision=None):
    """026 layout is strict; a legitimate active maintenance holder is valid.

    Migration initialization being idle is checked by the host transition,
    not by this normal SERVICE/runtime check used while a job owns the fence.
    """
    reflected = {}
    dialect = getattr(getattr(getattr(inspector, "bind", None), "dialect", None), "name", "mysql")
    for table, names in _ONBOARDING_COLUMNS.items():
        if table == "resource_onboarding_operations" and revision in {"20261127_0034", "20261127_0035", "20261127_0036", "20261204_0037", "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"}:
            names = names | {"vm_power_enabled"}
        if not inspector.has_table(table):
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
        columns = {c["name"]: c for c in inspector.get_columns(table)}
        if set(columns) != names:
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
        reflected[table] = columns
        unique = {tuple(inspector.get_pk_constraint(table).get("constrained_columns", []))}
        unique.update(
            tuple(i.get("column_names", []))
            for i in inspector.get_indexes(table)
            if i.get("unique") in (True, 1)
        )
        unique.update(
            tuple(i.get("column_names", [])) for i in inspector.get_unique_constraints(table)
        )
        if not all(shape in unique for shape in _ONBOARDING_UNIQUES[table]):
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
        if table == "resource_onboarding_operations":
            regular = {
                tuple(i.get("column_names", []))
                for i in inspector.get_indexes(table)
                if i.get("unique") in (False, 0)
            }
            if (
                not {
                    ("proxmox_node", "proxmox_vm_id", "status"),
                    ("status", "created_at"),
                    ("result_instance_id",),
                    ("instance_id", "status"),
                }
                <= regular
            ):
                raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    operation = reflected["resource_onboarding_operations"]
    nullable = {
        "source_version_marker",
        "pool_id",
        "dedicated_environment_id",
        "compatibility_key",
        "instance_id",
        "active_reservation",
        "connection_id",
        "result_instance_id",
        "retry_of",
    }
    if any(bool(c.get("nullable")) != (name in nullable) for name, c in operation.items()):
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    for name in (
        "id",
        "actor_user_id",
        "pool_id",
        "dedicated_environment_id",
        "instance_id",
        "result_instance_id",
        "retry_of",
    ):
        kind = operation[name]["type"]
        if dialect == "mysql" and (
            not isinstance(kind, types.BINARY) or getattr(kind, "length", None) != 16
        ):
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    for name, width in {
        "operation_key": 36,
        "proxmox_node": 128,
        "pve_selection_marker": 64,
        "source_version_marker": 36,
        "compatibility_key": 255,
        "connection_id": 255,
        "metadata_fingerprint": 64,
        "reason_code": 64,
    }.items():
        if (
            not isinstance(operation[name]["type"], types.String)
            or operation[name]["type"].length != width
        ):
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    for name in ("proxmox_vm_id", "last_host_sequence"):
        if not isinstance(operation[name]["type"], types.Integer):
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    if dialect == "mysql" and not isinstance(
        operation["last_host_sequence"]["type"], types.BigInteger
    ):
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    for name in ("active_reservation", "credentials_received"):
        kind = operation[name]["type"]
        if not isinstance(kind, types.Boolean) and not (
            type(kind) is mysql.TINYINT and kind.display_width == 1
        ):
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    for name in ("created_at", "updated_at"):
        kind = operation[name]["type"]
        if (
            not isinstance(kind, types.DateTime)
            or dialect == "mysql"
            and (type(kind) is not mysql.DATETIME or kind.fsp != 6)
        ):
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    if dialect == "mysql":
        expected_enums = {
            "mode": {"CREATE", "CREDENTIAL_UPDATE"},
            "status": {
                "AWAITING_INPUT",
                "QUEUED",
                "WAITING_FOR_IDLE",
                "APPLYING",
                "REGISTERING",
                "COMPLETED",
                "FAILED",
                "NEEDS_ATTENTION",
            },
            "stage": {
                "AWAITING_INPUT",
                "ACCEPTED",
                "WAITING_FOR_IDLE",
                "PREPARING",
                "STAGING",
                "APPLYING_CATALOG",
                "VERIFYING_JAVA",
                "ACTIVATING",
                "REGISTERING",
                "REGISTERED",
                "ENDING_MAINTENANCE",
                "COMPLETED",
                "FAILED",
                "NEEDS_ATTENTION",
            },
        }
        for name, expected in expected_enums.items():
            kind = operation[name]["type"]
            if not isinstance(kind, mysql.ENUM) or set(kind.enums) != expected:
                raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    fence = reflected["guacamole_maintenance_fence"]
    if any(
        bool(c.get("nullable")) != (name in {"holder_operation_id", "acquired_at", "released_at"})
        for name, c in fence.items()
    ):
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    if (
        not isinstance(fence["generation"]["type"], types.BigInteger)
        or not isinstance(fence["scope"]["type"], types.String)
        or fence["scope"]["type"].length != 32
    ):
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    if dialect == "mysql" and (
        not isinstance(fence["holder_operation_id"]["type"], types.BINARY)
        or fence["holder_operation_id"]["type"].length != 16
    ):
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    if not isinstance(fence["phase"]["type"], types.String) or fence["phase"]["type"].length != 32:
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    for name in ("acquired_at", "released_at"):
        kind = fence[name]["type"]
        if (
            not isinstance(kind, types.DateTime)
            or dialect == "mysql"
            and (type(kind) is not mysql.DATETIME or kind.fsp != 6)
        ):
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    rows = (
        connection.execute(
            text(
                "SELECT scope, holder_operation_id, generation, phase FROM guacamole_maintenance_fence"
            )
        )
        .mappings()
        .all()
    )
    if len(rows) != 1:
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    row = rows[0]
    if row["scope"] != "GLOBAL" or type(row["generation"]) is not int or row["generation"] < 0:
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    if row["holder_operation_id"] is None:
        if row["phase"] != "IDLE":
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    elif (
        row["phase"] not in {"APPLYING", "REGISTERING", "ENDING_MAINTENANCE"}
        or row["generation"] < 1
    ):
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    elif (
        connection.execute(
            text(
                "SELECT COUNT(*) FROM resource_onboarding_operations WHERE id=:holder AND active_reservation=1 AND status NOT IN ('COMPLETED','FAILED')"
            ),
            {"holder": row["holder_operation_id"]},
        ).scalar_one()
        != 1
    ):
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")


_CONTROL_COLUMNS = {
    "id",
    "enabled",
    "owner_hash",
    "claim_until",
    "heartbeat_at",
    "circuit_until",
    "consecutive_failures",
    "time_block",
    "pending_instance_id",
    "pending_generation",
    "pending_owner_hash",
    "pending_binding_revision",
    "pending_binding_hash",
    "pending_deadline",
}
_AUDIT_COLUMNS = {
    "actor_user_id",
    "action",
    "object_type",
    "result",
    "source_ip",
    "change_summary",
    "occurred_at",
}
_RUNTIME_COLUMNS = {
    "runtime_reported_at",
    "runtime_capability_enabled",
    "runtime_report_version",
    "runtime_report",
}


def _null_default(value: object) -> bool:
    if value is None:
        return True
    if not isinstance(value, str) or len(value) > 64:
        return False
    value = value.strip()
    while value.startswith("(") and value.endswith(")"):
        value = value[1:-1].strip()
    return value.upper() == "NULL"


def _runtime_type(name: str, value: object) -> bool:
    if name == "runtime_reported_at":
        return type(value) is mysql.DATETIME and value.fsp == 6
    if name == "runtime_capability_enabled":
        return isinstance(value, types.Boolean) or (
            type(value) is mysql.TINYINT and value.display_width == 1 and not value.unsigned
        )
    if name == "runtime_report_version":
        return type(value) in (types.Integer, types.INTEGER, mysql.INTEGER) and not getattr(
            value, "unsigned", False
        )
    return name == "runtime_report" and type(value) in (types.JSON, mysql.JSON)


def require_backend_control_schema(
    inspector: Inspector, connection: Connection | Session, revision: str
) -> None:
    """Preserve control/C2 structures and require the current 0026 layout.

    Host and SERVICE preflights carry the same small validator inline because
    the host package does not import application code. Their original event
    columns, indexes and legacy checks remain in their respective entrypoints.
    """
    if revision not in BACKEND_SCHEMA_REVISIONS:
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    reflected = {}
    for table, required in (
        ("proxmox_refresh_control", _CONTROL_COLUMNS),
        ("audit_logs", _AUDIT_COLUMNS),
    ):
        if not inspector.has_table(table):
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
        reflected[table] = {c["name"]: c for c in inspector.get_columns(table)}
        if not required <= reflected[table].keys():
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    singleton = connection.execute(
        text("SELECT COUNT(*) FROM proxmox_refresh_control WHERE id=1")
    ).scalar_one()
    if singleton != 1:
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    marker = {c["name"]: c for c in inspector.get_columns("workspace_instances")}.get(
        "registration_source_marker"
    )
    if (
        marker is None
        or not isinstance(marker.get("type"), types.String)
        or marker["type"].length != 36
        or marker.get("nullable") is not True
        or not _null_default(marker.get("default"))
    ):
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    if revision in BACKEND_SCHEMA_REVISIONS:
        columns = reflected["proxmox_refresh_control"]
        if not columns.keys() >= _RUNTIME_COLUMNS:
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
        for name in _RUNTIME_COLUMNS:
            column = columns[name]
            if (
                not _runtime_type(name, column.get("type"))
                or column.get("nullable") is not True
                or "default" not in column
                or not _null_default(column.get("default"))
            ):
                raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    require_onboarding_schema(inspector, connection, revision)
    require_ldap_schema(inspector, connection, revision=revision)
    require_settings_schema(inspector, revision)
    require_power_schema(inspector, revision)
    require_vm_snapshot_schema(inspector, revision)
    require_snapshot_scope_schema(inspector, revision)
    require_hospital_grant_rule_schema(inspector, revision)
    require_lease_allocation_schema(inspector, revision)
    require_access_info_schema(inspector, revision)
    require_vm_capacity_schema(inspector, revision)
    if revision == "20261226_0041" and connection.execute(text(
        "SELECT EXISTS(SELECT 1 FROM vm_asset_networks) OR EXISTS(SELECT 1 FROM vm_network_waits)"
    )).scalar_one():
        raise RuntimeError("RETAINED_NETWORK_DATA_PRESENT")


def _schema_indexes(inspector, table):
    definitions = {}
    for item in inspector.get_indexes(table):
        name = item.get("name")
        if name:
            definitions.setdefault(name, []).append(
                (item.get("unique"), list(item.get("column_names") or []))
            )
    try:
        constraints = inspector.get_unique_constraints(table)
    except (AttributeError, NotImplementedError):
        constraints = []
    for item in constraints:
        name = item.get("name")
        if name:
            columns = item.get("column_names", item.get("constrained_columns"))
            definitions.setdefault(name, []).append((True, list(columns or [])))
    return definitions


def _matches_unique(value, expected):
    return value is expected or (type(value) is int and value == int(expected))


def _require_index(inspector, table, name, columns, unique):
    definitions = _schema_indexes(inspector, table).get(name, [])
    if not definitions or any(
        list(actual_columns) != columns or not _matches_unique(actual_unique, unique)
        for actual_unique, actual_columns in definitions
    ):
        raise RuntimeError("SCHEMA_INDEX_INVALID")


def require_asset_lists_schema(inspector, revision):
    if revision not in {"20261124_0029", "20261125_0030", "20261126_0031", "20261126_0032", "20261127_0033", "20261127_0034", "20261127_0035", "20261127_0036", "20261204_0037", "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"}:
        return
    flag = {row["name"]: row for row in inspector.get_columns("remote_environments")}.get("asset_list_enabled", {})
    table = "remote_environment_assets"
    if (
        flag.get("nullable") is not False
        or not isinstance(flag.get("type"), (types.Boolean, mysql.TINYINT))
        or str(flag.get("default")).strip("'\"()") != "0"
        or not inspector.has_table(table)
        or inspector.get_pk_constraint(table).get("constrained_columns")
        != ["remote_environment_id", "workspace_instance_id"]
    ):
        raise RuntimeError("ASSET_LIST_SCHEMA_INVALID")


def require_collaboration_schema(inspector, role, revision, *, enabled):
    heads = ({"20261121_0028", "20261124_0029", "20261125_0030", "20261126_0031", "20261126_0032", "20261127_0033", "20261127_0034", "20261127_0035", "20261127_0036", "20261204_0037", "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"}
             if role == "backend" else {"0004_fe010_collaboration"})
    if revision not in heads:
        if enabled:
            raise RuntimeError("COLLABORATION_SCHEMA_INVALID")
        return
    required = {
        "collaboration_pairing_codes": "id digest user_id auth_session_id expires_at consumed_at",
        "collaboration_recipient_confirmations": (
            "id lease_id owner_auth_session_id remote_session_id pairing_code_id expires_at"
        ),
        "workspace_collaborations": (
            "id lease_id instance_id remote_session_id active_parent_id launch_reference original_tunnel_id "
            "owner_user_id owner_auth_session_id guest_user_id guest_auth_session_id guest_left_at state "
            "invitation_expires_at epoch gateway_revision writer last_operation_id activated_at "
            "stop_generation stop_operation_id close_witness_id close_runtime_generation release_after_close "
            "created_at updated_at"
        ),
        "collaboration_operations": "id collaboration_id auth_session_id key_digest fingerprint kind created_at",
    } if role == "backend" else {
        "gateway_collaborations": (
            "id lease_id launch_reference original_tunnel_id runtime_id anchor_id state epoch revision "
            "selected_writer writer guest_departed command_id command_kind command_target close_transport_ids "
            "stop_generation desktop_retired witness_id witness_delivered"
        ),
        "gateway_collaboration_transports": (
            "id launch_reference collaboration_id runtime_id epoch actor writable state source "
            "browser_session_digest browser_ticket_digest expires_at close_command_id close_epoch close_stop_generation"
        ),
        "gateway_collaboration_operations": (
            "id collaboration_id fingerprint kind grant_id command_epoch close_transport_ids stop_generation result"
        ),
    }
    unique = {
        "collaboration_pairing_codes": {("digest",)},
        "collaboration_recipient_confirmations": {("lease_id", "owner_auth_session_id", "pairing_code_id")},
        "workspace_collaborations": {("active_parent_id",)},
        "collaboration_operations": {("auth_session_id", "key_digest")},
    } if role == "backend" else {
        "gateway_collaborations": {("launch_reference",), ("original_tunnel_id",)},
    }
    for table, names in required.items():
        if not inspector.has_table(table):
            raise RuntimeError("COLLABORATION_SCHEMA_INVALID")
        columns = {column["name"]: column for column in inspector.get_columns(table)}
        if not set(names.split()) <= set(columns):
            raise RuntimeError("COLLABORATION_SCHEMA_INVALID")
        identifier = columns["id"]
        if (identifier["nullable"] or not isinstance(identifier["type"], (types.BINARY, types.LargeBinary))
                or getattr(identifier["type"], "length", None) != 16
                or inspector.get_pk_constraint(table).get("constrained_columns") != ["id"]):
            raise RuntimeError("COLLABORATION_SCHEMA_INVALID")
        uniques = {tuple(item.get("column_names") or ()) for item in inspector.get_unique_constraints(table)}
        uniques.update(tuple(item.get("column_names") or ()) for item in inspector.get_indexes(table)
                       if _matches_unique(item.get("unique"), True))
        if not unique.get(table, set()) <= uniques:
            raise RuntimeError("COLLABORATION_SCHEMA_INVALID")
    flag_table, flag_name = (("workspace_instances", "collaboration_enabled") if role == "backend"
                             else ("gateway_launches", "collaboration_tracking"))
    if not inspector.has_table(flag_table):
        raise RuntimeError("COLLABORATION_SCHEMA_INVALID")
    flag = {col["name"]: col for col in inspector.get_columns(flag_table)}.get(flag_name, {})
    if (not isinstance(flag.get("type"), (types.Boolean, mysql.TINYINT))
            or flag.get("nullable") is not False
            or str(flag.get("default")).strip("'\"()") != "0"):
        raise RuntimeError("COLLABORATION_SCHEMA_INVALID")


try:
    engine = create_engine(os.environ["FE012_21_HOST_DATABASE_URL"], pool_pre_ping=True)
    with engine.begin() as connection:
        inspector = inspect(connection)
        required = (
            {
                "remote_sessions": {
                    "connect_event_id", "disconnect_event_id", "connection_id", "launch_reference",
                    "ticket_digest", "browser_session_digest", "release_generation", "release_binding_fingerprint",
                },
                "guacamole_event_receipts": {
                    "event_id", "event_type", "lease_id", "launch_reference", "connection_id",
                    "guacamole_session_id",
                    "ticket_digest", "browser_session_digest", "canonicalization_version", "payload_sha256",
                    "status", "result_http_status", "result_code", "remote_session_id", "accepted_release_generation",
                    "witness_recorded_at", "created_at", "committed_at",
                },
            }
            if role == "backend"
            else {"gateway_event_outbox": {"ticket_digest", "browser_session_digest", "last_error_code", "last_error_http_status"}}
        )
        for table, columns in required.items():
            if not inspector.has_table(table):
                raise RuntimeError("TABLE_MISSING")
            if not columns <= {item["name"] for item in inspector.get_columns(table)}:
                raise RuntimeError("SCHEMA_COLUMNS_MISSING")
        heads = list(connection.execute(text("SELECT version_num FROM alembic_version")).scalars())
        if len(heads) != 1 or heads[0] not in expected_revisions:
            raise RuntimeError("ALEMBIC_HEAD_MISMATCH")
        require_collaboration_schema(
            inspector, role, heads[0], enabled=os.environ.get("FE010_PACKAGE_ENABLED") == "true"
        )
        if role == "backend":
            require_backend_control_schema(inspector, connection, heads[0])
            require_asset_lists_schema(inspector, heads[0])
            _require_index(
                inspector,
                "remote_sessions",
                "uq_remote_sessions_connect_event_id",
                ["connect_event_id"],
                True,
            )
            _require_index(
                inspector,
                "remote_sessions",
                "uq_remote_sessions_disconnect_event_id",
                ["disconnect_event_id"],
                True,
            )
            _require_index(
                inspector,
                "remote_sessions",
                "ix_remote_sessions_remote_event_identity",
                ["lease_id", "launch_reference"],
                False,
            )
            _require_index(
                inspector,
                "guacamole_event_receipts",
                "uq_guacamole_event_receipts_semantic",
                ["event_type", "lease_id", "launch_reference", "guacamole_session_id"],
                True,
            )
            _require_index(
                inspector,
                "guacamole_event_receipts",
                "ix_guacamole_event_receipts_terminal",
                ["event_type", "status", "committed_at"],
                False,
            )
            if connection.execute(text("SELECT COUNT(*) FROM guacamole_revoke_outbox WHERE status IN ('UNKNOWN','MANUAL_HOLD')")).scalar_one():
                raise RuntimeError("REVOKE_STATE_UNKNOWN")
            if connection.execute(text("SELECT COUNT(*) FROM remote_sessions WHERE disconnected_at IS NULL AND (connect_event_id IS NULL OR connection_id IS NULL OR launch_reference IS NULL OR ticket_digest IS NULL OR browser_session_digest IS NULL)")).scalar_one():
                raise RuntimeError("LEGACY_IDENTITY_BLOCKER")
            if connection.execute(text("SELECT COUNT(*) FROM workspace_leases WHERE status = 'RELEASING' AND (release_generation IS NULL OR release_binding_fingerprint IS NULL)")).scalar_one():
                raise RuntimeError("LEGACY_RELEASING_FENCE_BLOCKER")
        else:
            columns = {
                item["name"]: item for item in inspector.get_columns("gateway_event_outbox")
            }
            for name, minimum in (("status", 16), ("last_error_class", 64)):
                length = getattr(columns.get(name, {}).get("type"), "length", None)
                if type(length) is not int or length < minimum:
                    raise RuntimeError("SCHEMA_COLUMN_WIDTH_INVALID")
            if connection.execute(text("SELECT COUNT(*) FROM gateway_event_outbox WHERE event_type IN ('connect','disconnect') AND (ticket_digest IS NULL OR browser_session_digest IS NULL)")).scalar_one():
                raise RuntimeError("LEGACY_EVENT_IDENTITY_BLOCKER")
except Exception as exc:
    reason = str(exc)
    if reason not in known_reasons:
        reason = "SCHEMA_PREFLIGHT_UNAVAILABLE"
    print(f"FE012_21_PREFLIGHT=FAIL REASON={reason}", file=sys.stderr)
    raise SystemExit(1)
PY
  echo "FE012_21_PREFLIGHT=PASS MODE=$mode SCOPE=HOST_SCHEMA ROLE=$role"
  exit 0
fi

[[ "${FE012_21_EVENT_CAPABILITIES:-}" == "v1,receipt,manual_hold" ]] \
  || { echo "FE012_21_PREFLIGHT=FAIL REASON=CONTRACT_CAPABILITY_MISMATCH" >&2; exit 1; }
if [[ "$mode" == "FORWARD_MIGRATION" ]]; then
  alembic upgrade head
fi

python - <<'PY'
import os
import sys

try:
    from pathlib import Path
    from sqlalchemy import create_engine, inspect, text, types
    from sqlalchemy.dialects import mysql
    from sqlalchemy.engine import Connection
    from sqlalchemy.engine.reflection import Inspector
    from sqlalchemy.orm import Session
except Exception:
    print("FE012_21_PREFLIGHT=FAIL REASON=SCHEMA_VALIDATOR_UNAVAILABLE", file=sys.stderr)
    raise SystemExit(1)

known_reasons = {
    "DATABASE_URL_MISSING",
    "TABLE_REMOTE_SESSIONS_MISSING",
    "TABLE_GUACAMOLE_EVENT_RECEIPTS_MISSING",
    "TABLE_GATEWAY_EVENT_OUTBOX_MISSING",
    "COLUMNS_REMOTE_SESSIONS_MISSING",
    "COLUMNS_GUACAMOLE_EVENT_RECEIPTS_MISSING",
    "COLUMNS_GATEWAY_EVENT_OUTBOX_MISSING",
    "SCHEMA_INDEX_INVALID",
    "SCHEMA_COLUMN_WIDTH_INVALID",
    "ALEMBIC_HEAD_MISMATCH",
    "REVOKE_STATE_UNKNOWN",
    "LEGACY_IDENTITY_BLOCKER",
    "LEGACY_RELEASING_FENCE_BLOCKER",
    "LEGACY_EVENT_IDENTITY_BLOCKER",
    "CONTROL_SCHEMA_UNAVAILABLE",
    "COLLABORATION_SCHEMA_INVALID",
    "ASSET_LIST_SCHEMA_INVALID",
    "SETTINGS_SCHEMA_INVALID",
    "VM_POWER_SCHEMA_INVALID",
    "VM_SNAPSHOT_SCHEMA_INVALID",
    "VM_SNAPSHOT_SCOPE_SCHEMA_INVALID",
    "HOSPITAL_GRANT_RULE_SCHEMA_INVALID",
    "LEASE_ALLOCATION_SCHEMA_INVALID",
    "ACCESS_INFO_SCHEMA_INVALID",
    "VM_CAPACITY_SCHEMA_INVALID",
}


BACKEND_SCHEMA_REVISIONS = frozenset({"20261029_0027", "20261121_0028", "20261124_0029", "20261125_0030", "20261126_0031", "20261126_0032", "20261127_0033", "20261127_0034", "20261127_0035", "20261127_0036", "20261204_0037", "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"})
_ONBOARDING_COLUMNS = {
    "resource_onboarding_operations": {
        "id",
        "actor_user_id",
        "operation_key",
        "mode",
        "proxmox_node",
        "proxmox_vm_id",
        "pve_selection_marker",
        "source_version_marker",
        "pool_id",
        "dedicated_environment_id",
        "compatibility_key",
        "instance_id",
        "active_reservation",
        "connection_id",
        "result_instance_id",
        "metadata_fingerprint",
        "retry_of",
        "status",
        "stage",
        "reason_code",
        "last_host_sequence",
        "credentials_received",
        "created_at",
        "updated_at",
    },
    "guacamole_maintenance_fence": {
        "scope",
        "holder_operation_id",
        "generation",
        "phase",
        "acquired_at",
        "released_at",
    },
}
_ONBOARDING_UNIQUES = {
    "resource_onboarding_operations": (
        ("id",),
        ("actor_user_id", "operation_key"),
        ("proxmox_node", "proxmox_vm_id", "active_reservation"),
        ("instance_id", "active_reservation"),
    ),
    "guacamole_maintenance_fence": (("scope",),),
}


def snapshot_schema_definition() -> tuple[
    dict[str, dict[str, str]],
    dict[str, dict[str, tuple[str, ...]]],
    dict[str, dict[str, str]],
    dict[str, dict[str, tuple[str, ...]]],
]:
    columns = {
        "vm_snapshot_capabilities": {
            "instance_id": "binary(16)",
            "target_digest": "varchar(64)",
            "observed_at": "datetime(6)",
            "error_code": "varchar(64)?",
        },
        "vm_snapshot_operations": {
            "id": "binary(16)",
            "snapshot_id": "binary(16)",
            "instance_id": "binary(16)",
            "active_instance_id": "binary(16)?",
            "environment_id": "binary(16)",
            "actor_id": "binary(16)",
            "target_digest": "varchar(64)",
            "action": "varchar(8)",
            "state": "varchar(16)",
            "purpose": "varchar(200)",
            "task_upid": "varchar(255)?",
            "original_running": "tinyint(1)?",
            "pve_snapshot_time": "bigint?",
            "error_code": "varchar(64)?",
            "created_at": "datetime(6)",
            "updated_at": "datetime(6)",
            "finished_at": "datetime(6)?",
        },
    }
    indexes: dict[str, dict[str, tuple[str, ...]]] = {
        "vm_snapshot_operations": {"ix_vm_snapshot_asset_time": ("instance_id", "created_at")}
    }
    parents = {
        "vm_snapshot_capabilities": {"instance_id": "workspace_instances"},
        "vm_snapshot_operations": {"instance_id": "workspace_instances", "actor_id": "users"},
    }
    uniques: dict[str, dict[str, tuple[str, ...]]] = {
        "vm_snapshot_operations": {"uq_vm_snapshot_active_asset": ("active_instance_id",)}
    }
    return columns, indexes, parents, uniques


def require_vm_snapshot_schema(inspector, revision: str) -> None:
    if revision not in {"20261127_0035", "20261127_0036", "20261204_0037", "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"}:
        return
    from sqlalchemy.dialects import mysql, sqlite

    columns, indexes, parents, uniques = snapshot_schema_definition()
    is_mysql = inspector.bind.dialect.name == "mysql"
    dialect = mysql.dialect() if is_mysql else sqlite.dialect()
    aliases = (
        {}
        if is_mysql
        else {"blob": "binary(16)", "datetime": "datetime(6)", "boolean": "tinyint(1)"}
    )
    for table, expected in columns.items():
        if not inspector.has_table(table):
            raise RuntimeError("VM_SNAPSHOT_SCHEMA_INVALID")
        if is_mysql:
            options = inspector.get_table_options(table)
            if str(options.get("mysql_engine")).lower() != "innodb" or not str(
                options.get("mysql_collate", options.get("mysql_charset", ""))
            ).startswith("utf8mb4"):
                raise RuntimeError("VM_SNAPSHOT_SCHEMA_INVALID")
        shape = {}
        for col in inspector.get_columns(table):
            typ = col["type"].compile(dialect=dialect).lower()
            shape[col["name"]] = aliases.get(typ, typ) + ("?" if col["nullable"] else "")
            if col.get("default") is not None:
                raise RuntimeError("VM_SNAPSHOT_SCHEMA_INVALID")
        if shape != expected or inspector.get_pk_constraint(table)["constrained_columns"] != [
            next(iter(expected))
        ]:
            raise RuntimeError("VM_SNAPSHOT_SCHEMA_INVALID")
        unique = {
            i["name"]: tuple(i["column_names"]) for i in inspector.get_unique_constraints(table)
        }
        present: dict[str, tuple[str, ...]] = {}
        for idx in inspector.get_indexes(table):
            if not isinstance(idx.get("name"), str) or idx.get("dialect_options", {}).get(
                "mysql_length"
            ):
                raise RuntimeError("VM_SNAPSHOT_SCHEMA_INVALID")
            names = tuple(c for c in idx["column_names"] if isinstance(c, str))
            if len(names) != len(idx["column_names"]):
                raise RuntimeError("VM_SNAPSHOT_SCHEMA_INVALID")
            (unique if idx.get("unique") else present)[str(idx["name"])] = names
        if (
            unique != uniques.get(table, {})
            or not indexes.get(table, {}).items() <= present.items()
        ):
            raise RuntimeError("VM_SNAPSHOT_SCHEMA_INVALID")
        refs = {}
        for fk in inspector.get_foreign_keys(table):
            options = fk.get("options", {})
            if (
                len(fk["constrained_columns"]) != 1
                or fk["referred_columns"] != ["id"]
                or fk.get("referred_schema")
                not in (None, getattr(inspector, "default_schema_name", None))
                or any(
                    options.get(key) not in (None, "NO ACTION", "RESTRICT")
                    for key in ("ondelete", "onupdate")
                )
            ):
                raise RuntimeError("VM_SNAPSHOT_SCHEMA_INVALID")
            refs[fk["constrained_columns"][0]] = fk["referred_table"]
        if refs != parents[table]:
            raise RuntimeError("VM_SNAPSHOT_SCHEMA_INVALID")


def require_access_info_schema(inspector, revision):
    if revision not in {"20261222_0039", "20261224_0040", "20261226_0041"}:
        return
    columns = {c["name"]: c for c in inspector.get_columns("remote_environments")}
    for name, length in (("access_vpn_entry", 512), ("bastion_name", 128), ("access_bastion_url", 2048)):
        c = columns.get(name)
        if (c is None or c["nullable"] is not True or not _null_default(c["default"])
                or c.get("computed") is not None or c.get("autoincrement") is True
                or c["type"].compile(dialect=inspector.bind.dialect).lower() != f"varchar({length})"):
            raise RuntimeError("ACCESS_INFO_SCHEMA_INVALID")


CAPACITY_REVISION = "20261224_0040"
NETWORK_REVISION = "20261226_0041"


def network_tables() -> dict[str, dict[str, str]]:
    return {
        "vm_asset_networks": {
            "instance_id": "binary(16)", "mode": "varchar(8)", "revision": "int",
            "node": "varchar(128)", "vm_id": "int", "connection_id": "varchar(255)",
            "vm_uuid": "binary(16)?", "mac": "varchar(17)?", "subnet": "varchar(18)?",
            "ipv4": "varchar(15)?", "observed_at": "datetime(6)?", "agent_enabled": "tinyint(1)?",
            "reason": "varchar(40)?", "failures": "int", "retry_at": "datetime(6)?",
            "cooldown_until": "datetime(6)?", "reservation": "binary(16)?",
            "recovery_start": "binary(16)?",
        },
        "vm_network_waits": {
            "request_id": "binary(16)", "instance_id": "binary(16)", "first_instance_id": "binary(16)",
            "started_at": "datetime(6)?", "due_at": "datetime(6)", "reason": "varchar(40)?",
            "address_seen": "tinyint(1)", "budget_seconds": "int",
            "cold": "tinyint(1)", "finished": "tinyint(1)",
        },
    }


def capacity_tables() -> dict[str, dict[str, str]]:
    return {
        "vm_capacity_nodes": {
            "node": "varchar(128)",
            "revision": "int",
            "policy": "json",
            "observation": "json",
            "sampled_at": "datetime(6)?",
            "dispatch": "json",
        },
        "vm_capacity_samples": {
            "node": "varchar(128)",
            "bucket_at": "datetime(6)",
            "metrics": "json",
        },
        "vm_power_enrollments": {
            "instance_id": "binary(16)",
            "mode": "varchar(16)",
            "target_digest": "varchar(64)",
            "environment_id": "binary(16)",
            "confirmed_at": "datetime(6)",
            "exclusive": "tinyint(1)",
        },
    }


def require_vm_capacity_schema(inspector, revision: str) -> None:
    if revision not in (CAPACITY_REVISION, NETWORK_REVISION):
        return
    dialect = inspector.bind.dialect
    aliases = {"integer": "int"}
    if dialect.name == "sqlite":
        aliases.update({"blob": "binary(16)", "datetime": "datetime(6)", "boolean": "tinyint(1)"})
    tables = capacity_tables()
    if revision == NETWORK_REVISION:
        tables.update(network_tables())
    for table, expected in tables.items():
        if not inspector.has_table(table):
            raise RuntimeError("VM_CAPACITY_SCHEMA_INVALID")
        if dialect.name == "mysql":
            options = inspector.get_table_options(table)
            if str(options.get("mysql_engine")).lower() != "innodb" or not str(
                options.get("mysql_collate", options.get("mysql_charset", ""))
            ).startswith("utf8mb4"):
                raise RuntimeError("VM_CAPACITY_SCHEMA_INVALID")
        observed = {}
        for column in inspector.get_columns(table):
            kind = column["type"].compile(dialect=dialect).lower()
            observed[column["name"]] = aliases.get(kind, kind) + ("?" if column["nullable"] else "")
            if (
                column["default"] is not None
                or column.get("computed") is not None
                or column.get("autoincrement") is True
            ):
                raise RuntimeError("VM_CAPACITY_SCHEMA_INVALID")
        primary = ["node", "bucket_at"] if table == "vm_capacity_samples" else [next(iter(expected))]
        if (
            observed != expected
            or inspector.get_pk_constraint(table)["constrained_columns"] != primary
            or inspector.get_unique_constraints(table)
            or inspector.get_indexes(table)
            or inspector.get_foreign_keys(table)
        ):
            raise RuntimeError("VM_CAPACITY_SCHEMA_INVALID")


def require_lease_allocation_schema(inspector, revision):
    if revision not in {"20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"}:
        return
    columns = {column["name"]: column for column in inspector.get_columns("workspace_leases")}
    for name, kinds in (
        ("allocated_proxmox_vm_id", {"integer", "int"}),
        ("allocated_vm_name", {"varchar(255)"}),
    ):
        column = columns.get(name)
        if (
            column is None
            or column["nullable"] is not True
            or not _null_default(column["default"])
            or column.get("computed") is not None
            or column.get("autoincrement") is True
            or column["type"].compile(dialect=inspector.bind.dialect).lower() not in kinds
        ):
            raise RuntimeError("LEASE_ALLOCATION_SCHEMA_INVALID")


def require_hospital_grant_rule_schema(inspector, revision):
    import re
    RULES = 'hospital_grant_rules'
    GRANTS = 'hospital_access_grants'
    ERROR = 'HOSPITAL_GRANT_RULE_SCHEMA_INVALID'
    if revision not in {"20261204_0037", "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"}:
        return
    mysql = inspector.bind.dialect.name == "mysql"
    if not inspector.has_table(RULES) or not inspector.has_table(GRANTS):
        raise RuntimeError(ERROR)
    id_type = "binary(16)" if mysql else "blob"
    date_type = "datetime(6)" if mysql else "datetime"
    expected = {
        "id": (id_type, False),
        "name": ("varchar(120)", False),
        "user_id": (id_type, True),
        "group_id": (id_type, True),
        "starts_at": (date_type, True),
        "expires_at": (date_type, True),
        "is_default": ("tinyint(1)" if mysql else "boolean", False),
    }
    columns = inspector.get_columns(RULES)
    if {c["name"] for c in columns} != set(expected):
        raise RuntimeError(ERROR)
    for col in columns:
        typ = col["type"].compile(dialect=inspector.bind.dialect).lower()
        if expected[col["name"]] != (typ, col["nullable"]):
            raise RuntimeError(ERROR)
        if col["name"] == "is_default":
            if str(col.get("default")).strip("'") != "0":
                raise RuntimeError(ERROR)
        elif col.get("default") is not None:
            raise RuntimeError(ERROR)
    child = next((c for c in inspector.get_columns(GRANTS) if c["name"] == "rule_id"), None)
    if (
        not child
        or not child["nullable"]
        or child["default"] is not None
        or (child["type"].compile(dialect=inspector.bind.dialect).lower() != id_type)
    ):
        raise RuntimeError(ERROR)
    if inspector.get_pk_constraint(RULES)["constrained_columns"] != ["id"]:
        raise RuntimeError(ERROR)
    for table, name, field in (
        (RULES, "ix_hospital_grant_rules_user", "user_id"),
        (RULES, "ix_hospital_grant_rules_group", "group_id"),
        (GRANTS, "ix_hospital_access_grants_rule", "rule_id"),
    ):
        if not any(
            i["name"] == name
            and not i.get("unique")
            and i["column_names"] == [field]
            and not i.get("dialect_options", {}).get("mysql_length")
            for i in inspector.get_indexes(table)
        ):
            raise RuntimeError(ERROR)
    if mysql:
        options = inspector.get_table_options(RULES)
        if str(options.get("mysql_engine")).lower() != "innodb" or not str(
            options.get("mysql_collate", options.get("mysql_charset", ""))
        ).startswith("utf8mb4"):
            raise RuntimeError(ERROR)
    for table, field, parent in (
        (RULES, "user_id", "users"),
        (RULES, "group_id", "access_groups"),
        (GRANTS, "rule_id", RULES),
    ):
        edges = [
            fk for fk in inspector.get_foreign_keys(table) if field in fk["constrained_columns"]
        ]
        if len(edges) != 1:
            raise RuntimeError(ERROR)
        fk = edges[0]
        if (
            fk["constrained_columns"] != [field]
            or fk["referred_table"] != parent
            or fk["referred_columns"] != ["id"]
            or fk.get("referred_schema") not in {None, inspector.default_schema_name}
            or any(
                fk.get("options", {}).get(key) not in {None, "RESTRICT", "NO ACTION"}
                for key in ("onupdate", "ondelete")
            )
        ):
            raise RuntimeError(ERROR)
    checks = {
        entry["name"]: re.sub(r"[\s`\(\)]+", "", entry["sqltext"]).lower()
        for entry in inspector.get_check_constraints(RULES)
    }
    if checks != {
        "ck_hospital_grant_rules_principal": (
            "user_idisnotnullandgroup_idisnulloruser_idisnullandgroup_idisnotnull"
        ),
        "ck_hospital_grant_rules_window": "starts_atisnullorexpires_atisnullorstarts_at<expires_at",
    }:
        raise RuntimeError(ERROR)

def require_snapshot_scope_schema(inspector, revision: str) -> None:
    if revision not in {"20261127_0036", "20261204_0037", "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"}:
        return
    from sqlalchemy.dialects import mysql, sqlite

    table = "vm_snapshot_scope_bindings"
    if not inspector.has_table(table):
        raise RuntimeError("VM_SNAPSHOT_SCOPE_SCHEMA_INVALID")
    is_mysql = inspector.bind.dialect.name == "mysql"
    dialect = mysql.dialect() if is_mysql else sqlite.dialect()
    if is_mysql:
        options = inspector.get_table_options(table)
        if str(options.get("mysql_engine")).lower() != "innodb" or not str(
            options.get("mysql_collate", options.get("mysql_charset", ""))
        ).startswith("utf8mb4"):
            raise RuntimeError("VM_SNAPSHOT_SCOPE_SCHEMA_INVALID")
    columns = {}
    for item in inspector.get_columns(table):
        if item["nullable"] or item.get("default") is not None:
            raise RuntimeError("VM_SNAPSHOT_SCOPE_SCHEMA_INVALID")
        columns[item["name"]] = item["type"].compile(dialect=dialect).lower()
    if columns != {
        "operation_id": "binary(16)" if is_mysql else "blob",
        "scope_fingerprint": "varchar(64)",
    }:
        raise RuntimeError("VM_SNAPSHOT_SCOPE_SCHEMA_INVALID")
    if (
        inspector.get_pk_constraint(table)["constrained_columns"] != ["operation_id"]
        or inspector.get_unique_constraints(table)
        or any(i.get("unique") for i in inspector.get_indexes(table))
    ):
        raise RuntimeError("VM_SNAPSHOT_SCOPE_SCHEMA_INVALID")
    edges = inspector.get_foreign_keys(table)
    if len(edges) != 1:
        raise RuntimeError("VM_SNAPSHOT_SCOPE_SCHEMA_INVALID")
    edge = edges[0]
    if (
        edge["constrained_columns"] != ["operation_id"]
        or edge["referred_table"] != "vm_snapshot_operations"
        or edge["referred_columns"] != ["id"]
        or edge.get("referred_schema")
        not in {None, getattr(inspector, "default_schema_name", None)}
        or any(
            edge.get("options", {}).get(key) not in {None, "RESTRICT", "NO ACTION"}
            for key in ("ondelete", "onupdate")
        )
    ):
        raise RuntimeError("VM_SNAPSHOT_SCOPE_SCHEMA_INVALID")


def power_schema_definition() -> tuple[
    dict[str, dict[str, str]], dict[str, dict[str, tuple[str, ...]]], dict[str, dict[str, str]]
]:
    # A trailing '?' denotes a nullable column. All four tables start empty.
    columns = {
        "vm_power_policy": {"id": "int", "revision": "int", "idle_minutes": "int"},
        "vm_power_controls": {
            "instance_id": "binary(16)",
            "enabled": "tinyint(1)",
            "revision": "int",
            "node": "varchar(128)",
            "vm_id": "int",
            "connection_id": "varchar(255)",
            "target_digest": "varchar(64)",
            "scope_environment_id": "binary(16)?",
            "capability_observed_at": "datetime(6)",
            "phase": "varchar(16)",
            "idle_due_at": "datetime(6)?",
            "wake_request_id": "binary(16)?",
            "operation_id": "binary(16)?",
            "last_error": "varchar(64)?",
        },
        "vm_power_operations": {
            "id": "binary(16)",
            "instance_id": "binary(16)",
            "node": "varchar(128)",
            "vm_id": "int",
            "target_digest": "varchar(64)",
            "action": "varchar(8)",
            "state": "varchar(16)",
            "issued_at": "datetime(6)",
            "completed_at": "datetime(6)?",
            "task_upid": "varchar(255)?",
            "error": "varchar(64)?",
        },
        "workspace_wake_requests": {
            "id": "binary(16)",
            "instance_id": "binary(16)",
            "environment_id": "binary(16)",
            "duration_minutes": "int",
            "reason": "varchar(500)",
            "ticket_no": "varchar(128)?",
            "deadline_at": "datetime(6)",
        },
    }
    indexes: dict[str, dict[str, tuple[str, ...]]] = {
        "vm_power_controls": {"ix_vm_power_due": ("phase", "idle_due_at")},
        "vm_power_operations": {"ix_vm_power_node_running": ("node", "action", "state")},
    }
    parents = {
        "vm_power_controls": {"instance_id": "workspace_instances"},
        "vm_power_operations": {"instance_id": "workspace_instances"},
        "workspace_wake_requests": {
            "id": "workspace_lease_acquisitions",
            "instance_id": "workspace_instances",
            "environment_id": "remote_environments",
        },
    }
    return columns, indexes, parents


def require_power_schema(inspector, revision: str) -> None:
    if revision not in {"20261127_0033", "20261127_0034", "20261127_0035", "20261127_0036", "20261204_0037", "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"}:
        return
    from sqlalchemy.dialects import mysql, sqlite

    columns, indexes, parents = power_schema_definition()
    is_mysql = inspector.bind.dialect.name == "mysql"
    dialect = mysql.dialect() if is_mysql else sqlite.dialect()
    aliases = {"integer": "int"}
    if not is_mysql:
        aliases.update({"blob": "binary(16)", "datetime": "datetime(6)", "boolean": "tinyint(1)"})
    if revision in {"20261127_0034", "20261127_0035", "20261127_0036", "20261204_0037", "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"}:
        for name, specs in (
            ("workspace_instances", {"vm_power_enabled": "1", "vm_power_revision": "0"}),
            ("resource_onboarding_operations", {"vm_power_enabled": "1"}),
        ):
            observed_columns = {c["name"]: c for c in inspector.get_columns(name)}
            for column, default in specs.items():
                require_preference_column(observed_columns.get(column), dialect, column, default)
    for table, expected in columns.items():
        if not inspector.has_table(table):
            raise RuntimeError("VM_POWER_SCHEMA_INVALID")
        if is_mysql:
            options = inspector.get_table_options(table)
            if str(options.get("mysql_engine")).lower() != "innodb" or not str(
                options.get("mysql_collate", options.get("mysql_charset", ""))
            ).startswith("utf8mb4"):
                raise RuntimeError("VM_POWER_SCHEMA_INVALID")
        observed = {}
        for col in inspector.get_columns(table):
            kind = col["type"].compile(dialect=dialect).lower()
            observed[col["name"]] = aliases.get(kind, kind) + ("?" if col["nullable"] else "")
            if col.get("default") is not None:
                raise RuntimeError("VM_POWER_SCHEMA_INVALID")
        if observed != expected or inspector.get_pk_constraint(table)["constrained_columns"] != [
            next(iter(expected))
        ]:
            raise RuntimeError("VM_POWER_SCHEMA_INVALID")
        present = {}
        for index in inspector.get_indexes(table):
            if index.get("unique") or index.get("dialect_options", {}).get("mysql_length"):
                raise RuntimeError("VM_POWER_SCHEMA_INVALID")
            present[index["name"]] = tuple(index["column_names"])
        if (
            inspector.get_unique_constraints(table)
            or not indexes.get(table, {}).items() <= present.items()
        ):
            raise RuntimeError("VM_POWER_SCHEMA_INVALID")
        edges = {}
        for fk in inspector.get_foreign_keys(table):
            options = fk.get("options") or {}
            allowed = {None, "RESTRICT", "NO ACTION"}
            if (
                fk["referred_columns"] != ["id"]
                or len(fk["constrained_columns"]) != 1
                or fk.get("referred_schema")
                not in {None, getattr(inspector, "default_schema_name", None)}
                or options.get("ondelete") not in allowed
                or options.get("onupdate") not in allowed
            ):
                raise RuntimeError("VM_POWER_SCHEMA_INVALID")
            edges[fk["constrained_columns"][0]] = fk["referred_table"]
        if edges != parents.get(table, {}):
            raise RuntimeError("VM_POWER_SCHEMA_INVALID")


def require_preference_column(column, dialect, name, default):
    if column is None or column["nullable"] or str(column["default"]).strip("'") != default:
        raise RuntimeError("VM_POWER_SCHEMA_INVALID")
    kind = column["type"].compile(dialect=dialect).lower()
    expected = ("tinyint(1)", "boolean") if name == "vm_power_enabled" else ("integer", "int")
    if kind not in expected:
        raise RuntimeError("VM_POWER_SCHEMA_INVALID")


def require_settings_schema(inspector, revision):
    if revision not in {"20261126_0032", "20261127_0033", "20261127_0034", "20261127_0035", "20261127_0036", "20261204_0037", "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"}:
        return
    from sqlalchemy import types

    shapes = {
        "workspace_duration_policy": {
            "id": "int",
            "revision": "int",
            "options_minutes": "json",
            "default_request_minutes": "int",
            "default_renew_minutes": "int",
            "max_minutes": "int",
        },
        "feishu_sync_schedule": {
            "id": "int",
            "revision": "int",
            "interval_seconds": "?int",
            "worker_default_seconds": "?int",
            "next_run_at": "?datetime",
            "pending_request_id": "?uuid",
            "pending_requested_at": "?datetime",
            "pending_actor_id": "?uuid",
            "last_run_id": "?uuid",
        },
        "browser_certificate_observations": {
            "id": "int",
            "observed_at": "datetime",
            "expires_at": "datetime",
        },
    }
    mysql = inspector.bind.dialect.name == "mysql"
    for name, shape in shapes.items():
        if not inspector.has_table(name) or inspector.get_pk_constraint(name)[
            "constrained_columns"
        ] != ["id"]:
            raise RuntimeError("SETTINGS_SCHEMA_INVALID")
        columns = {column["name"]: column for column in inspector.get_columns(name)}
        if columns.keys() != shape.keys():
            raise RuntimeError("SETTINGS_SCHEMA_INVALID")
        for key, spec in shape.items():
            column = columns[key]
            kind = column["type"]
            family = spec.lstrip("?")
            if (
                column["nullable"] != spec.startswith("?")
                or (family == "int" and not isinstance(kind, types.Integer))
                or (family == "json" and not isinstance(kind, types.JSON))
                or (
                    family == "uuid"
                    and not (
                        isinstance(kind, types.BINARY) and kind.length == 16
                        if mysql
                        else isinstance(kind, types.LargeBinary)
                    )
                )
                or (
                    family == "datetime"
                    and not (
                        isinstance(kind, types.DateTime)
                        and (not mysql or getattr(kind, "fsp", None) == 6)
                    )
                )
            ):
                raise RuntimeError("SETTINGS_SCHEMA_INVALID")
            default = column.get("default")
            zero = name == "feishu_sync_schedule" and key == "revision"
            if (zero and str(default).strip("'") != "0") or (not zero and default is not None):
                raise RuntimeError("SETTINGS_SCHEMA_INVALID")


def require_ldap_schema(inspector, connection, *, revision: str = "20261029_0027"):
    from sqlalchemy import text, types
    from sqlalchemy.dialects import mysql

    expected = {
        "ldap_identity_states": {
            "user_id": ("uuid", False),
            "directory_id": (36, False),
            "object_guid": ("uuid", False),
            "login_name": (320, False),
            "failed_attempts": ("int", False),
            "locked_until": ("datetime", True),
            "created_at": ("datetime", False),
            "updated_at": ("datetime", False),
        },
        "ldap_source_limits": {
            "source_hash": (64, False),
            "window_started_at": ("datetime", False),
            "attempts": ("int", False),
        },
        "auth_admin_guard": {"id": ("int", False)},
    }
    if revision in {"20261126_0031", "20261126_0032", "20261127_0033", "20261127_0034", "20261127_0035", "20261127_0036", "20261204_0037", "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"}:
        expected["ldap_identity_states"]["self_enrolled_at"] = ("datetime", True)
    dialect = getattr(getattr(inspector, "bind", None), "dialect", None)
    is_mysql = getattr(dialect, "name", None) == "mysql"

    def valid(column, kind, nullable):
        value = column["type"]
        if column.get("nullable") is not nullable:
            return False
        if type(kind) is int:
            return isinstance(value, types.String) and value.length == kind
        if kind == "uuid":
            return (
                (isinstance(value, types.BINARY) and value.length == 16)
                if is_mysql
                else isinstance(value, types.LargeBinary)
            )
        if kind == "int":
            return isinstance(value, types.Integer) and not getattr(value, "unsigned", False)
        if kind == "datetime":
            return (
                isinstance(value, mysql.DATETIME) and value.fsp == 6
                if is_mysql
                else isinstance(value, types.DateTime)
            )
        return False

    for table, fields in expected.items():
        if not inspector.has_table(table):
            raise RuntimeError("LDAP_SCHEMA_UNAVAILABLE")
        columns = {c["name"]: c for c in inspector.get_columns(table)}
        if set(columns) != set(fields) or any(
            not valid(columns[name], *kind) for name, kind in fields.items()
        ):
            raise RuntimeError("LDAP_SCHEMA_UNAVAILABLE")
        if "self_enrolled_at" in fields and "default" not in columns["self_enrolled_at"]:
            raise RuntimeError("LDAP_SCHEMA_UNAVAILABLE")
        pk = {
            "ldap_identity_states": ["user_id"],
            "ldap_source_limits": ["source_hash"],
            "auth_admin_guard": ["id"],
        }[table]
        if inspector.get_pk_constraint(table).get("constrained_columns") != pk:
            raise RuntimeError("LDAP_SCHEMA_UNAVAILABLE")
        for name,column in columns.items():
            default=column.get('default')
            default=str(default).strip("'\"").lower() if default is not None else None
            wanted='0' if name=='failed_attempts' else ('current_timestamp(6)' if is_mysql else 'current_timestamp') if name in ('created_at','updated_at') else None
            if default!=wanted:raise RuntimeError('LDAP_SCHEMA_UNAVAILABLE')
        if is_mysql:
            options=inspector.get_table_options(table)
            if str(options.get('mysql_engine','')).lower()!='innodb' or not str(options.get('mysql_collate','')).startswith('utf8mb4'):
                raise RuntimeError('LDAP_SCHEMA_UNAVAILABLE')
    columns = {c["name"]: c for c in inspector.get_columns("auth_sessions")}
    for name, kind in [("ldap_verified_at", "datetime"), ("ldap_identity_key", 73)]:
        column = columns.get(name)
        if column is None or not valid(column, kind, True) or column.get("default") is not None:
            raise RuntimeError("LDAP_SCHEMA_UNAVAILABLE")
    uniques = {
        tuple(c["column_names"]) for c in inspector.get_unique_constraints("ldap_identity_states")
    }
    if ("directory_id", "object_guid") not in uniques:
        raise RuntimeError("LDAP_SCHEMA_UNAVAILABLE")
    foreign = inspector.get_foreign_keys("ldap_identity_states")
    if not any(
        f["constrained_columns"] == ["user_id"]
        and f["referred_table"] == "users"
        and f["referred_columns"] == ["id"]
        and f.get("options", {}).get("ondelete") in (None, "RESTRICT", "NO ACTION")
        for f in foreign
    ):
        raise RuntimeError("LDAP_SCHEMA_UNAVAILABLE")
    rows = connection.execute(text("SELECT id FROM auth_admin_guard")).scalars().all()
    if rows != [1]:
        raise RuntimeError("LDAP_SCHEMA_UNAVAILABLE")

def require_onboarding_schema(inspector, connection, revision=None):
    """026 layout is strict; a legitimate active maintenance holder is valid.

    Migration initialization being idle is checked by the host transition,
    not by this normal SERVICE/runtime check used while a job owns the fence.
    """
    reflected = {}
    dialect = getattr(getattr(getattr(inspector, "bind", None), "dialect", None), "name", "mysql")
    for table, names in _ONBOARDING_COLUMNS.items():
        if table == "resource_onboarding_operations" and revision in {"20261127_0034", "20261127_0035", "20261127_0036", "20261204_0037", "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"}:
            names = names | {"vm_power_enabled"}
        if not inspector.has_table(table):
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
        columns = {c["name"]: c for c in inspector.get_columns(table)}
        if set(columns) != names:
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
        reflected[table] = columns
        unique = {tuple(inspector.get_pk_constraint(table).get("constrained_columns", []))}
        unique.update(
            tuple(i.get("column_names", []))
            for i in inspector.get_indexes(table)
            if i.get("unique") in (True, 1)
        )
        unique.update(
            tuple(i.get("column_names", [])) for i in inspector.get_unique_constraints(table)
        )
        if not all(shape in unique for shape in _ONBOARDING_UNIQUES[table]):
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
        if table == "resource_onboarding_operations":
            regular = {
                tuple(i.get("column_names", []))
                for i in inspector.get_indexes(table)
                if i.get("unique") in (False, 0)
            }
            if (
                not {
                    ("proxmox_node", "proxmox_vm_id", "status"),
                    ("status", "created_at"),
                    ("result_instance_id",),
                    ("instance_id", "status"),
                }
                <= regular
            ):
                raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    operation = reflected["resource_onboarding_operations"]
    nullable = {
        "source_version_marker",
        "pool_id",
        "dedicated_environment_id",
        "compatibility_key",
        "instance_id",
        "active_reservation",
        "connection_id",
        "result_instance_id",
        "retry_of",
    }
    if any(bool(c.get("nullable")) != (name in nullable) for name, c in operation.items()):
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    for name in (
        "id",
        "actor_user_id",
        "pool_id",
        "dedicated_environment_id",
        "instance_id",
        "result_instance_id",
        "retry_of",
    ):
        kind = operation[name]["type"]
        if dialect == "mysql" and (
            not isinstance(kind, types.BINARY) or getattr(kind, "length", None) != 16
        ):
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    for name, width in {
        "operation_key": 36,
        "proxmox_node": 128,
        "pve_selection_marker": 64,
        "source_version_marker": 36,
        "compatibility_key": 255,
        "connection_id": 255,
        "metadata_fingerprint": 64,
        "reason_code": 64,
    }.items():
        if (
            not isinstance(operation[name]["type"], types.String)
            or operation[name]["type"].length != width
        ):
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    for name in ("proxmox_vm_id", "last_host_sequence"):
        if not isinstance(operation[name]["type"], types.Integer):
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    if dialect == "mysql" and not isinstance(
        operation["last_host_sequence"]["type"], types.BigInteger
    ):
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    for name in ("active_reservation", "credentials_received"):
        kind = operation[name]["type"]
        if not isinstance(kind, types.Boolean) and not (
            type(kind) is mysql.TINYINT and kind.display_width == 1
        ):
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    for name in ("created_at", "updated_at"):
        kind = operation[name]["type"]
        if (
            not isinstance(kind, types.DateTime)
            or dialect == "mysql"
            and (type(kind) is not mysql.DATETIME or kind.fsp != 6)
        ):
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    if dialect == "mysql":
        expected_enums = {
            "mode": {"CREATE", "CREDENTIAL_UPDATE"},
            "status": {
                "AWAITING_INPUT",
                "QUEUED",
                "WAITING_FOR_IDLE",
                "APPLYING",
                "REGISTERING",
                "COMPLETED",
                "FAILED",
                "NEEDS_ATTENTION",
            },
            "stage": {
                "AWAITING_INPUT",
                "ACCEPTED",
                "WAITING_FOR_IDLE",
                "PREPARING",
                "STAGING",
                "APPLYING_CATALOG",
                "VERIFYING_JAVA",
                "ACTIVATING",
                "REGISTERING",
                "REGISTERED",
                "ENDING_MAINTENANCE",
                "COMPLETED",
                "FAILED",
                "NEEDS_ATTENTION",
            },
        }
        for name, expected in expected_enums.items():
            kind = operation[name]["type"]
            if not isinstance(kind, mysql.ENUM) or set(kind.enums) != expected:
                raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    fence = reflected["guacamole_maintenance_fence"]
    if any(
        bool(c.get("nullable")) != (name in {"holder_operation_id", "acquired_at", "released_at"})
        for name, c in fence.items()
    ):
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    if (
        not isinstance(fence["generation"]["type"], types.BigInteger)
        or not isinstance(fence["scope"]["type"], types.String)
        or fence["scope"]["type"].length != 32
    ):
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    if dialect == "mysql" and (
        not isinstance(fence["holder_operation_id"]["type"], types.BINARY)
        or fence["holder_operation_id"]["type"].length != 16
    ):
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    if not isinstance(fence["phase"]["type"], types.String) or fence["phase"]["type"].length != 32:
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    for name in ("acquired_at", "released_at"):
        kind = fence[name]["type"]
        if (
            not isinstance(kind, types.DateTime)
            or dialect == "mysql"
            and (type(kind) is not mysql.DATETIME or kind.fsp != 6)
        ):
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    rows = (
        connection.execute(
            text(
                "SELECT scope, holder_operation_id, generation, phase FROM guacamole_maintenance_fence"
            )
        )
        .mappings()
        .all()
    )
    if len(rows) != 1:
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    row = rows[0]
    if row["scope"] != "GLOBAL" or type(row["generation"]) is not int or row["generation"] < 0:
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    if row["holder_operation_id"] is None:
        if row["phase"] != "IDLE":
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    elif (
        row["phase"] not in {"APPLYING", "REGISTERING", "ENDING_MAINTENANCE"}
        or row["generation"] < 1
    ):
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    elif (
        connection.execute(
            text(
                "SELECT COUNT(*) FROM resource_onboarding_operations WHERE id=:holder AND active_reservation=1 AND status NOT IN ('COMPLETED','FAILED')"
            ),
            {"holder": row["holder_operation_id"]},
        ).scalar_one()
        != 1
    ):
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")


_CONTROL_COLUMNS = {
    "id",
    "enabled",
    "owner_hash",
    "claim_until",
    "heartbeat_at",
    "circuit_until",
    "consecutive_failures",
    "time_block",
    "pending_instance_id",
    "pending_generation",
    "pending_owner_hash",
    "pending_binding_revision",
    "pending_binding_hash",
    "pending_deadline",
}
_AUDIT_COLUMNS = {
    "actor_user_id",
    "action",
    "object_type",
    "result",
    "source_ip",
    "change_summary",
    "occurred_at",
}
_RUNTIME_COLUMNS = {
    "runtime_reported_at",
    "runtime_capability_enabled",
    "runtime_report_version",
    "runtime_report",
}


def _null_default(value: object) -> bool:
    if value is None:
        return True
    if not isinstance(value, str) or len(value) > 64:
        return False
    value = value.strip()
    while value.startswith("(") and value.endswith(")"):
        value = value[1:-1].strip()
    return value.upper() == "NULL"


def _runtime_type(name: str, value: object) -> bool:
    if name == "runtime_reported_at":
        return type(value) is mysql.DATETIME and value.fsp == 6
    if name == "runtime_capability_enabled":
        return isinstance(value, types.Boolean) or (
            type(value) is mysql.TINYINT and value.display_width == 1 and not value.unsigned
        )
    if name == "runtime_report_version":
        return type(value) in (types.Integer, types.INTEGER, mysql.INTEGER) and not getattr(
            value, "unsigned", False
        )
    return name == "runtime_report" and type(value) in (types.JSON, mysql.JSON)


def require_backend_control_schema(
    inspector: Inspector, connection: Connection | Session, revision: str
) -> None:
    """Preserve control/C2 structures and require the current 0026 layout.

    Host and SERVICE preflights carry the same small validator inline because
    the host package does not import application code. Their original event
    columns, indexes and legacy checks remain in their respective entrypoints.
    """
    if revision not in BACKEND_SCHEMA_REVISIONS:
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    reflected = {}
    for table, required in (
        ("proxmox_refresh_control", _CONTROL_COLUMNS),
        ("audit_logs", _AUDIT_COLUMNS),
    ):
        if not inspector.has_table(table):
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
        reflected[table] = {c["name"]: c for c in inspector.get_columns(table)}
        if not required <= reflected[table].keys():
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    singleton = connection.execute(
        text("SELECT COUNT(*) FROM proxmox_refresh_control WHERE id=1")
    ).scalar_one()
    if singleton != 1:
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    marker = {c["name"]: c for c in inspector.get_columns("workspace_instances")}.get(
        "registration_source_marker"
    )
    if (
        marker is None
        or not isinstance(marker.get("type"), types.String)
        or marker["type"].length != 36
        or marker.get("nullable") is not True
        or not _null_default(marker.get("default"))
    ):
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    if revision in BACKEND_SCHEMA_REVISIONS:
        columns = reflected["proxmox_refresh_control"]
        if not columns.keys() >= _RUNTIME_COLUMNS:
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
        for name in _RUNTIME_COLUMNS:
            column = columns[name]
            if (
                not _runtime_type(name, column.get("type"))
                or column.get("nullable") is not True
                or "default" not in column
                or not _null_default(column.get("default"))
            ):
                raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    require_onboarding_schema(inspector, connection, revision)
    require_ldap_schema(inspector, connection, revision=revision)
    require_settings_schema(inspector, revision)
    require_power_schema(inspector, revision)
    require_vm_snapshot_schema(inspector, revision)
    require_snapshot_scope_schema(inspector, revision)
    require_hospital_grant_rule_schema(inspector, revision)
    require_lease_allocation_schema(inspector, revision)
    require_access_info_schema(inspector, revision)
    require_vm_capacity_schema(inspector, revision)
    if revision == "20261226_0041" and connection.execute(text(
        "SELECT EXISTS(SELECT 1 FROM vm_asset_networks) OR EXISTS(SELECT 1 FROM vm_network_waits)"
    )).scalar_one():
        raise RuntimeError("RETAINED_NETWORK_DATA_PRESENT")


def _schema_indexes(inspector, table):
    definitions = {}
    for item in inspector.get_indexes(table):
        name = item.get("name")
        if name:
            definitions.setdefault(name, []).append(
                (item.get("unique"), list(item.get("column_names") or []))
            )
    try:
        constraints = inspector.get_unique_constraints(table)
    except (AttributeError, NotImplementedError):
        constraints = []
    for item in constraints:
        name = item.get("name")
        if name:
            columns = item.get("column_names", item.get("constrained_columns"))
            definitions.setdefault(name, []).append((True, list(columns or [])))
    return definitions


def _matches_unique(value, expected):
    return value is expected or (type(value) is int and value == int(expected))


def _require_index(inspector, table, name, columns, unique):
    definitions = _schema_indexes(inspector, table).get(name, [])
    if not definitions or any(
        list(actual_columns) != columns or not _matches_unique(actual_unique, unique)
        for actual_unique, actual_columns in definitions
    ):
        raise RuntimeError("SCHEMA_INDEX_INVALID")


def require_asset_lists_schema(inspector, revision):
    if revision not in {"20261124_0029", "20261125_0030", "20261126_0031", "20261126_0032", "20261127_0033", "20261127_0034", "20261127_0035", "20261127_0036", "20261204_0037", "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"}:
        return
    flag = {row["name"]: row for row in inspector.get_columns("remote_environments")}.get("asset_list_enabled", {})
    table = "remote_environment_assets"
    if (
        flag.get("nullable") is not False
        or not isinstance(flag.get("type"), (types.Boolean, mysql.TINYINT))
        or str(flag.get("default")).strip("'\"()") != "0"
        or not inspector.has_table(table)
        or inspector.get_pk_constraint(table).get("constrained_columns")
        != ["remote_environment_id", "workspace_instance_id"]
    ):
        raise RuntimeError("ASSET_LIST_SCHEMA_INVALID")


def require_collaboration_schema(inspector, role, revision, *, enabled):
    heads = ({"20261121_0028", "20261124_0029", "20261125_0030", "20261126_0031", "20261126_0032", "20261127_0033", "20261127_0034", "20261127_0035", "20261127_0036", "20261204_0037", "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"}
             if role == "backend" else {"0004_fe010_collaboration"})
    if revision not in heads:
        if enabled:
            raise RuntimeError("COLLABORATION_SCHEMA_INVALID")
        return
    required = {
        "collaboration_pairing_codes": "id digest user_id auth_session_id expires_at consumed_at",
        "collaboration_recipient_confirmations": (
            "id lease_id owner_auth_session_id remote_session_id pairing_code_id expires_at"
        ),
        "workspace_collaborations": (
            "id lease_id instance_id remote_session_id active_parent_id launch_reference original_tunnel_id "
            "owner_user_id owner_auth_session_id guest_user_id guest_auth_session_id guest_left_at state "
            "invitation_expires_at epoch gateway_revision writer last_operation_id activated_at "
            "stop_generation stop_operation_id close_witness_id close_runtime_generation release_after_close "
            "created_at updated_at"
        ),
        "collaboration_operations": "id collaboration_id auth_session_id key_digest fingerprint kind created_at",
    } if role == "backend" else {
        "gateway_collaborations": (
            "id lease_id launch_reference original_tunnel_id runtime_id anchor_id state epoch revision "
            "selected_writer writer guest_departed command_id command_kind command_target close_transport_ids "
            "stop_generation desktop_retired witness_id witness_delivered"
        ),
        "gateway_collaboration_transports": (
            "id launch_reference collaboration_id runtime_id epoch actor writable state source "
            "browser_session_digest browser_ticket_digest expires_at close_command_id close_epoch close_stop_generation"
        ),
        "gateway_collaboration_operations": (
            "id collaboration_id fingerprint kind grant_id command_epoch close_transport_ids stop_generation result"
        ),
    }
    unique = {
        "collaboration_pairing_codes": {("digest",)},
        "collaboration_recipient_confirmations": {("lease_id", "owner_auth_session_id", "pairing_code_id")},
        "workspace_collaborations": {("active_parent_id",)},
        "collaboration_operations": {("auth_session_id", "key_digest")},
    } if role == "backend" else {
        "gateway_collaborations": {("launch_reference",), ("original_tunnel_id",)},
    }
    for table, names in required.items():
        if not inspector.has_table(table):
            raise RuntimeError("COLLABORATION_SCHEMA_INVALID")
        columns = {column["name"]: column for column in inspector.get_columns(table)}
        if not set(names.split()) <= set(columns):
            raise RuntimeError("COLLABORATION_SCHEMA_INVALID")
        identifier = columns["id"]
        if (identifier["nullable"] or not isinstance(identifier["type"], (types.BINARY, types.LargeBinary))
                or getattr(identifier["type"], "length", None) != 16
                or inspector.get_pk_constraint(table).get("constrained_columns") != ["id"]):
            raise RuntimeError("COLLABORATION_SCHEMA_INVALID")
        uniques = {tuple(item.get("column_names") or ()) for item in inspector.get_unique_constraints(table)}
        uniques.update(tuple(item.get("column_names") or ()) for item in inspector.get_indexes(table)
                       if _matches_unique(item.get("unique"), True))
        if not unique.get(table, set()) <= uniques:
            raise RuntimeError("COLLABORATION_SCHEMA_INVALID")
    flag_table, flag_name = (("workspace_instances", "collaboration_enabled") if role == "backend"
                             else ("gateway_launches", "collaboration_tracking"))
    if not inspector.has_table(flag_table):
        raise RuntimeError("COLLABORATION_SCHEMA_INVALID")
    flag = {col["name"]: col for col in inspector.get_columns(flag_table)}.get(flag_name, {})
    if (not isinstance(flag.get("type"), (types.Boolean, mysql.TINYINT))
            or flag.get("nullable") is not False
            or str(flag.get("default")).strip("'\"()") != "0"):
        raise RuntimeError("COLLABORATION_SCHEMA_INVALID")


try:
    url = os.environ.get("APP_DATABASE_URL") or os.environ.get("GATEWAY_DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL_MISSING")
    engine = create_engine(url, pool_pre_ping=True)
    is_gateway = "GATEWAY_DATABASE_URL" in os.environ and "APP_DATABASE_URL" not in os.environ
    expected_revisions = ({"0003_fe01221_event_contract", "0004_fe010_collaboration"} if is_gateway
                          else {"20261029_0027", "20261121_0028", "20261124_0029", "20261125_0030", "20261126_0031", "20261126_0032", "20261127_0033", "20261127_0034", "20261127_0035", "20261127_0036", "20261204_0037", "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"})
    required = (
        {
            "gateway_event_outbox": {
                "ticket_digest",
                "browser_session_digest",
                "last_error_code",
                "last_error_http_status",
            }
        }
        if is_gateway
        else {
            "remote_sessions": {
                "connect_event_id",
                "disconnect_event_id",
                "connection_id",
                "launch_reference",
                "ticket_digest",
                "browser_session_digest",
                "release_generation",
                "release_binding_fingerprint",
            },
            "guacamole_event_receipts": {
                "event_id",
                "event_type",
                "lease_id",
                "launch_reference",
                "connection_id",
                "guacamole_session_id",
                "ticket_digest",
                "browser_session_digest",
                "canonicalization_version",
                "payload_sha256",
                "status",
                "result_http_status",
                "result_code",
                "remote_session_id",
                "accepted_release_generation",
                "witness_recorded_at",
                "created_at",
                "committed_at",
            },
        }
    )
    with engine.begin() as conn:
        inspector = inspect(conn)
        for table, columns in required.items():
            if not inspector.has_table(table):
                raise RuntimeError(f"TABLE_{table.upper()}_MISSING")
            if not columns <= {item["name"] for item in inspector.get_columns(table)}:
                raise RuntimeError(f"COLUMNS_{table.upper()}_MISSING")
        heads = list(conn.execute(text("SELECT version_num FROM alembic_version")).scalars())
        if len(heads) != 1 or heads[0] not in expected_revisions:
            raise RuntimeError("ALEMBIC_HEAD_MISMATCH")
        require_collaboration_schema(
            inspector, "gateway" if is_gateway else "backend", heads[0],
            enabled=(os.environ.get("FE012_21_PREFLIGHT_MODE") == "FORWARD_MIGRATION"
                     or os.environ.get("GATEWAY_COLLABORATION_ENABLED" if is_gateway
                                       else "APP_COLLABORATION_ENABLED") == "true"),
        )
        if not is_gateway:
            require_backend_control_schema(inspector, conn, heads[0])
            require_asset_lists_schema(inspector, heads[0])
            _require_index(
                inspector,
                "remote_sessions",
                "uq_remote_sessions_connect_event_id",
                ["connect_event_id"],
                True,
            )
            _require_index(
                inspector,
                "remote_sessions",
                "uq_remote_sessions_disconnect_event_id",
                ["disconnect_event_id"],
                True,
            )
            _require_index(
                inspector,
                "remote_sessions",
                "ix_remote_sessions_remote_event_identity",
                ["lease_id", "launch_reference"],
                False,
            )
            _require_index(
                inspector,
                "guacamole_event_receipts",
                "uq_guacamole_event_receipts_semantic",
                ["event_type", "lease_id", "launch_reference", "guacamole_session_id"],
                True,
            )
            _require_index(
                inspector,
                "guacamole_event_receipts",
                "ix_guacamole_event_receipts_terminal",
                ["event_type", "status", "committed_at"],
                False,
            )
            if conn.execute(text("SELECT COUNT(*) FROM guacamole_revoke_outbox WHERE status IN ('UNKNOWN','MANUAL_HOLD')")).scalar_one():
                raise RuntimeError("REVOKE_STATE_UNKNOWN")
            if conn.execute(text("SELECT COUNT(*) FROM remote_sessions WHERE disconnected_at IS NULL AND (connect_event_id IS NULL OR connection_id IS NULL OR launch_reference IS NULL OR ticket_digest IS NULL OR browser_session_digest IS NULL)")).scalar_one():
                raise RuntimeError("LEGACY_IDENTITY_BLOCKER")
            if conn.execute(text("SELECT COUNT(*) FROM workspace_leases WHERE status = 'RELEASING' AND (release_generation IS NULL OR release_binding_fingerprint IS NULL)")).scalar_one():
                raise RuntimeError("LEGACY_RELEASING_FENCE_BLOCKER")
        else:
            gateway_columns = {
                item["name"]: item
                for item in inspector.get_columns("gateway_event_outbox")
            }
            for name, minimum in (("status", 16), ("last_error_class", 64)):
                length = getattr(gateway_columns.get(name, {}).get("type"), "length", None)
                if type(length) is not int or length < minimum:
                    raise RuntimeError("SCHEMA_COLUMN_WIDTH_INVALID")
            if conn.execute(text("SELECT COUNT(*) FROM gateway_event_outbox WHERE event_type IN ('connect','disconnect') AND (ticket_digest IS NULL OR browser_session_digest IS NULL)")).scalar_one():
                raise RuntimeError("LEGACY_EVENT_IDENTITY_BLOCKER")
except Exception as exc:
    reason = str(exc)
    if reason not in known_reasons:
        reason = "SCHEMA_PREFLIGHT_UNAVAILABLE"
    print(f"FE012_21_PREFLIGHT=FAIL REASON={reason}", file=sys.stderr)
    raise SystemExit(1)

marker = Path(os.environ.get("FE012_21_PREFLIGHT_MARKER", "/run/remote-ops/fe012-21-schema.ready"))
marker.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
marker.write_text("FE012_21_SCHEMA_READY_V1\n", encoding="ascii")
print(f"FE012_21_PREFLIGHT=PASS MODE={os.environ.get('FE012_21_PREFLIGHT_MODE', 'SERVICE')}")
PY
