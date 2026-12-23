"""Root-controlled, read-only catalog metadata producer. No catalog publication."""

from __future__ import annotations
import json
import re
import subprocess
import uuid
from pathlib import Path

from .core import ReleaseError, atomic_write, canonical_bytes, read_ordinary, sha256
from .c2_shared import source, catalog
from .c2_config import JSON_KEY, ENABLED_KEY, PROOF_KEY, PROOF_SHA_KEY

COMPANY_CERTIFICATE_POLICY_KEY = "APP_COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_ENABLED"
CERTIFICATE_EXCEPTION_APPROVAL = "COMPANY-TEST-RDP-EXCEPTION-20261020"
CERTIFICATE_POLICIES = frozenset(
    {"STRICT", "TEST_DEDICATED_EXCEPTION", "COMPANY_TEST_VM_EXCEPTION"}
)

# Select exactly one actual Java process. docker exec's environment is the
# original Compose environment, not the environment rewritten by entrypoint.
LOADED_CATALOG_SCRIPT = r"""set -eu
count=0
selected=''
selected_start=''
selected_executable=''
value=''
is_check() {
  test "$(tr '\000' '\n' < "$1/cmdline" 2>/dev/null | tail -n 1)" = org.apache.guacamole.remoteops.AssetConfigCheck
}
for process in /proc/[0-9]*; do
  executable=$(readlink "$process/exe" 2>/dev/null || true)
  case "$executable" in */java) ;; *) continue ;; esac
  if is_check "$process"; then continue; fi
  started=$(awk '{print $22}' "$process/stat")
  current=$(grep -az '^REMOTE_OPS_CONNECTION_CATALOG_FILE=' "$process/environ" | tr '\000' '\n')
  case "$current" in *'
'*) exit 78 ;; esac
  current=${current#REMOTE_OPS_CONNECTION_CATALOG_FILE=}
  test -n "$current" || continue
  count=$((count + 1)); value=$current; selected=$process
  selected_start=$started; selected_executable=$executable
done
test "$count" = 1
start=$selected_start
test -n "$start"
case "$value" in /tmp/remote-ops-guacamole-secrets.*/connection_catalog) ;; *) exit 78 ;; esac
printf '%s\n' "$value" | LC_ALL=C grep -Eq '^/tmp/remote-ops-guacamole-secrets\.[A-Za-z0-9]{10}/connection_catalog$'
test ! -L "$value"; test -f "$value"
test ! -L "$(dirname "$value")"
test "$(stat -c '%u:%a' "$value")" = '1001:400'
test "$(stat -c '%u:%a' "$(dirname "$value")")" = '1001:700'
file_identity=$(stat -c '%d:%i:%s:%u:%a:%Y:%Z' "$value")
digest=$(sha256sum "$value")
test ! -L "$value"; test ! -L "$(dirname "$value")"
test "$(stat -c '%d:%i:%s:%u:%a:%Y:%Z' "$value")" = "$file_identity"
test "$(awk '{print $22}' "$selected/stat")" = "$start"
again=$(grep -az '^REMOTE_OPS_CONNECTION_CATALOG_FILE=' "$selected/environ" | tr '\000' '\n')
case "$again" in *'
'*) exit 78 ;; esac
again=${again#REMOTE_OPS_CONNECTION_CATALOG_FILE=}
test "$again" = "$value"
test "$(readlink "$selected/exe")" = "$selected_executable"
again_count=0
for process in /proc/[0-9]*; do
  executable=$(readlink "$process/exe" 2>/dev/null || true)
  case "$executable" in */java)
    if is_check "$process"; then continue; fi
    again_count=$((again_count + 1)); test "$process" = "$selected" ;;
  esac
done
test "$again_count" = 1
printf '%s\n' "$digest"
"""


