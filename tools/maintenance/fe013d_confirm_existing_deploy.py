#!/usr/bin/env python3
"""Confirm one existing FE-013D deploy; never repeat its Compose action.

Run with a root-owned Python interpreter: python -I -B this-file --approval FILE.
Business SDK/source remains f732. This separately reviewed controller owns only
the explicit original-operation confirmation ledger and the unissued tail.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from types import SimpleNamespace

BUSINESS = "f732339e0bbcedf7c830f131e57108f8722ae273"
SOURCE = "792fea5a256e25f75f02f9c5d9de1b2feef1e37f"
OPERATION = "ebaf1ca6-f195-4386-868d-0afe4b633c5f"
UP_CALL = "9e716dcb-9370-49bf-801a-0f6ca977992e"
CONTRACT = "FE-013D-RC2-EXISTING-DEPLOY-CONFIRM-v1"
ACTION = "confirm_existing_deploy"
HEADS = {"backend": ["20261019_0026"], "gateway": ["0003_fe01221_event_contract"]}
APPS = ("api", "frontend", "sync-worker", "revoke-worker", "proxmox-refresh-worker", "gateway", "gateway-worker", "guacamole")
DATA = ("app-mysql", "gateway-db", "guac-db", "guacd")
FIVE = ("source_verified", "images_verified", "schema_verified", "dependencies_verified", "healthy")
KEY = "APP_PROXMOX_BACKGROUND_REFRESH_ENABLED"
GATE = Path("/var/lib/remote-ops/proxmox-refresh-control/inflight.json")
MAX_BYTES = 8 * 1024 * 1024


class Refusal(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def require(value, code):
    if not value:
        raise Refusal(code)


def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def exact(value, keys, code="APPROVAL_SHAPE_INVALID"):
    require(isinstance(value, dict) and set(value) == set(keys), code)


def json_value(raw):
    def pairs(values):
        result = {}
        for key, value in values:
            require(key not in result, "JSON_DUPLICATE_KEY")
            result[key] = value
        return result
    try:
        return json.loads(raw, object_pairs_hook=pairs)
    except (ValueError, UnicodeError) as exc:
        raise Refusal("JSON_INVALID") from exc


def directory(path, *, private=False):
    path = Path(path)
    require(path.is_absolute() and path.resolve() == path, "DIRECTORY_IDENTITY_INVALID")
    for part in (path, *path.parents):
        item = part.lstat()
        require(stat.S_ISDIR(item.st_mode) and item.st_uid == 0 and not part.is_symlink(), "DIRECTORY_UNTRUSTED")
        require(not item.st_mode & 0o022 or bool(item.st_mode & stat.S_ISVTX), "DIRECTORY_WRITABLE")
    if private:
        require(stat.S_IMODE(path.stat().st_mode) == 0o700, "PRIVATE_DIRECTORY_MODE")
    return path


def identity(item):
    return tuple(getattr(item, name) for name in ("st_dev", "st_ino", "st_uid", "st_gid", "st_mode", "st_nlink", "st_size", "st_mtime_ns", "st_ctime_ns"))


def read(path, *, private=True):
    path = Path(path)
    directory(path.parent)
    require(path.resolve() == path and not path.is_symlink(), "FILE_PATH_INVALID")
    before = path.lstat()
    require(stat.S_ISREG(before.st_mode) and before.st_uid == 0 and before.st_nlink == 1, "FILE_IDENTITY_INVALID")
    require(not before.st_mode & (0o077 if private else 0o022), "FILE_MODE_INVALID")
    if private:
        require(stat.S_IMODE(before.st_mode) == 0o600, "PRIVATE_FILE_MODE_INVALID")
    require(before.st_size <= MAX_BYTES, "FILE_TOO_LARGE")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        require(identity(os.fstat(fd)) == identity(before), "FILE_CHANGED")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(MAX_BYTES + 1)
        require(identity(os.fstat(fd)) == identity(before) == identity(path.lstat()), "FILE_CHANGED")
    finally:
        os.close(fd)
    return raw


def ref(value, expected=None, *, private=True):
    exact(value, {"path", "sha256"}, "FILE_REFERENCE_INVALID")
    require(isinstance(value["sha256"], str) and re.fullmatch("[0-9a-f]{64}", value["sha256"]), "FILE_HASH_INVALID")
    path = Path(value["path"])
    if expected is not None:
        require(path == Path(expected), "FILE_REFERENCE_IDENTITY_MISMATCH")
    raw = read(path, private=private)
    require(digest(raw) == value["sha256"], "FILE_HASH_MISMATCH")
    return raw


def current_caller():
    return {"pid": os.getpid(), "pid_starttime": Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()[19], "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip()}


def ended(value):
    require(type(value.get("pid")) is int and value["pid"] > 0 and isinstance(value.get("pid_starttime"), str), "CALLER_IDENTITY_INVALID")
    require(value.get("boot_id") == current_caller()["boot_id"], "CALLER_BOOT_CHANGED")
    path = Path("/proc") / str(value["pid"]) / "stat"
    return not path.exists() or path.read_text().rsplit(")", 1)[1].split()[19] != value["pid_starttime"]


def git(root, *args):
    root = directory(root)
    binary = Path("/usr/bin/git").resolve()
    read(binary, private=False)
    directory(root / ".git")
    require(not (root / ".git/objects/info/alternates").exists(), "GIT_ALTERNATE_NOT_ALLOWED")
    env = {"PATH": "/usr/bin:/bin", "HOME": "/root", "LANG": "C.UTF-8", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0"}
    result = subprocess.run([str(binary), "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-C", str(root), *args], env=env, capture_output=True, timeout=30)
    require(result.returncode == 0, "GIT_PROOF_INVALID")
    return result.stdout


def verify_code(controller, sdk):
    exact(controller, {"root", "source_commit", "module_sha256"})
    exact(sdk, {"root", "source_commit"})
    require(sdk["source_commit"] == BUSINESS, "SDK_SOURCE_INVALID")
    root = directory(controller["root"])
    module = root / "tools/maintenance/fe013d_confirm_existing_deploy.py"
    require(Path(__file__).resolve() == module, "CONTROLLER_LOCATION_INVALID")
    require(re.fullmatch("[0-9a-f]{40}", controller["source_commit"] or ""), "CONTROLLER_SOURCE_INVALID")
    require(git(root, "rev-parse", "HEAD").decode().strip() == controller["source_commit"], "CONTROLLER_HEAD_CHANGED")
    raw = read(module, private=False)
    require(digest(raw) == controller["module_sha256"] and git(root, "show", controller["source_commit"] + ":tools/maintenance/fe013d_confirm_existing_deploy.py") == raw, "CONTROLLER_BYTES_CHANGED")
    require(not git(root, "status", "--porcelain", "--untracked-files=no"), "CONTROLLER_TREE_DIRTY")
    sdk_root = directory(sdk["root"])
    require(git(sdk_root, "rev-parse", BUSINESS + "^{commit}").decode().strip() == BUSINESS, "SDK_GIT_OBJECT_INVALID")
    rows = git(sdk_root, "ls-tree", "-rz", BUSINESS, "--", "tools/runtime_release", "backend/app/registration_source.py", "backend/app/catalog_inventory.py", "backend/app/onboarding_contract.py").split(b"\0")
    files = set()
    for row in rows:
        if not row:
            continue
        header, name = row.split(b"\t", 1)
        mode, kind, blob = header.decode().split()
        require(kind == "blob" and mode in {"100644", "100755"}, "SDK_ENTRY_INVALID")
        path = sdk_root / name.decode()
        body = read(path, private=False)
        require(hashlib.sha1(b"blob " + str(len(body)).encode() + b"\0" + body).hexdigest() == blob, "SDK_BYTES_CHANGED")
        require(path.stat().st_mode & 0o111 == int(mode, 8) & 0o111, "SDK_EXEC_CHANGED")
        files.add(path)
    package = sdk_root / "tools/runtime_release"
    require(files and not any(path.suffix in {".pyc", ".pyo", ".so", ".pyd"} or path.name == "__pycache__" for path in package.rglob("*")), "SDK_BYTECODE_OR_EXTENSION")
    require({path for path in package.rglob("*.py")} <= files, "SDK_EXTRA_CODE")
    return sdk_root


def load_sdk(root):
    package = Path(root) / "tools/runtime_release"
    for name, module in list(sys.modules.items()):
        if name == "runtime_release" or name.startswith("runtime_release.") or name.startswith("_remoteops_c2_"):
            file = getattr(module, "__file__", None)
            require(file is not None and Path(file).resolve().is_relative_to(Path(root)), "SDK_MODULE_ALREADY_UNTRUSTED")
    if "runtime_release" not in sys.modules:
        spec = importlib.util.spec_from_file_location("runtime_release", package / "__init__.py", submodule_search_locations=[str(package)])
        module = importlib.util.module_from_spec(spec)
        sys.modules["runtime_release"] = module
        spec.loader.exec_module(module)
    return SimpleNamespace(application=importlib.import_module("runtime_release.application"), operations=importlib.import_module("runtime_release.operations"), core=importlib.import_module("runtime_release.core"), config=importlib.import_module("runtime_release.config"), legacy=importlib.import_module("runtime_release.legacy"), owner=importlib.import_module("runtime_release.owner"))


APPROVAL_KEYS = {"version", "contract", "action", "operation_id", "controller", "sdk", "registry_root", "environment", "plan", "original_journal", "pointers", "source_env", "target_env", "target_compose", "catalog", "nine_baseline", "containers_baseline", "target_baseline", "materials", "disable_capture", "service", "job_root"}


def approval_file(path):
    require(os.name == "posix" and os.geteuid() == 0, "ROOT_REQUIRED")
    directory(Path(path).parent, private=True)
    raw = read(path)
    value = json_value(raw)
    exact(value, APPROVAL_KEYS)
    require(type(value["version"]) is int and value["version"] == 1 and value["contract"] == CONTRACT and value["action"] == ACTION and value["operation_id"] == OPERATION, "APPROVAL_SCOPE_INVALID")
    exact(value["pointers"], {"current", "active", "owner", "host"})
    exact(value["materials"], {"version", "manifest", "images", "jar"})
    exact(value["disable_capture"], {"intent", "outcome", "stdout", "stderr"})
    exact(value["service"], {"intent_sha256", "receipt_sha256", "env_sha256"})
    exact(value["controller"], {"root", "source_commit", "module_sha256"})
    exact(value["sdk"], {"root", "source_commit"})
    for field in (value["controller"]["root"], value["sdk"]["root"], value["registry_root"], value["job_root"]):
        require(isinstance(field, str) and Path(field).is_absolute(), "APPROVAL_PATH_INVALID")
    require(isinstance(value["environment"], str) and re.fullmatch("[A-Za-z0-9][A-Za-z0-9_-]{0,62}", value["environment"]), "APPROVAL_ENVIRONMENT_INVALID")
    require(isinstance(value["controller"]["source_commit"], str) and re.fullmatch("[0-9a-f]{40}", value["controller"]["source_commit"]), "CONTROLLER_SOURCE_INVALID")
    require(value["sdk"]["source_commit"] == BUSINESS, "SDK_SOURCE_INVALID")
    hashes = [value["controller"]["module_sha256"], *value["service"].values()]
    references = [value[key] for key in ("plan", "original_journal", "source_env", "target_env", "target_compose", "catalog", "nine_baseline", "containers_baseline", "target_baseline")]
    references += list(value["pointers"].values()) + list(value["materials"].values()) + list(value["disable_capture"].values())
    for item in references:
        exact(item, {"path", "sha256"}, "FILE_REFERENCE_INVALID")
        require(isinstance(item["path"], str) and Path(item["path"]).is_absolute(), "APPROVAL_PATH_INVALID")
        hashes.append(item["sha256"])
    require(all(isinstance(item, str) and re.fullmatch("[0-9a-f]{64}", item) for item in hashes), "APPROVAL_HASH_INVALID")
    return value, raw


def roles(rows, project):
    require(isinstance(rows, list), "CONTAINER_SNAPSHOT_INVALID")
    result = {}
    for row in rows:
        if (row.get("Config", {}).get("Labels") or {}).get("com.docker.compose.project") != project or row.get("State", {}).get("Running") is not True:
            continue
        role = row["Config"]["Labels"].get("com.docker.compose.service")
        require(role not in result, "DUPLICATE_RUNNING_ROLE")
        result[role] = row
    return result


class LiveFacts:
    """Fixed read-only Docker/backend queries; no request-supplied command."""
    def __init__(self, sdk, app, native, plan):
        self.sdk, self.app, self.native, self.plan = sdk, app, native, plan
        self.external = sdk.legacy.MigrationRuntime(native, plan, app.registry_root)

    def containers(self):
        reader = self.external.reader
        ids = reader.run(["docker", "ps", "-aq", "--no-trunc", "--filter", "label=com.docker.compose.project=" + self.plan.project]).decode().split()
        require(ids and all(re.fullmatch("[0-9a-f]{64}", value) for value in ids), "CONTAINER_ID_INVALID")
        return json_value(reader.run(["docker", "inspect", *ids]))

    def database(self):
        api = self.external._service("api")
        code = '''import json
from sqlalchemy import text
from app.cli import _control_session_factory
engine,sessions=_control_session_factory()
try:
 with sessions() as s:
  s.execute(text('SET TRANSACTION READ ONLY'))
  q={
   'head':'SELECT version_num FROM alembic_version',
   'slots':'SELECT COUNT(*) FROM workspace_lease_slots',
   'leases':"SELECT COUNT(*) FROM workspace_leases WHERE status IS NULL OR BINARY status NOT IN ('RELEASED','EXPIRED','FORCE_RELEASED')",
   'sessions':'SELECT COUNT(*) FROM remote_sessions WHERE disconnected_at IS NULL',
   'launches':"SELECT COUNT(*) FROM guacamole_launch_intents WHERE status IS NULL OR BINARY status NOT IN ('FAILED','EXPIRED')",
   'claims':"SELECT COUNT(*) FROM guacamole_launch_claims WHERE state IS NULL OR BINARY state IN ('COMMITTED','CONSUMED') OR (BINARY state='AUTHORIZED' AND (claim_expires_at IS NULL OR claim_expires_at>UTC_TIMESTAMP(6))) OR BINARY state NOT IN ('AUTHORIZED','COMMITTED','CONSUMED','CANCELLED')",
   'revokes':"SELECT COUNT(*) FROM guacamole_revoke_outbox WHERE status IS NULL OR BINARY status<>'SUCCEEDED'",
   'transfers':"SELECT COUNT(*) FROM file_transfer_records WHERE status IS NULL OR BINARY status NOT IN ('COMPLETED','FAILED','CANCELLED')",
   'transfer_outbox':"SELECT COUNT(*) FROM file_transfer_outbox WHERE status IS NULL OR BINARY status<>'DELIVERED'",
   'sync_pending':"SELECT COUNT(*) FROM sync_runs WHERE status IS NULL OR BINARY status NOT IN ('SUCCEEDED','PARTIAL','SOURCE_UNAVAILABLE','FAILED')",
   'onboarding_operations':'SELECT COUNT(*) FROM resource_onboarding_operations',
   'idle_fence':"SELECT COUNT(*) FROM guacamole_maintenance_fence WHERE scope='GLOBAL' AND holder_operation_id IS NULL AND phase='IDLE' AND generation=0"}
  counts={k:s.execute(text(v)).scalar_one() for k,v in q.items()}
  nine=[dict(row) for row in s.execute(text("SELECT HEX(id) AS id, HEX(pool_id) AS pool_id, HEX(dedicated_environment_id) AS dedicated_environment_id, proxmox_node, proxmox_vm_id, guacamole_connection_id, compatibility_key, status, registration_source_marker FROM workspace_instances ORDER BY id")).mappings()]
  s.rollback();print(json.dumps({'counts':counts,'nine':nine},sort_keys=True))
finally:engine.dispose()
'''
        return json_value(self.external.reader.run(["docker", "exec", api["Id"], "/usr/local/bin/remote-ops-runtime-env", "python", "-c", code], timeout=30))


class DeployControlObserver:
    """Deploy-bound status/env/worker/backend-drain/gate consumer.

    A healthy running worker with DB OFF is a valid pre-enable state. It is
    not relabeled STOPPED or DRAIN_CONFIRMED. The old disable receipt records
    the earlier source drain; current direct backend facts must be idle.
    """
    def __init__(self, sdk, app, native, plan, external=None, gate=GATE):
        self.sdk, self.app, self.native, self.plan = sdk, app, native, plan
        self.external = external or sdk.legacy.MigrationRuntime(native, plan, app.registry_root)
        self.gate = Path(gate)
        self.last = None

    def observe(self):
        p, external = self.plan, self.external
        require(p.kind == "deploy" and p.operation_id == OPERATION and p.source_commit == BUSINESS and Path(p.version_root) == self.native.root, "CONTROL_DEPLOY_SCOPE_INVALID")
        raw = read(Path(p.version_root) / ".env")
        enabled = self.sdk.config.parse_env(raw.decode(), schema=None, allow_unknown=True).get(KEY)
        require(enabled == "true", "CONTROL_ENV_INVALID")
        status = self.native._control("status", reason="STATUS")
        fence = status.fields.get("FENCE_STATE")
        require(status.status == "PASS" and status.code == "STATUS_OK" and status.fields.get("RESULT") == "PASS" and fence in {"CONFIRMED_TRUE", "CONFIRMED_FALSE"}, "CONTROL_STATUS_UNKNOWN")
        db_enabled = fence == "CONFIRMED_TRUE"
        api = external._service("api")
        ids = external._worker_ids()
        require(len(ids) == 1, "CONTROL_WORKER_ID_INVALID")
        worker = external._service("proxmox-refresh-worker")
        require(worker["Id"] == ids[0], "CONTROL_WORKER_ID_INVALID")
        worker_receipt = external._worker_receipt(worker, created=False)
        require(worker["Config"]["Labels"].get("org.opencontainers.image.revision") == BUSINESS and worker["Config"]["Labels"].get("com.docker.compose.project.working_dir") == p.version_root and worker["State"].get("OOMKilled") is False, "CONTROL_WORKER_SCOPE_INVALID")
        directory(self.gate.parent)
        require(not os.path.lexists(self.gate), "CONTROL_GATE_PRESENT")
        code = '''import json,sys
from app.cli import _control_session_factory
from app.proxmox.control import status,drain_snapshot
engine,sessions=_control_session_factory()
try:
 with sessions() as s:
  value=status(s).values
  drained=drain_snapshot(s,worker_container_id=sys.argv[1],worker_env_state='ENABLED')
  print(json.dumps({'control':value,'drain':drained},sort_keys=True))
finally:engine.dispose()
'''
        result = json_value(external.reader.run(["docker", "exec", api["Id"], "/usr/local/bin/remote-ops-runtime-env", "python", "-c", code, ids[0]], timeout=30))
        control = result.get("control", {})
        require(control.get("enabled") is db_enabled and control.get("schema_ok") is True and control.get("db_time_ok") is True, "CONTROL_BACKEND_MISMATCH")
        require(control.get("time_block") is False and control.get("circuit_active") is False, "CONTROL_BACKEND_BLOCKED")
        require(result.get("drain") == [fence, "BLOCKED" if db_enabled else "PENDING"], "CONTROL_DRAIN_UNKNOWN")
        inflight = any(control.get(key) is not False for key in ("owner_present", "claim_active", "pending_present"))
        require(not os.path.lexists(self.gate) and read(Path(p.version_root) / ".env") == raw, "CONTROL_READBACK_CHANGED")
        self.last = {"basis": "DEPLOY_STATUS_ENV_WORKER_BACKEND_DRAIN_GATE", "worker_receipt": worker_receipt, "control": control, "drain": result["drain"], "env_sha256": digest(raw), "observation": {"env_enabled": True, "db_enabled": db_enabled, "worker_state": "RUNNING", "admission": db_enabled, "inflight": inflight}}
        return self.sdk.owner.ControlObservation(**self.last["observation"])


class BoundAdapter:
    """A new adapter component, not a patch of any frozen SDK method."""
    def __init__(self, native, observer):
        self.native, self.observer = native, observer
        self.last = None

    def __getattr__(self, name):
        return getattr(self.native, name)

    def observe(self):
        self.last = self.observer.observe()
        return self.last

    def read_admission(self):
        return (self.last or self.observe()).admission

    def up(self, *args, **kwargs):
        raise Refusal("ORIGINAL_UP_MUST_NOT_REPEAT")

    def disable(self, *args, **kwargs):
        raise Refusal("ORIGINAL_DISABLE_MUST_NOT_REPEAT")


def verify_initial(a, sdk, app, j, plan):
    require(j.get("status") == "UNKNOWN" and j.get("phase") == "UNKNOWN" and j.get("detail") == "SERVICE_ACTION_UNKNOWN", "PARENT_NOT_EXPECTED_UNKNOWN")
    require(plan.kind == "deploy" and plan.operation_id == OPERATION and plan.source_commit == BUSINESS and tuple(plan.services) == APPS and tuple(plan.need_drain) == ("pve",) and j.get("admission_before") is True, "PLAN_SCOPE_INVALID")
    require(plan.metadata.get("profile") == "ordinary" and not plan.metadata.get("schema_transition") and not any("supersession" in key for key in plan.metadata), "PLAN_KIND_NOT_ALLOWED")
    require(plan.metadata.get("previous_source_commit") == SOURCE, "SOURCE_BINDING_INVALID")
    require(j.get("external_effects_confirmed") is False and j.get("effect_completed") is False and not j.get("active_published") and not j.get("observation_target"), "PARENT_ALREADY_ADVANCED")
    require(Path(j["high_lock_path"]) == app.engine.high_lock_path and app.registry_root / "journal" / (OPERATION + ".json") == Path(a["original_journal"]["path"]), "REGISTRY_LOCK_SCOPE_INVALID")
    require(json_value(ref(a["plan"]))["operation_plan"] == j["plan"], "PLAN_HASH_OR_BYTES_CHANGED")
    require(len(j.get("service_action_intents", [])) == len(j.get("service_action_receipts", [])) == 1, "ORIGINAL_UP_COUNT_INVALID")
    intent, receipt = j["service_action_intents"][0], j["service_action_receipts"][0]
    require(digest(canonical(intent)) == a["service"]["intent_sha256"] and digest(canonical(receipt)) == a["service"]["receipt_sha256"], "SERVICE_BINDING_CHANGED")
    require(intent["call_id"] == receipt["call_id"] == UP_CALL and receipt["exit"] == 1 and type(receipt["exit"]) is int and receipt["status"] == "UNKNOWN" and receipt["timeout"] is False and ended(receipt), "ORIGINAL_UP_NOT_KNOWN_ENDED")
    require(app.engine.service_receipt_projection(OPERATION).get("valid") is True, "UP_RAW_OR_CALLER_INVALID")
    expected = ["docker", "compose", "--project-name", plan.project, "--project-directory", plan.version_root, "--env-file", str(Path(plan.version_root) / ".env"), "-f", str(Path(plan.version_root) / "docker-compose.yml"), "up", "-d", "--wait", "--wait-timeout", "30", "--pull", "never", "--no-build", "--no-deps", *APPS]
    require(receipt["argv"] == intent["argv"] == expected, "ORIGINAL_UP_ARGV_INVALID")
    out, err = read(receipt["stdout_path"]), read(receipt["stderr_path"])
    require(not out and err.decode().splitlines()[-1] == "application not healthy after 30s", "ORIGINAL_ERROR_NOT_ALLOWED")
    require(digest(canonical(app.adapter._env())) == a["service"]["env_sha256"], "ORIGINAL_ENV_BINDING_UNAVAILABLE")
    capture = a["disable_capture"]
    ci, co = json_value(ref(capture["intent"])), json_value(ref(capture["outcome"]))
    stdout, stderr = ref(capture["stdout"]), ref(capture["stderr"])
    require(ci.get("action") == "disable" and ci.get("phase") == "MAINTENANCE" and ci.get("parent_journal") == a["original_journal"]["path"] and ci.get("plan_sha256") == digest(canonical(j["plan"])), "DISABLE_BINDING_INVALID")
    require(co.get("status") == "PASS" and co.get("exit") == 0 and co.get("timeout") is False and co.get("stdout_sha256") == digest(stdout) and co.get("stderr_sha256") == digest(stderr), "DISABLE_NOT_CONFIRMED")
    fields = co.get("fields", {})
    require(fields.get("CODE") == "DISABLE_DRAIN_CONFIRMED" and fields.get("DRAIN_STATE") == "CONFIRMED" and fields.get("FENCE_STATE") == "CONFIRMED_FALSE", "ORIGINAL_DRAIN_NOT_CONFIRMED")
    require((ci.get("host_runtime") or {}).get("sha256") == a["pointers"]["host"]["sha256"], "ORIGINAL_HOST_ENV_BINDING_CHANGED")


def native_captures(parent):
    root = parent.with_suffix("") / "native-control-captures"
    if not root.exists():
        return []
    directory(root, private=True)
    result = []
    for path in root.iterdir():
        directory(path, private=True)
        intent = json_value(read(path / "intent.json"))
        result.append((path, intent))
    return result


def sdk_target_owner(sdk, app, plan, owner_raw, *, effects_completed):
    """Recognize only the full ordinary SDK owner payload and its witness.

    The SDK publishes owned -> current -> effects. An owned-only write may
    precede current, but completed effects must already have target current.
    Never derive an authority hash from the potentially drifted current file.
    """
    env_raw = read(Path(plan.version_root) / ".env")
    require(sdk.config.parse_env(env_raw.decode(), schema=None, allow_unknown=True).get(KEY) == "true", "OWNER_TARGET_ENV_INVALID")
    expected = {"key": KEY, "value": True, "raw_hex": env_raw.hex(), "raw_sha256": digest(env_raw),
                "version_root": plan.version_root, "source_commit": plan.source_commit,
                "config_revision": plan.target_revision, "trusted": True, "completed": True,
                "producer": "config_apply", "accepted": True, "owner_uid": 0, "operation_id": plan.operation_id}
    owned_path = app.registry_root / "owner" / ("owned-" + plan.operation_id + ".json")
    exists = os.path.lexists(owned_path)
    owned_raw = read(owned_path) if exists else None
    if exists:
        # Exact SDK canonical bytes also enforce full shape and strict bools,
        # including rejecting 1 in place of True or an extra/missing field.
        require(owned_raw == sdk.core.canonical_bytes(expected), "OWNER_OWNED_PAYLOAD_MISMATCH")
    require(not effects_completed or exists, "OWNER_OWNED_WITNESS_REQUIRED")
    own = exists and owner_raw == owned_raw
    require(not effects_completed or own, "OWNER_CURRENT_DRIFT")
    return own


def validate_live(a, sdk, app, plan, facts, *, ledger=None, parent_context=None):
    require(read(a["target_env"]["path"]) == ref(a["target_env"], Path(plan.version_root) / ".env"), "TARGET_ENV_CHANGED")
    require(digest(ref(a["target_env"])) == plan.metadata["target_env_sha256"] and digest(ref(a["target_compose"], Path(plan.version_root) / "docker-compose.yml")) == plan.metadata["target_compose_sha256"], "TARGET_PLAN_FILES_CHANGED")
    root = Path(plan.version_root)
    version = json_value(ref(a["materials"]["version"], root / "VERSION.json", private=False))
    ref(a["materials"]["manifest"], root / "MANIFEST-SHA256.txt", private=False)
    require(version.get("source_commit") == BUSINESS and {row["service"]: row["heads"] for row in version["required_db_schemas"]} == HEADS, "MATERIAL_SOURCE_SCHEMA_INVALID")
    images = json_value(ref(a["materials"]["images"], root / version["image_manifest"]["path"], private=False))
    require(len(images) == 8 and all(row["source_commit"] == BUSINESS for row in images), "IMAGE_MANIFEST_SCOPE_INVALID")
    require(digest(ref(a["materials"]["jar"], root / version["jar"]["path"], private=False)) == version["jar"]["sha256"], "JAR_BINDING_INVALID")
    baseline = json_value(ref(a["containers_baseline"]))
    approved_target = roles(json_value(ref(a["target_baseline"])), plan.project)
    live = facts.containers()
    old, new = roles(baseline, plan.project), roles(live, plan.project)
    require(set(old) == set(new) == set(approved_target) == set(APPS + DATA), "RUNNING_ROLE_SET_CHANGED")
    image_ids = {row["image_id"] for row in images}
    for role in APPS:
        row = new[role]
        require(row["Id"] == approved_target[role]["Id"] and row["Image"] == approved_target[role]["Image"], "TARGET_ID_CHANGED")
        require(re.fullmatch("[0-9a-f]{64}", row["Id"]) and row["Image"] in image_ids and row["Config"]["Labels"].get("com.docker.compose.project.working_dir") == plan.version_root, "TARGET_ID_ROOT_OR_IMAGE_CHANGED")
        if role != "guacamole":
            require(row["Config"]["Labels"].get("org.opencontainers.image.revision") == BUSINESS, "TARGET_SOURCE_CHANGED")
    ordered = lambda rows: sorted(canonical(row) for row in rows)
    for role in DATA:
        require(old[role]["Id"] == new[role]["Id"] and old[role]["Created"] == new[role]["Created"] and ordered(old[role]["Mounts"]) == ordered(new[role]["Mounts"]), "RETAINED_DATA_CHANGED")
    db = facts.database()
    counts = db["counts"]
    exact(counts, {"head", "idle_fence", "slots", "leases", "sessions", "launches", "claims", "revokes", "transfers", "transfer_outbox", "sync_pending", "onboarding_operations"}, "ACTIVITY_SNAPSHOT_INCOMPLETE")
    require(counts.get("head") == HEADS["backend"][0] and counts.get("idle_fence") == 1 and type(counts["idle_fence"]) is int, "DATABASE_HEAD_OR_FENCE_INVALID")
    require(all(type(value) is int and value == 0 for key, value in counts.items() if key not in {"head", "idle_fence"}), "BUSINESS_ACTIVITY_PRESENT")
    require(len(db["nine"]) == 9 and db["nine"] == json_value(ref(a["nine_baseline"])), "NINE_BINDINGS_CHANGED")
    target_revision = app.store.read_revision(plan.target_revision)
    catalog_path = Path(target_revision.values["GUACAMOLE_CONNECTION_CATALOG_HOST_PATH"])
    if not catalog_path.is_absolute():
        catalog_path = root / catalog_path
    ref(a["catalog"], catalog_path)
    base_revision = app.store.read_revision(plan.base_revision)
    source_projection = base_revision.values.get("APP_REGISTRATION_SOURCE_JSON")
    target_projection = target_revision.values.get("APP_REGISTRATION_SOURCE_JSON")
    if source_projection or target_projection:
        source_projection, target_projection = json_value(source_projection), json_value(target_projection)
        require(source_projection.get("state") == target_projection.get("state") == "STAGED" and source_projection.get("declarations") == target_projection.get("declarations"), "DECLARATIONS_CHANGED")
    c2_config = importlib.import_module("runtime_release.c2_config")
    c2_config.validate_proof(target_revision.values, environment=plan.environment, version_root=root,
                             source_commit=BUSINESS, live=True, runtime_root=root,
                             pve_host_mapping=target_revision.pve_host_mapping)
    importlib.import_module("runtime_release.c2_producer").verify_api_projection(root, plan.project, target_revision.values, BUSINESS)
    jobs = directory(a["job_root"], private=True)
    require(not [path for path in jobs.iterdir() if path.name not in {"hmac.key", "worker.lock"}], "ROOT_JOB_PRESENT")
    app.engine._assert_no_pending_except({OPERATION})
    current = app.store.current()
    require(current is not None and current.revision in ({plan.base_revision, plan.target_revision} if ledger and ledger.get("current_intent") else {plan.base_revision}), "CURRENT_EXTERNAL_DRIFT")
    active = json_value(read(app.store.active_selection_path))
    owner_path = app.registry_root / "owner/current.json"
    owner_raw = read(owner_path)
    # Validate any immutable witness before the first parent/current rewrite,
    # even when current still points to the explicitly approved base owner.
    own_owner = sdk_target_owner(sdk, app, plan, owner_raw,
                                 effects_completed=bool((parent_context or {}).get("effect_completed")))
    expected_active = {"environment_ref": plan.environment, "project": plan.project, "version_root": plan.version_root, "source_commit": BUSINESS, "config_revision_at_selection": plan.target_revision, "previous_version_root": plan.metadata.get("previous_version_root"), "operation_id": OPERATION}
    own_active = active == expected_active
    if not ledger:
        ref(a["pointers"]["current"], app.store.pointer_path)
    if current.revision == plan.target_revision:
        require(ledger and ledger.get("enable_confirmed") and ledger.get("effects_intent") and own_owner and own_active, "CURRENT_TARGET_NOT_OWNED")
    if not (ledger and ledger.get("active_intent") and own_active):
        ref(a["pointers"]["active"], app.store.active_selection_path)
    if not (ledger and ledger.get("effects_intent") and own_owner):
        require(digest(owner_raw) == a["pointers"]["owner"]["sha256"], "OWNER_CURRENT_DRIFT")
        ref(a["pointers"]["owner"], owner_path)
    ref(a["pointers"]["host"], app.registry_root / "host-runtime.json")
    require(json_value(read(app.store.revisions / (plan.base_revision + ".json")))["source"]["source_commit"] == SOURCE, "BASE_SOURCE_CHANGED")
    ref(a["source_env"], Path(plan.metadata["previous_version_root"]) / ".env")
    native = app._target_adapter(plan)
    after = native.validate_deployment(plan, "after")
    require(after.status == "PASS" and all(after.fields.get(key) is True for key in FIVE), "TARGET_AFTER_NOT_VERIFIED")
    return native, after, {"four_data_equal": True, "nine_bindings_equal": True, "counts": counts, "target_ids": {role: new[role]["Id"] for role in APPS}, "after": {"status": after.status, "code": after.code, "fields": after.fields}}


def write_new(path, raw):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def run(a, approval_raw, sdk, app, facts_factory=LiveFacts, observer_factory=DeployControlObserver):
    """Private entry shared by the CLI and explicit synthetic external fixtures."""
    require(os.name == "posix" and os.geteuid() == 0, "ROOT_REQUIRED")
    app._ensure_runtime()
    parent = Path(a["original_journal"]["path"])
    state_root = parent.with_suffix("") / "fe013d-confirm-v1"
    state_path = state_root / "state.json"
    with app.engine._operation_lock() as high:
        high.assert_valid()
        ledger = json_value(read(state_path)) if state_path.exists() else None
        if ledger:
            require(ledger["approval_sha256"] == digest(approval_raw) and ledger["controller"] == a["controller"] and ledger["operation_id"] == OPERATION, "CONFIRMATION_AUTHORITY_CHANGED")
            require(digest(read(state_root / "original-unknown.json")) == a["original_journal"]["sha256"], "ORIGINAL_COPY_CHANGED")
            if ledger.get("completed") is True:
                require(digest(read(parent)) == ledger.get("completed_parent_sha256") and digest(canonical(ledger["result"])) == ledger.get("completed_result_sha256"), "COMPLETED_RECEIPT_CHANGED")
                return ledger["result"]
            if ledger.get("caller") != current_caller():
                require(ended(ledger["caller"]), "CONFIRMATION_CALLER_STILL_LIVE")
        raw = read(parent)
        j = json_value(raw)
        plan = sdk.operations.OperationPlan.from_value(j["plan"])
        require(plan.operation_id == OPERATION and plan.source_commit == BUSINESS and plan.kind == "deploy", "PARENT_SCOPE_CHANGED")
        if not ledger:
            require(digest(raw) == a["original_journal"]["sha256"], "ORIGINAL_JOURNAL_CHANGED")
            verify_initial(a, sdk, app, j, plan)
        else:
            original = json_value(read(state_root / "original-unknown.json"))
            require(j["plan"] == original["plan"] and j["service_action_intents"] == original["service_action_intents"] and j["service_action_receipts"] == original["service_action_receipts"], "ORIGINAL_EFFECT_RECORD_CHANGED")
            require(j.get("fe013d_confirmation") == {"contract": CONTRACT, "approval_sha256": digest(approval_raw), "controller_source": a["controller"]["source_commit"]} or digest(raw) == a["original_journal"]["sha256"], "PARENT_ADVANCE_NOT_OWNED")
            mutable = {"status", "phase", "detail", "activation_receipt", "observation_target", "active_published", "external_effects_confirmed", "effect_completed", "effect_receipt", "fe013d_confirmation"}
            require({key: value for key, value in j.items() if key not in mutable} == {key: value for key, value in original.items() if key not in mutable}, "PARENT_PROTECTED_FIELDS_CHANGED")
            require(not j.get("active_published") or ledger.get("active_intent"), "ACTIVE_ADVANCE_NOT_OWNED")
            require(not j.get("external_effects_confirmed") or ledger.get("enable_confirmed") and ledger.get("effects_intent"), "EFFECT_ADVANCE_NOT_OWNED")
            require(not j.get("effect_completed") or ledger.get("effects_intent"), "EFFECT_ADVANCE_NOT_OWNED")
        require(app.engine.service_receipt_projection(OPERATION).get("valid") is True, "UP_RAW_OR_CALLER_INVALID")
        native = app._target_adapter(plan)
        facts = facts_factory(sdk, app, native, plan)
        native, after, evidence = validate_live(a, sdk, app, plan, facts, ledger=ledger, parent_context=j)
        controls = native_captures(parent)
        enable_paths = [path for path, intent in controls if intent.get("action") == "enable"]
        require(len([1 for _, intent in controls if intent.get("action") == "disable"]) == 1, "DISABLE_HISTORY_CHANGED")
        if not ledger or not ledger.get("enable_intent"):
            require(not enable_paths, "ENABLE_ALREADY_ISSUED")
        else:
            require(len(enable_paths) <= 1 and all(path.name == ledger["enable_capture_id"] for path in enable_paths), "ENABLE_IDENTITY_CHANGED")
        observer = observer_factory(sdk, app, native, plan)
        observed = observer.observe()
        if not ledger or not ledger.get("enable_intent"):
            require(observed.db_enabled is False and observed.admission is False and observed.inflight is False, "PRE_ENABLE_STATE_NOT_IDLE_OFF")
        if not ledger:
            if state_root.exists():
                directory(state_root, private=True)
                require({path.name for path in state_root.iterdir()} <= {"original-unknown.json", "approval.json"}, "UNCLAIMED_STATE_DIRECTORY")
            else:
                state_root.mkdir(mode=0o700)
            for name, data in (("original-unknown.json", raw), ("approval.json", approval_raw)):
                path = state_root / name
                if path.exists():
                    require(read(path) == data, "UNCLAIMED_ORIGINAL_COPY_CHANGED")
                else:
                    write_new(path, data)
            ledger = {"version": 1, "operation_id": OPERATION, "controller": a["controller"], "approval_sha256": digest(approval_raw), "original_journal_sha256": digest(raw), "caller": current_caller(), "original_up_status": "UNKNOWN", "original_up_exit": 1, "evidence": evidence}
        def persist():
            sdk.core.atomic_write(state_path, canonical(ledger), mode=0o600)
        ledger["caller"] = current_caller()
        persist()
        # Program-controlled transition from original UNKNOWN, backed by the
        # immutable original copy and separate physical confirmation above.
        j["fe013d_confirmation"] = {"contract": CONTRACT, "approval_sha256": digest(approval_raw), "controller_source": a["controller"]["source_commit"]}
        j["activation_receipt"] = dict(after.fields)
        j["status"] = "IN_PROGRESS"
        j["phase"] = "SERVICES_SWITCHED"
        j["detail"] = "TARGET_EFFECT_CONFIRMED_ORIGINAL_UP_UNKNOWN"
        app.engine._write_journal(j)
        app.engine._bind_target(j)
        bound = BoundAdapter(app.engine.adapter, observer)
        app.engine.adapter = bound
        if not j.get("active_published"):
            ledger["active_intent"] = True
            persist()
            app.engine._publish_active(j)
        require(j.get("active_published") is True, "ACTIVE_PUBLICATION_PENDING")
        j["phase"] = "ACTIVE_SELECTED"
        app.engine._write_journal(j)
        ledger["active_result"] = digest(read(app.store.active_selection_path))
        persist()
        if not ledger.get("enable_intent"):
            ledger["enable_intent"] = True
            ledger["enable_capture_id"] = str(__import__("uuid").uuid4())
            persist()
            bound.native.native_capture_id = ledger["enable_capture_id"]
            result = app.engine._control_call("enable", high, parent)
            ledger["enable_return"] = {"status": result.status, "code": result.code, "fields": result.fields}
            persist()
        capture = parent.with_suffix("") / "native-control-captures" / ledger["enable_capture_id"]
        require(capture.is_dir() and (capture / "outcome.json").is_file(), "ENABLE_CONFIRMATION_REQUIRED_NO_REISSUE")
        intent = json_value(read(capture / "intent.json"))
        outcome = json_value(read(capture / "outcome.json"))
        require(intent.get("action") == "enable" and intent.get("parent_journal") == str(parent) and intent.get("plan_sha256") == digest(canonical(j["plan"])) and intent.get("root") == plan.version_root and intent.get("source_commit") == BUSINESS and intent.get("phase") == "ACTIVE_SELECTED", "ENABLE_CAPTURE_SCOPE_INVALID")
        require(outcome.get("status") == "PASS" and outcome.get("exit") == 0 and outcome.get("timeout") is False, "ENABLE_UNKNOWN_CONFIRM_ONLY")
        require(outcome.get("fields", {}).get("CODE") == "ENABLE_CONFIRMED" and outcome["fields"].get("FENCE_STATE") == "CONFIRMED_TRUE", "ENABLE_RESULT_NOT_ATTESTED")
        for stream in ("stdout", "stderr"):
            require(digest(read(capture / (stream + ".private"))) == outcome[stream + "_sha256"], "ENABLE_RAW_CHANGED")
        observed = observer.observe()
        require(observed.env_enabled is True and observed.db_enabled is True and observed.admission is True and observed.inflight is False and observed.worker_state == "RUNNING", "ON_NOT_VERIFIED_NO_REISSUE")
        ledger["enable_confirmed"] = True
        ledger["on_evidence"] = observer.last
        ledger["effects_intent"] = True
        persist()
        j["phase"] = "FEATURES_RESTORED"
        j["external_effects_confirmed"] = True
        app.engine._write_journal(j)
        require(app.engine._complete_effects(j, plan), "EFFECTS_METADATA_PENDING")
        ledger["current_intent"] = True
        persist()
        app.engine._publish_revision(j, allow_retry=True)
        require(j.get("status") == "COMPLETE", "CURRENT_METADATA_PENDING")
        result = {"status": "CONFIRMED_COMPLETE", "operation_id": OPERATION, "business_source": BUSINESS, "controller_source": a["controller"]["source_commit"], "original_up_status": "UNKNOWN", "original_up_exit": 1, "original_up_replayed": False, "enable_count": 1, "original_unknown_sha256": a["original_journal"]["sha256"]}
        ledger["completed"] = True
        ledger["result"] = result
        ledger["completed_parent_sha256"] = digest(read(parent))
        ledger["completed_result_sha256"] = digest(canonical(result))
        persist()
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--approval", required=True)
    args = parser.parse_args(argv)
    try:
        require(sys.flags.isolated and sys.dont_write_bytecode, "ISOLATED_PYTHON_REQUIRED")
        a, raw = approval_file(Path(args.approval))
        sdk_root = verify_code(a["controller"], a["sdk"])
        sdk = load_sdk(sdk_root)
        app = sdk.application.RuntimeApplication(Path(a["registry_root"]), a["environment"], Path(json_value(ref(a["plan"]))["operation_plan"]["version_root"]))
        result = run(a, raw, sdk, app)
        print(json.dumps(result, sort_keys=True))
        return 0
    except Refusal as exc:
        print(json.dumps({"status": "REFUSED_OR_CONFIRMATION_REQUIRED", "code": exc.code, "operation_id": OPERATION}))
        return 2
    except Exception as exc:
        print(json.dumps({"status": "NEEDS_ATTENTION", "code": "CONTROLLER_INTERNAL_ERROR", "error_type": type(exc).__name__, "operation_id": OPERATION}))
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