class DockerSourceReader:
    def __init__(self, root: Path, project: str, *, docker="docker", runner=None):
        self.root = Path(root)
        self.project = project
        self.docker = docker
        self.runner = runner or subprocess.run

    def run(self, args, *, data=None, timeout=30):
        try:
            r = self.runner(
                [self.docker, *args],
                input=data,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
            )
            if r.returncode:
                raise ValueError()
            return r.stdout
        except (OSError, ValueError, subprocess.TimeoutExpired):
            raise ReleaseError("REGISTRATION_PRODUCER_READ_FAILED") from None

    def service(self, role):
        ids = (
            self.run(
                [
                    "ps",
                    "-q",
                    "--no-trunc",
                    "--filter",
                    "label=com.docker.compose.project=" + self.project,
                    "--filter",
                    "label=com.docker.compose.service=" + role,
                ]
            )
            .decode()
            .split()
        )
        if len(ids) != 1 or not re.fullmatch("[0-9a-f]{64}", ids[0]):
            raise ReleaseError("REGISTRATION_PRODUCER_IDENTITY_INVALID")
        rows = json.loads(self.run(["inspect", ids[0]]))
        if len(rows) != 1:
            raise ReleaseError("REGISTRATION_PRODUCER_IDENTITY_INVALID")
        row = rows[0]
        labels = row.get("Config", {}).get("Labels") or {}
        if (
            row.get("Id") != ids[0]
            or row.get("State", {}).get("Running") is not True
            or labels.get("com.docker.compose.project") != self.project
            or labels.get("com.docker.compose.service") != role
        ):
            raise ReleaseError("REGISTRATION_PRODUCER_IDENTITY_INVALID")
        return row

    def bindings(self):
        api = self.service("api")
        labels = api["Config"]["Labels"]
        if labels.get("com.docker.compose.project.working_dir") != str(self.root):
            raise ReleaseError("REGISTRATION_PRODUCER_IDENTITY_INVALID")
        code = """import json,os
from pathlib import Path
from sqlalchemy import create_engine,text
from sqlalchemy.engine import URL
e=os.environ
engine=create_engine(URL.create('mysql+pymysql',username=e['APP_DATABASE_USER'],password=Path('/run/secrets/app_db_password').read_text().strip(),host=e['APP_DATABASE_HOST'],port=int(e['APP_DATABASE_PORT']),database=e['APP_DATABASE_NAME']))
with engine.connect() as c:
 c.exec_driver_sql('SET TRANSACTION READ ONLY')
 rows=c.execute(text('SELECT proxmox_node,proxmox_vm_id,guacamole_connection_id FROM workspace_instances WHERE guacamole_connection_id IS NOT NULL ORDER BY id')).mappings().all()
 identity={'server_uuid':c.execute(text('SELECT @@server_uuid')).scalar_one(),'database':e['APP_DATABASE_NAME'],'user':e['APP_DATABASE_USER']}
 print(json.dumps({'bindings':[dict(r) for r in rows],'database_identity':identity}));c.rollback()
engine.dispose()
"""
        raw = self.run(["exec", "-i", api["Id"], "python", "-"], data=code.encode())
        payload = source.strict_json(raw, maximum=2 * 1024 * 1024)
        if not isinstance(payload, dict) or set(payload) != {
            "bindings",
            "database_identity",
        }:
            raise ReleaseError("REGISTRATION_PRODUCER_DATABASE_UNVERIFIED")
        api["c2_database_identity"] = payload["database_identity"]
        return payload["bindings"], api

    def loaded_catalog(self):
        row = self.service("guacamole")
        result = (
            self.run(
                [
                    "exec",
                    "--user",
                    "1001:1001",
                    row["Id"],
                    "sh",
                    "-eu",
                    "-c",
                    LOADED_CATALOG_SCRIPT,
                ]
            )
            .decode()
            .split()
        )
        if len(result) != 2 or not re.fullmatch("[0-9a-f]{64}", result[0]):
            raise ReleaseError("REGISTRATION_LOADED_CATALOG_UNVERIFIED")
        after = self.service("guacamole")
        identity = {
            "id": row["Id"],
            "image_id": row["Image"],
            "started_at": row["State"]["StartedAt"],
            "project": self.project,
        }
        if (after["Id"], after["Image"], after["State"]["StartedAt"]) != (
            row["Id"],
            row["Image"],
            row["State"]["StartedAt"],
        ):
            raise ReleaseError("REGISTRATION_PRODUCER_IDENTITY_INVALID")
        return result[0], identity

    def verify_asset(self, store, connection, operation, base_digest, *, candidate):
        from .asset_store import STORE_MOUNT, KEY_MOUNT, identity, version

        identity(connection)
        version(operation)
        row = self.service("guacamole")
        for source, target in ((store.records, STORE_MOUNT), (store.key_file, KEY_MOUNT)):
            mounts = [item for item in row["Mounts"] if item["Destination"] == target]
            if len(mounts) != 1 or mounts[0]["Source"] != str(source) or mounts[0]["RW"] is not False:
                raise ReleaseError("ASSET_MOUNT_UNVERIFIED")
        script = LOADED_CATALOG_SCRIPT + r"""
grep -azqx 'REMOTE_OPS_ASSET_STORE_DIR=/run/remote-ops/assets' "$selected/environ"
grep -azqx 'REMOTE_OPS_ASSET_KEY_FILE=/run/secrets/remote_ops_asset_key' "$selected/environ"
export REMOTE_OPS_ASSET_STORE_DIR=/run/remote-ops/assets
export REMOTE_OPS_ASSET_KEY_FILE=/run/secrets/remote_ops_asset_key
export REMOTE_OPS_CONNECTION_CATALOG_FILE="$value"
exec "$selected_executable" -Xmx32m -cp /etc/guacamole/extensions/remote-ops-guacamole.jar org.apache.guacamole.remoteops.AssetConfigCheck
"""
        data = f"{connection}\n{operation}\n" + ("candidate\n" if candidate else "")
        result = self.run(["exec", "-i", "--user", "1001:1001", row["Id"], "sh", "-eu", "-c", script],
                          data=data.encode(), timeout=10).decode().split()
        after = self.service("guacamole")
        if (len(result) != 3 or result[0] != base_digest or result[2] != operation
                or after["Id"] != row["Id"] or after["State"]["StartedAt"] != row["State"]["StartedAt"]):
            raise ReleaseError("ASSET_READBACK_UNVERIFIED")


def produce(
    *,
    reader,
    catalog_path: Path,
    declarations_path: Path,
    output: Path,
    environment: str,
    version_root: Path,
    source_commit: str,
    state: str,
    provider_values,
    pve_host_mapping=None,
    company_test_policy_enabled=None,
):
    """Consume explicit D and a current DB B. Only a root-only proof is emitted."""
    if state not in {"STAGED", "ACTIVE"}:
        raise ReleaseError("REGISTRATION_SOURCE_INVALID")
    approval_raw = read_ordinary(declarations_path, private=True)
    if company_test_policy_enabled is None:
        company_test_policy_enabled = provider_values.get(COMPANY_CERTIFICATE_POLICY_KEY, False)
    if type(company_test_policy_enabled) is str:
        if company_test_policy_enabled not in {"true", "false"}:
            raise ReleaseError("REGISTRATION_SOURCE_POLICY_INVALID")
        company_test_policy_enabled = company_test_policy_enabled == "true"
    if type(company_test_policy_enabled) is not bool:
        raise ReleaseError("REGISTRATION_SOURCE_POLICY_INVALID")
    try:
        approval = source.strict_json(approval_raw)
        if (
            set(approval) != {"version", "approval", "declarations"}
            or approval["version"] != 1
            or approval["approval"] != "EXPLICIT_HOST_C2"
        ):
            raise ValueError()
        declared = source.declarations(approval["declarations"])
    except (ValueError, TypeError, KeyError):
        raise ReleaseError("REGISTRATION_DECLARATION_UNAPPROVED") from None
    raw = read_ordinary(catalog_path, private=True)
    if len(raw) > 2 * 1024 * 1024:
        raise ReleaseError("REGISTRATION_CATALOG_TOO_LARGE")
    try:
        inventory = catalog.load_catalog_inventory(catalog_path)
        first, api = reader.bindings()
        bound = {
            x["guacamole_connection_id"] for x in first if x["guacamole_connection_id"]
        }
        catalog.validate_catalog_bindings(
            inventory,
            expected_connection_ids=bound,
            declared_connection_ids={x["connection_id"] for x in declared},
        )
        for item in declared:
            record = inventory.records[item["connection_id"]]
            policy = item["certificate_policy"]
            if policy not in CERTIFICATE_POLICIES or not record.nla:
                raise ValueError()
            if policy == "COMPANY_TEST_VM_EXCEPTION" and (
                not company_test_policy_enabled or not record.ignore_certificate
            ):
                raise ValueError()
            if record.ignore_certificate and policy not in {
                "TEST_DEDICATED_EXCEPTION",
                "COMPANY_TEST_VM_EXCEPTION",
            }:
                raise ValueError()
            if any(
                x["guacamole_connection_id"] == item["connection_id"]
                and (
                    x["proxmox_node"] != item["proxmox_node"]
                    or x["proxmox_vm_id"] != item["proxmox_vm_id"]
                )
                for x in first
            ):
                raise ValueError()
            if any(
                x["proxmox_node"] == item["proxmox_node"]
                and x["proxmox_vm_id"] == item["proxmox_vm_id"]
                and x["guacamole_connection_id"] != item["connection_id"]
                for x in first
            ):
                raise ValueError()
        loaded, identity = (
            reader.loaded_catalog() if state == "ACTIVE" else (None, None)
        )
        if state == "ACTIVE" and loaded != sha256(raw):
            raise ValueError()
        second, api_second = reader.bindings()
        if (
            first != second
            or api["Id"] != api_second["Id"]
            or api["c2_database_identity"] != api_second["c2_database_identity"]
            or read_ordinary(catalog_path, private=True) != raw
        ):
            raise ValueError()
    except (ValueError, TypeError, KeyError, catalog.CatalogError):
        raise ReleaseError("REGISTRATION_SOURCE_IDENTITY_OR_POLICY_INVALID") from None
    projection = source.parse_source(
        {
            "version": 1,
            "state": state,
            "source_version_marker": str(uuid.uuid4()),
            "declarations": declared,
        }
    )
    from .c2_config import provider_binding

    proof = {
        "producer": "C2_HOST_CONTROLLED_V1",
        "state": state,
        "environment": environment,
        "version_root": str(version_root),
        "source_commit": source_commit,
        "projection_sha256": sha256(source.canonical(projection.mapping())),
        "approval_sha256": sha256(approval_raw),
        "approval_path": str(declarations_path),
        "catalog_sha256": sha256(raw),
        "catalog_path": str(catalog_path),
        "runtime_root": str(reader.root),
        "project": reader.project,
        "api_identity": {"id": api["Id"], "image_id": api["Image"]},
        "provider_identity": sha256(
            canonical_bytes(
                {
                    k: v
                    for k, v in (
                        x.split("=", 1) for x in api["Config"]["Env"] if "=" in x
                    )
                    if k in {"APP_PROXMOX_API_BASE_URL", "APP_PROXMOX_CA_CERT_FILE"}
                }
            )
        ),
        "binding_snapshot_sha256": sha256(source.canonical(first)),
        "database_identity": api["c2_database_identity"],
        "exact_union_verified": True,
        "policy_verified": True,
        "certificate_policy_enabled": company_test_policy_enabled,
        "certificate_exception_approval": (
            CERTIFICATE_EXCEPTION_APPROVAL
            if any(
                item["certificate_policy"] == "COMPANY_TEST_VM_EXCEPTION"
                for item in declared
            )
            else None
        ),
        "loaded_catalog_verified": state == "ACTIVE",
        "provider_binding": provider_binding(
            provider_values, version_root=reader.root, pve_host_mapping=pve_host_mapping
        ),
        "guacamole_identity": identity,
    }
    if output.exists() or output.is_symlink():
        raise ReleaseError("REGISTRATION_OUTPUT_EXISTS")
    output.mkdir(mode=0o700, parents=True)
    output.chmod(0o700)
    proof_path = output / "producer-proof.json"
    atomic_write(proof_path, canonical_bytes(proof), mode=0o600)
    values = {
        JSON_KEY: source.canonical(projection.mapping()).decode(),
        ENABLED_KEY: "true" if state == "ACTIVE" else "false",
        PROOF_KEY: str(proof_path),
        PROOF_SHA_KEY: sha256(read_ordinary(proof_path, private=True)),
    }
    atomic_write(output / "config-values.json", canonical_bytes(values), mode=0o600)
    return {
        "status": "PREPARED",
        "code": "REGISTRATION_SOURCE_PRODUCED",
        "output_path": str(output / "config-values.json"),
    }


def verify_live_proof(proof, values, *, docker="docker", runtime_root=None):
    """Recheck the exact approved inputs before publishing/activating configuration."""
    parsed = source.parse_source(values[JSON_KEY])
    proof_enabled = proof.get("certificate_policy_enabled")
    if "certificate_policy_enabled" in proof and type(proof_enabled) is not bool:
        raise ReleaseError("REGISTRATION_SOURCE_CHANGED")
    if any(item["certificate_policy"] == "COMPANY_TEST_VM_EXCEPTION" for item in parsed.declared):
        if proof_enabled is not True or proof.get("certificate_exception_approval") != CERTIFICATE_EXCEPTION_APPROVAL:
            raise ReleaseError("REGISTRATION_SOURCE_CHANGED")
    if (
        sha256(read_ordinary(Path(proof["catalog_path"]), private=True))
        != proof["catalog_sha256"]
    ):
        raise ReleaseError("REGISTRATION_SOURCE_CHANGED")
    if (
        sha256(read_ordinary(Path(proof["approval_path"]), private=True))
        != proof["approval_sha256"]
    ):
        raise ReleaseError("REGISTRATION_SOURCE_CHANGED")
    reader = DockerSourceReader(
        Path(runtime_root or proof["runtime_root"]), proof["project"], docker=docker
    )
    bindings, api = reader.bindings()
    if api.get("c2_database_identity") != proof.get("database_identity"):
        raise ReleaseError("REGISTRATION_SOURCE_CHANGED")
    provider_identity = sha256(
        canonical_bytes(
            {
                k: v
                for k, v in (x.split("=", 1) for x in api["Config"]["Env"] if "=" in x)
                if k in {"APP_PROXMOX_API_BASE_URL", "APP_PROXMOX_CA_CERT_FILE"}
            }
        )
    )
    if provider_identity != proof["provider_identity"]:
        raise ReleaseError("REGISTRATION_SOURCE_CHANGED")
    for item in parsed.declared:
        if any(
            x["guacamole_connection_id"] == item["connection_id"]
            and (
                x["proxmox_node"] != item["proxmox_node"]
                or x["proxmox_vm_id"] != item["proxmox_vm_id"]
            )
            for x in bindings
        ):
            raise ReleaseError("REGISTRATION_SOURCE_CHANGED")
        if any(
            x["proxmox_node"] == item["proxmox_node"]
            and x["proxmox_vm_id"] == item["proxmox_vm_id"]
            and x["guacamole_connection_id"] != item["connection_id"]
            for x in bindings
        ):
            raise ReleaseError("REGISTRATION_SOURCE_CHANGED")
    ids = {
        x["guacamole_connection_id"] for x in bindings if x["guacamole_connection_id"]
    }
    inventory = catalog.load_catalog_inventory(Path(proof["catalog_path"]))
    catalog.validate_catalog_bindings(
        inventory,
        expected_connection_ids=ids,
        declared_connection_ids=parsed.connection_ids,
    )
    if parsed.state == "ACTIVE":
        digest, identity = reader.loaded_catalog()
        if digest != proof["catalog_sha256"] or identity != proof["guacamole_identity"]:
            raise ReleaseError("REGISTRATION_SOURCE_CHANGED")


def revoke(output: Path):
    """Explicit fail-closed withdrawal, even if an external catalog is broken."""
    if output.exists() or output.is_symlink():
        raise ReleaseError("REGISTRATION_OUTPUT_EXISTS")
    output.mkdir(mode=0o700, parents=True)
    output.chmod(0o700)
    path = output / "config-values.json"
    atomic_write(
        path,
        canonical_bytes(
            {JSON_KEY: "", ENABLED_KEY: "false", PROOF_KEY: "", PROOF_SHA_KEY: ""}
        ),
        mode=0o600,
        replace=False,
    )
    return {
        "status": "PREPARED",
        "code": "REGISTRATION_SOURCE_REVOKED",
        "output_path": str(path),
    }


def verify_api_projection(root, project, values, source_commit, *, docker="docker"):
    """Verify actual native ENV/Secret isolation before completion/CAS."""
    from .config import RUNTIME_ROLE_NAMES

    if JSON_KEY not in values:
        return
    reader = DockerSourceReader(Path(root), project, docker=docker)
    for role in RUNTIME_ROLE_NAMES:
        if role == "proxmox-refresh-worker":
            # An original-OFF worker is deliberately created/stopped. Its
            # container remains covered by the controlled-worker native reader.
            continue
        row = reader.service(role)
        entries = row["Config"].get("Env") or []
        env = dict(x.split("=", 1) for x in entries if "=" in x)
        if role == "api":
            labels = row["Config"].get("Labels") or {}
            if (
                labels.get("com.docker.compose.project.working_dir") != str(root)
                or labels.get("org.opencontainers.image.revision") != source_commit
                or JSON_KEY not in env
                or env[JSON_KEY] != values[JSON_KEY]
                or env.get(ENABLED_KEY) != values.get(ENABLED_KEY, "false")
                or any(
                    "catalog" in x.get("Destination", "") for x in row.get("Mounts", [])
                )
            ):
                raise ReleaseError("REGISTRATION_API_PROJECTION_UNVERIFIED")
        elif JSON_KEY in env or ENABLED_KEY in env:
            raise ReleaseError("REGISTRATION_SOURCE_ROLE_VIOLATION")
        if PROOF_KEY in env or PROOF_SHA_KEY in env:
            raise ReleaseError("REGISTRATION_SOURCE_ROLE_VIOLATION")
