"""One ordinary OFF deployment step and its explicitly approved missing-step repair.

Business material, the original native actions, and controller code have separate
identities. Neither a healthy target nor UNKNOWN authorizes an action replay.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from dataclasses import replace
from pathlib import Path

from .core import ReleaseError, atomic_write, canonical_bytes, read_ordinary, sha256
from .legacy import (
    MigrationRuntime,
    bind_physical_networks,
    container_identity,
    stopped_state,
)

WORKER = "proxmox-refresh-worker"
DATA = {"app-mysql", "gateway-db", "guac-db", "guacd"}
CONTRACT = "ORDINARY_OFF_WORKER_MISSING_STEP_V1"
FIVE = (
    "source_verified",
    "images_verified",
    "schema_verified",
    "dependencies_verified",
    "healthy",
)


def require(ok, code="OFF_WORKER_SCOPE_INVALID"):
    if not ok:
        raise ReleaseError(code)


def needs_stage(plan):
    return (
        plan.kind == "deploy"
        and plan.metadata.get("profile") == "ordinary"
        and not plan.metadata.get("schema_transition")
        and bool(plan.base_revision)
        and (
            plan.metadata.get("previous_version_root") != plan.version_root
            or plan.metadata.get("previous_source_commit") != plan.source_commit
        )
    )


# An optional branch of the existing gated service runner, not another CLI or
# action dispatcher. A completed native receipt survives loss of the parent.
NATIVE_GATE = r"""
import os,sys,json,subprocess,time,hashlib
from pathlib import Path
fd=int(sys.argv[1]);folder=Path(sys.argv[2]);argv=sys.argv[3:]
token=os.read(fd,1);os.close(fd)
if not token:raise SystemExit(125)
raw=(folder/'intent.json').read_bytes();intent=json.loads(raw)
start=Path('/proc/self/stat').read_text().rsplit(')',1)[1].split()[19]
assert intent['pid']==os.getpid() and intent['pid_starttime']==start and intent['argv']==argv
assert intent['boot_id']==Path('/proc/sys/kernel/random/boot_id').read_text().strip()
fds=[os.open(folder/n,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600) for n in ('stdout.bin','stderr.bin')]
try:
 child=subprocess.Popen(argv,stdin=subprocess.DEVNULL,stdout=fds[0],stderr=fds[1])
 code=child.wait(timeout=210)
except subprocess.TimeoutExpired:
 child.kill();child.wait();code=None
finally:
 for n in fds:os.fsync(n);os.close(n)
streams={n:(folder/n).read_bytes() for n in ('stdout.bin','stderr.bin')}
assert all(len(b)<=8*1024*1024 for b in streams.values())
result={**intent,'intent_sha256':hashlib.sha256(raw).hexdigest(),'exit':code,'timeout':code is None,
 'status':'PASS' if code==0 else 'UNKNOWN','completed_monotonic_ns':time.monotonic_ns(),
 'streams':{n:{'bytes':len(b),'sha256':hashlib.sha256(b).hexdigest()} for n,b in streams.items()}}
payload=(json.dumps(result,sort_keys=True,separators=(',',':'))+'\n').encode()
f=os.open(folder/'result.tmp',os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
with os.fdopen(f,'wb') as stream:stream.write(payload);stream.flush();os.fsync(stream.fileno())
assert not (folder/'result.json').exists()
os.rename(folder/'result.tmp',folder/'result.json')
f=os.open(folder,os.O_RDONLY|os.O_DIRECTORY);os.fsync(f);os.close(f)
sys.stdout.buffer.write(streams['stdout.bin']);sys.stderr.buffer.write(streams['stderr.bin'])
raise SystemExit(code if code is not None and code>=0 else 124)
"""


IDLE_READ = """import json,sys
from sqlalchemy import text
from app.cli import _control_session_factory
from app.proxmox.control import status,drain_snapshot
from app.workspaces.onboarding import _activity_reason
engine,sessions=_control_session_factory()
try:
 with sessions() as s:
  s.execute(text('SET TRANSACTION READ ONLY'))
  control=status(s).values
  result={'control':control,'drain':drain_snapshot(s,worker_container_id=sys.argv[1],worker_env_state='STOPPED'),
   'activity':_activity_reason(s),
   'reserved':s.execute(text('SELECT COUNT(*) FROM resource_onboarding_operations WHERE active_reservation=1')).scalar_one(),
   'fence':[dict(x) for x in s.execute(text("SELECT holder_operation_id IS NOT NULL AS held,phase,generation FROM guacamole_maintenance_fence WHERE scope='GLOBAL'")).mappings()],
   'bindings':[list(x) for x in s.execute(text('SELECT HEX(id),HEX(pool_id),HEX(dedicated_environment_id),proxmox_node,proxmox_vm_id,guacamole_connection_id FROM workspace_instances ORDER BY id'))],
   'leases':[list(x) for x in s.execute(text('SELECT HEX(id),status,HEX(workspace_instance_id),release_binding_fingerprint FROM workspace_leases ORDER BY id'))]}
  s.rollback();print(json.dumps(result,sort_keys=True))
finally:engine.dispose()
"""


def identity(runtime, row):
    row = bind_physical_networks(runtime.reader, row)
    return {
        **container_identity(row),
        "created": row["Created"],
        "host_config_sha256": sha256(canonical_bytes(row.get("HostConfig", {}))),
    }


def same_mounts(before, after, source, target):
    """Only declared readonly version-material binds may follow the new root."""
    old = {m["target"]: m for m in before}
    new = {m["target"]: m for m in after}
    require(old.keys() == new.keys(), "OFF_WORKER_MOUNTS_CHANGED")
    for key, value in old.items():
        other = new[key]
        if value == other:
            continue
        require(
            value["type"] == other["type"] == "bind"
            and value["rw"] is other["rw"] is False,
            "OFF_WORKER_MOUNTS_CHANGED",
        )
        relative = Path(value["source"]).relative_to(source)
        require(Path(other["source"]) == target / relative, "OFF_WORKER_MOUNTS_CHANGED")
        for root in (source, target):
            manifest = dict(
                line.split("  ", 1)[::-1]
                for line in read_ordinary(root / "MANIFEST-SHA256.txt")
                .decode()
                .splitlines()
            )
            require(
                manifest.get(relative.as_posix())
                == sha256(read_ordinary(root / relative)),
                "OFF_WORKER_MATERIAL_BIND_INVALID",
            )


class OffWorkerRuntime:
    def __init__(self, app, plan):
        require(
            needs_stage(plan)
            and set(plan.need_drain) == {"pve"}
            and plan.final_state == "preserve"
            and not DATA & set(plan.services)
        )
        self.app, self.plan = app, plan
        self.base = app.store.read_revision(plan.base_revision)
        require(
            self.base.source.version_root == plan.metadata["previous_version_root"]
            and self.base.source.source_commit
            == plan.metadata["previous_source_commit"]
        )

        target = app.store.read_revision(plan.target_revision)
        schemas = []
        for revision in (self.base, target):
            record = json.loads(
                read_ordinary(Path(revision.source.version_root) / "VERSION.json")
            )
            require(
                record["source_commit"] == revision.source.source_commit,
                "OFF_WORKER_MATERIAL_CHANGED",
            )
            schemas.append(
                {x["service"]: x["heads"] for x in record["required_db_schemas"]}
            )
        require(schemas[0] == schemas[1], "OFF_WORKER_SCHEMA_TRANSITION_FORBIDDEN")

    def view(self, source=False):
        p = self.plan
        if source:
            # A read-only source view; no alternate plan is published/dispatched.
            p = replace(
                p,
                version_root=self.base.source.version_root,
                source_commit=self.base.source.source_commit,
                target_revision=self.base.revision,
            )
        adapter, project = self.app._build_adapter(Path(p.version_root))
        require(project == p.project)
        return MigrationRuntime(adapter, p, self.app.registry_root)

    def raw_worker(self, runtime):
        ids = runtime._worker_ids()
        require(len(ids) == 1, "OFF_WORKER_IDENTITY_INVALID")
        return runtime._row(ids[0])

    def idle(self, runtime, worker):
        gate = Path("/var/lib/remote-ops/proxmox-refresh-control/inflight.json")
        from .application import _trusted_directory

        for parent in (gate.parent.parent, gate.parent):
            _trusted_directory(parent)
        require(not os.path.lexists(gate), "OFF_WORKER_INFLIGHT")
        api = runtime._service("api")
        raw = runtime.reader.run(
            [
                "docker",
                "exec",
                api["Id"],
                "/usr/local/bin/remote-ops-runtime-env",
                "python",
                "-c",
                IDLE_READ,
                worker["Id"],
            ],
            timeout=30,
        )
        facts = json.loads(raw)
        control = facts["control"]
        require(
            control.get("enabled") is False
            and control.get("schema_ok") is True
            and control.get("db_time_ok") is True
            and all(
                control.get(k) is False
                for k in (
                    "time_block",
                    "circuit_active",
                    "owner_present",
                    "claim_active",
                    "pending_present",
                )
            )
            and facts["drain"] == ["CONFIRMED_FALSE", "CONFIRMED"]
            and facts["activity"] is None
            and facts["reserved"] == 0
            and len(facts["fence"]) == 1
            and facts["fence"][0]["held"] == 0
            and facts["fence"][0]["phase"] == "IDLE"
            and type(facts["fence"][0]["generation"]) is int
            and facts["fence"][0]["generation"] >= 0,
            "OFF_WORKER_NOT_IDLE",
        )
        require(not os.path.lexists(gate), "OFF_WORKER_INFLIGHT")
        return {"bindings": facts["bindings"], "leases": facts["leases"]}

    def data(self, runtime):
        # Retained DATA can have an older creation root; bind their exact native
        # identities instead of retrospectively imposing target creation labels.
        result = {}
        for role in sorted(DATA):
            ids = (
                runtime.reader.run(
                    [
                        "docker",
                        "ps",
                        "-aq",
                        "--no-trunc",
                        "--filter",
                        "label=com.docker.compose.project=" + self.plan.project,
                        "--filter",
                        "label=com.docker.compose.service=" + role,
                    ]
                )
                .decode()
                .splitlines()
            )
            require(len(ids) == 1, "OFF_WORKER_DATA_CHANGED")
            row = runtime._row(ids[0])
            state = row["State"]
            require(
                state["Running"] is True
                and state["Pid"] > 0
                and (
                    role == "guacd"
                    or state.get("Health", {}).get("Status") == "healthy"
                ),
                "OFF_WORKER_DATA_CHANGED",
            )
            result[role] = identity(runtime, row)
        return result

    def snapshot(self, low):
        low.assert_valid()
        require(
            self.app.store.current().revision == self.plan.base_revision,
            "OFF_WORKER_BASE_CHANGED",
        )
        runtime = self.view(source=True)
        worker = runtime.config_worker_snapshot(low)[
            "object"
        ]  # strict existing stopped source reader
        row = self.raw_worker(runtime)
        require(
            worker["id"] == row["Id"] and stopped_state(row), "OFF_WORKER_NOT_STOPPED"
        )
        return {
            "worker": identity(runtime, row),
            "data": self.data(runtime),
            "db": self.idle(runtime, row),
        }

    def repair_snapshot(self, rows, bindings, low):
        """The approved before-image authorizes only the retained old worker."""
        low.assert_valid()
        source = self.view(source=True)
        source.config_worker_snapshot(low)
        target = self.view()
        worker = self.raw_worker(source)
        by_role = {}
        for row in rows:
            labels = row["Config"]["Labels"]
            if labels.get("com.docker.compose.project") == self.plan.project:
                role = labels.get("com.docker.compose.service")
                require(role not in by_role, "OFF_WORKER_BEFORE_CHANGED")
                by_role[role] = row
        require(
            identity(source, worker) == identity(source, by_role[WORKER])
            and stopped_state(worker),
            "OFF_WORKER_BEFORE_CHANGED",
        )
        data = self.data(target)
        require(
            data == {r: identity(target, by_role[r]) for r in sorted(DATA)},
            "OFF_WORKER_DATA_CHANGED",
        )
        db = self.idle(target, worker)
        require(
            db["bindings"] == bindings["binding_rows"], "OFF_WORKER_BINDINGS_CHANGED"
        )
        old_leases = bindings["history"]["leases"]
        leases = {r[0]: r for r in db["leases"]}
        require(
            all(leases.get(r[0]) == r for r in old_leases), "OFF_WORKER_HISTORY_CHANGED"
        )
        return {"worker": identity(source, worker), "data": data, "db": db}

    def argv(self, adapter):
        root = Path(self.plan.version_root)
        return [
            adapter.docker,
            "compose",
            "--project-name",
            self.plan.project,
            "--project-directory",
            str(root),
            "--env-file",
            str(root / ".env"),
            "-f",
            str(root / "docker-compose.yml"),
            "up",
            "--no-start",
            "--force-recreate",
            "--no-deps",
            "--no-build",
            "--pull",
            "never",
            WORKER,
        ]

    def staged(self, before, runtime, low):
        low.assert_valid()
        row = runtime._service(WORKER)  # strict target rendered/image/creation identity
        receipt = runtime._worker_receipt(row, created=True)
        require(
            row["Id"] != before["worker"]["id"]
            and not runtime.reader.run(
                [
                    "docker",
                    "ps",
                    "-aq",
                    "--no-trunc",
                    "--filter",
                    "id=" + before["worker"]["id"],
                ]
            ).strip(),
            "OFF_WORKER_OLD_OBJECT_REMAINS",
        )
        same_mounts(
            before["worker"]["mounts"],
            receipt["object"]["mounts"],
            Path(self.base.source.version_root),
            Path(self.plan.version_root),
        )
        require(
            receipt["physical_networks"]
            == {k: v["id"] for k, v in before["worker"]["networks"].items()}
            and self.data(runtime) == before["data"]
            and self.target_services(runtime) == before["target_services"]
            and self.idle(runtime, row) == before["db"],
            "OFF_WORKER_RETAINED_STATE_CHANGED",
        )
        return receipt

    def target_services(self, runtime):
        return {
            role: identity(runtime, runtime._service(role))
            for role in self.plan.services
            if role != WORKER
        }

    def native_receipt(self, folder, intent, *, check_ended=True):
        require(
            intent.get("operation_id") == self.plan.operation_id
            and intent.get("plan_sha256")
            == sha256(canonical_bytes(self.plan.as_dict()))
            and intent.get("argv") == self.argv(self.app.engine.adapter),
            "OFF_WORKER_NATIVE_SCOPE",
        )
        raw = read_ordinary(folder / "intent.json", private=True)
        require(json.loads(raw) == intent, "OFF_WORKER_NATIVE_CHANGED")
        result = json.loads(read_ordinary(folder / "result.json", private=True))
        require(
            all(result.get(k) == v for k, v in intent.items())
            and result["intent_sha256"] == sha256(raw)
            and type(result["exit"]) is int
            and result["exit"] == 0
            and result["timeout"] is False
            and result["status"] == "PASS",
            "OFF_WORKER_NATIVE_UNKNOWN",
        )
        require(
            type(result["completed_monotonic_ns"]) is int
            and result["completed_monotonic_ns"] >= intent["started_monotonic_ns"],
            "OFF_WORKER_NATIVE_UNKNOWN",
        )
        from .deploy_confirmation import ended

        if check_ended:
            ended({k: intent[k] for k in ("pid", "pid_starttime", "boot_id")})
        streams = {}
        for n in ("stdout", "stderr"):
            streams[n] = read_ordinary(folder / (n + ".bin"), private=True)
            require(
                result["streams"][n + ".bin"]
                == {"bytes": len(streams[n]), "sha256": sha256(streams[n])},
                "OFF_WORKER_NATIVE_CHANGED",
            )
        return {
            **intent,
            **streams,
            "exit": 0,
            "status": "PASS",
            "timeout": False,
            "completed_monotonic_ns": result["completed_monotonic_ns"],
        }

    def stage(self, context, engine, low):
        before = context["off_worker_before"]
        runtime = self.view()
        adapter = runtime.adapter
        folder = (
            engine._journal_path(self.plan.operation_id).with_suffix("")
            / "off-worker-native"
        )
        if context.get("off_worker_attempted"):
            # Never infer completion from a created object alone, or redispatch
            # after a lost/unknown native result.
            intent = context["off_worker_native_intent"]
            adapter.last_service_receipt = self.native_receipt(folder, intent)
            if not any(
                r["call_id"] == intent["call_id"]
                for r in context.get("service_action_receipts", [])
            ):
                engine._persist_service_receipt(context, adapter=adapter)
        else:
            row = self.raw_worker(runtime)
            require(
                stopped_state(row) and identity(runtime, row) == before["worker"],
                "OFF_WORKER_BEFORE_CHANGED",
            )
            require(
                self.data(runtime) == before["data"]
                and self.idle(runtime, row) == before["db"],
                "OFF_WORKER_RETAINED_STATE_CHANGED",
            )
            targets = self.target_services(runtime)
            require(
                before.get("target_services", targets) == targets,
                "OFF_WORKER_TARGET_SERVICES_CHANGED",
            )
            before["target_services"] = targets
            folder.mkdir(mode=0o700, parents=True, exist_ok=False)
            context["off_worker_attempted"] = True
            context["service_action_evidence_required"] = True
            engine._write_journal(
                context
            )  # a crash here is conservative UNKNOWN, never retry
            hook = adapter.service_intent_hook

            def commit(intent):
                engine._persist_service_intent(context, self.plan, intent)
                native = {
                    **intent,
                    "operation_id": self.plan.operation_id,
                    "plan_sha256": sha256(canonical_bytes(self.plan.as_dict())),
                }
                atomic_write(
                    folder / "intent.json", canonical_bytes(native), replace=False
                )
                context["off_worker_native_intent"] = native
                engine._write_journal(context)

            adapter.service_intent_hook = commit
            try:
                adapter._run_service_action(self.argv(adapter), durable_result=folder)
            finally:
                adapter.service_intent_hook = hook
            # Validate the durable child witness, rather than trusting return or
            # an adapter's mutable last receipt. Parent PID has now ended.
            intent = context["off_worker_native_intent"]
            adapter.last_service_receipt = self.native_receipt(folder, intent)
            engine._persist_service_receipt(context, adapter=adapter)
        context["off_worker_staged"] = self.staged(before, runtime, low)
        proof = {
            "plan_sha256": sha256(canonical_bytes(self.plan.as_dict())),
            "before_sha256": sha256(canonical_bytes(before)),
            "native_result_sha256": sha256(
                read_ordinary(folder / "result.json", private=True)
            ),
            "staged": context["off_worker_staged"],
        }
        path = folder / "verified.json"
        raw = canonical_bytes(proof)
        if path.exists():
            require(
                read_ordinary(path, private=True) == raw, "OFF_WORKER_PROOF_CHANGED"
            )
        else:
            atomic_write(path, raw, replace=False)
        context["off_worker_verified_sha256"] = sha256(raw)
        engine._write_journal(context)


class OffWorkerRecovery:
    """Root-private approval for exactly one missing OFF step on the original ID."""

    def __init__(self, app, path):
        from .deploy_confirmation import directory, read, exact, decode

        require(
            os.name == "posix"
            and os.geteuid() == 0
            and sys.flags.isolated
            and sys.flags.dont_write_bytecode,
            "OFF_WORKER_ISOLATED_ROOT_REQUIRED",
        )
        directory(Path(path).parent, private=True)
        self.raw = read(path)
        self.a = decode(self.raw)
        self.app = app
        self.engine = app.engine
        exact(
            self.a,
            {
                "contract",
                "approved_by",
                "operation_id",
                "environment",
                "registry_root",
                "business_source",
                "controller",
                "parent",
                "plan",
                "cli_caller",
                "cli_exit",
                "current",
                "active",
                "owner",
                "host",
                "source_env",
                "target_env",
                "target_compose",
                "configured",
                "materials",
                "before_containers",
                "target_containers",
                "before_projection",
                "bindings",
                "native_files",
            },
        )
        require(self.a["contract"] == CONTRACT and self.a["approved_by"] == "PM")
        self.verify_controller()

    def verify_controller(self):
        from .deploy_confirmation import reference, exact
        from .source_material import verify_controller_source

        a = self.a
        exact(
            a["controller"],
            {
                "controller_root",
                "controller_source",
                "controller_manifest",
                "controller_manifest_sha256",
            },
        )
        root = verify_controller_source(a["controller"])
        require(
            root / "tools/runtime_release/off_worker.py" == Path(__file__).resolve(),
            "OFF_WORKER_CONTROLLER_INVALID",
        )
        for name, module in tuple(sys.modules.items()):
            if name == "runtime_release" or name.startswith("runtime_release."):
                require(
                    Path(module.__file__)
                    .resolve()
                    .is_relative_to(root / "tools/runtime_release"),
                    "OFF_WORKER_CONTROLLER_INVALID",
                )
        host = json.loads(
            reference(a["host"], self.app.registry_root / "host-runtime.json")
        )
        require(
            Path(sys.executable).resolve() == Path(host["python"]).resolve(),
            "OFF_WORKER_HOST_INVALID",
        )

    def original_native(self, original, plan):
        """Validate the actual disable/up producers, not a caller-written PASS."""
        from .deploy_confirmation import read, directory, exact
        from .locks import DEFAULT_CONTROL_LOCK_PATH
        import uuid

        engine = self.engine
        base = engine._journal_path(plan.operation_id).with_suffix("")
        captures = directory(base / "native-control-captures", private=True)
        require(len(list(captures.iterdir())) == 1, "OFF_WORKER_NATIVE_SCOPE")
        capture = next(captures.iterdir())
        directory(capture, private=True)
        require(str(uuid.UUID(capture.name)) == capture.name, "OFF_WORKER_NATIVE_SCOPE")
        require(
            {p.name for p in capture.iterdir()}
            == {"intent.json", "outcome.json", "stdout.private", "stderr.private"},
            "OFF_WORKER_NATIVE_SCOPE",
        )
        raw = {p.name: read(p) for p in capture.iterdir()}
        intent = json.loads(raw["intent.json"])
        outcome = json.loads(raw["outcome.json"])
        exact(
            intent,
            {
                "argv",
                "action",
                "root",
                "actual_script",
                "actual_script_sha256",
                "interpreter",
                "host_runtime",
                "exec_continuation",
                "native_controller_binding",
                "parent_journal",
                "parent_sha256",
                "source_commit",
                "plan_sha256",
                "phase",
                "high_lock_path",
                "control_lock_path",
                "parent_fd",
                "issued_at_ns",
            },
        )
        exact(
            outcome,
            {
                "status",
                "code",
                "fields",
                "exit",
                "timeout",
                "stdout_sha256",
                "stderr_sha256",
                "stdout_path",
                "stderr_path",
                "parent_journal",
                "ended_at_ns",
                "interpreter",
                "host_runtime",
                "exec_continuation",
            },
        )
        source = Path(plan.metadata["previous_version_root"])
        script = source / "scripts/proxmox-refresh-control.sh"
        adapter, project = self.app._build_adapter(source)
        native = adapter.native_execution_identity()
        parent = engine._journal_path(plan.operation_id)
        fd = intent["parent_fd"]
        require(
            project == plan.project
            and type(fd) is int
            and fd >= 0
            and intent["action"] == "disable"
            and intent["root"] == str(source)
            and intent["actual_script"] == str(script)
            and intent["actual_script_sha256"] == sha256(read(script, private=False))
            and intent["argv"]
            == [
                str(script),
                "disable",
                "--reason",
                "MAINTENANCE_DISABLE",
                "--parent-fd",
                str(fd),
                "--parent-journal",
                str(parent),
            ]
            and intent["parent_journal"] == outcome["parent_journal"] == str(parent)
            and intent["source_commit"] == plan.source_commit
            and intent["plan_sha256"] == sha256(canonical_bytes(plan.as_dict()))
            and intent["phase"] == "MAINTENANCE"
            and type(intent["issued_at_ns"]) is int
            and type(outcome["ended_at_ns"]) is int
            and outcome["ended_at_ns"] >= intent["issued_at_ns"]
            and intent["high_lock_path"]
            == original["high_lock_path"]
            == str(engine.high_lock_path)
            and intent["control_lock_path"] == str(DEFAULT_CONTROL_LOCK_PATH)
            and intent["interpreter"] is outcome["interpreter"] is None
            and intent["native_controller_binding"] == ""
            and intent["exec_continuation"] is None
            and outcome["exec_continuation"] is None
            and intent["host_runtime"]
            == outcome["host_runtime"]
            == native["host_runtime"],
            "OFF_WORKER_NATIVE_SCOPE",
        )
        fields = {}
        for line in raw["stdout.private"].decode().splitlines():
            k, sep, v = line.partition(":")
            k = k.strip()
            v = v.strip()
            require(
                bool(sep) and k not in fields and bool(v), "OFF_WORKER_NATIVE_SCOPE"
            )
            fields[k] = v
        expected = {
            "RESULT": "PASS",
            "CODE": "DISABLE_DRAIN_CONFIRMED",
            "FENCE_STATE": "CONFIRMED_FALSE",
            "DRAIN_STATE": "CONFIRMED",
            "RESIDUAL_PRESENT": "false",
        }
        require(
            set(fields) == set(expected) | {"CONTROL_CODE"}
            and all(fields[k] == v for k, v in expected.items())
            and fields["CONTROL_CODE"] in {"CONTROL_CHANGED", "CONTROL_NOOP"}
            and outcome["fields"] == fields
            and outcome["status"] == "PASS"
            and outcome["code"] == fields["CODE"]
            and type(outcome["exit"]) is int
            and outcome["exit"] == 0
            and outcome["timeout"] is False,
            "OFF_WORKER_DISABLE_UNCONFIRMED",
        )
        inventory = {
            str((capture / n).relative_to(base)): sha256(b) for n, b in raw.items()
        }
        for stream in ("stdout", "stderr"):
            require(
                outcome[stream + "_path"] == str(capture / (stream + ".private"))
                and outcome[stream + "_sha256"] == sha256(raw[stream + ".private"]),
                "OFF_WORKER_NATIVE_CHANGED",
            )
        intents = original["service_action_intents"]
        receipts = original["service_action_receipts"]
        up = [r for r in receipts if "--no-start" not in r["argv"]]
        require(
            len(up) == 1
            and len([i for i in intents if "--no-start" not in i["argv"]]) == 1,
            "OFF_WORKER_UP_UNCONFIRMED",
        )
        r = up[0]
        i = next(i for i in intents if i["call_id"] == r["call_id"])
        argv = [
            adapter.docker,
            "compose",
            "--project-name",
            plan.project,
            "--project-directory",
            plan.version_root,
            "--env-file",
            str(Path(plan.version_root) / ".env"),
            "-f",
            str(Path(plan.version_root) / "docker-compose.yml"),
            "up",
            "-d",
            "--wait",
            "--wait-timeout",
            "180",
            "--pull",
            "never",
            "--no-build",
            "--no-deps",
            *[s for s in plan.services if s != WORKER],
        ]
        require(
            r["argv"] == i["argv"] == argv
            and r["status"] == "PASS"
            and type(r["exit"]) is int
            and r["exit"] == 0
            and r["timeout"] is False
            and engine._service_process_ended(r)
            and all(
                r[k] == i[k]
                for k in (
                    "operation_id",
                    "plan_sha256",
                    "pid",
                    "pid_starttime",
                    "boot_id",
                )
            )
            and r["operation_id"] == plan.operation_id
            and r["plan_sha256"] == sha256(canonical_bytes(plan.as_dict())),
            "OFF_WORKER_UP_UNCONFIRMED",
        )
        for stream in ("stdout", "stderr"):
            p = base / "service-calls" / r["call_id"] / (stream + ".bin")
            b = read(p)
            require(
                r[stream + "_path"] == str(p)
                and r[stream + "_length"] == len(b)
                and r[stream + "_sha256"] == sha256(b),
                "OFF_WORKER_NATIVE_CHANGED",
            )
            inventory[str(p.relative_to(base))] = sha256(b)
        require(inventory == self.a["native_files"], "OFF_WORKER_NATIVE_CHANGED")

    def initial(self, context, plan, runtime, low):
        from .deploy_confirmation import reference, read, ended

        a = self.a
        engine = self.engine
        app = self.app
        target = Path(plan.version_root)
        original_raw = reference(a["parent"])
        original = json.loads(original_raw)
        require(
            Path(a["parent"]["path"]) != engine._journal_path(plan.operation_id)
            and read(engine._journal_path(plan.operation_id)) == original_raw
            and original["plan"] == plan.as_dict()
            and original["operation_id"] == plan.operation_id
            and original["status"] == original["phase"] == "UNKNOWN"
            and original["detail"]
            in {"CONTROL_OFF_STATE_CHANGED", "OFF_WORKER_STAGE_UNCONFIRMED"}
            and original["admission_before"] is False
            and original["external_effects_confirmed"] is False
            and original["effect_completed"] is False
            and not original.get("active_published")
            and not original.get("current_published"),
            "OFF_WORKER_ORIGINAL_INVALID",
        )
        require(
            json.loads(reference(a["plan"])).get("operation_plan") == plan.as_dict(),
            "OFF_WORKER_PLAN_CHANGED",
        )
        ended(json.loads(reference(a["cli_caller"])))
        exit_record = json.loads(reference(a["cli_exit"]))
        require(exit_record["exit"] == 0, "OFF_WORKER_CALLER_UNKNOWN")
        for key, path in [
            ("current", app.store.pointer_path),
            ("active", app.store.active_selection_path),
            ("owner", app.registry_root / "owner/current.json"),
            ("source_env", Path(runtime.base.source.version_root) / ".env"),
            ("target_env", target / ".env"),
            ("target_compose", target / "docker-compose.yml"),
            ("configured", target / "config/CONFIGURED.json"),
        ]:
            reference(a[key], path)
        require(
            app.store.current().revision == plan.base_revision
            and original["completion_base_owner"]["sha256"] == a["owner"]["sha256"]
            and original["base_active_selection"]["sha256"] == a["active"]["sha256"],
            "OFF_WORKER_BASE_CHANGED",
        )
        app._validate_target_layout(
            app.store.read_revision(plan.target_revision), target
        )
        configured = json.loads(
            reference(a["configured"], target / "config/CONFIGURED.json")
        )
        revision = app.store.read_revision(plan.target_revision)
        require(
            configured.get("status") == "CONFIGURED"
            and configured.get("target_revision") == plan.target_revision
            and configured.get("base_revision") == plan.base_revision
            and configured.get("revision_fingerprint") == revision.fingerprint
            and configured.get("source_commit") == plan.source_commit
            and configured.get("env_sha256") == plan.metadata["target_env_sha256"]
            and configured.get("compose_sha256")
            == plan.metadata["target_compose_sha256"]
            and configured.get("version_root") == str(target),
            "OFF_WORKER_TARGET_CHANGED",
        )
        from .config import parse_env, CONTROLLED_CAPABILITY_KEY

        semantic = parse_env(read(target / ".env").decode())
        semantic.pop(CONTROLLED_CAPABILITY_KEY)
        require(semantic == dict(revision.values), "OFF_WORKER_TARGET_CHANGED")
        require(
            sha256(read(target / ".env")) == plan.metadata["target_env_sha256"]
            and sha256(read(target / "docker-compose.yml"))
            == plan.metadata["target_compose_sha256"],
            "OFF_WORKER_TARGET_CHANGED",
        )
        material = app.material_verifier(target, expected_source=plan.source_commit)
        require(
            set(a["materials"]) == {"version", "manifest", "images", "jar"},
            "OFF_WORKER_MATERIAL_CHANGED",
        )
        for key, path in [
            ("version", target / "VERSION.json"),
            ("manifest", target / "MANIFEST-SHA256.txt"),
            ("images", target / material.version_record["image_manifest"]["path"]),
            ("jar", target / material.version_record["jar"]["path"]),
        ]:
            reference(a["materials"][key], path, private=False)
        self.original_native(original, plan)
        validation = self.app._target_adapter(plan).validate_deployment(plan, "after")
        require(
            validation.status == "PASS"
            and all(validation.fields.get(k) is True for k in FIVE),
            "OFF_WORKER_TARGET_UNVERIFIED",
        )
        targets = json.loads(reference(a["target_containers"]))
        if isinstance(targets, dict):
            require(
                targets.get("exit") == 0
                and targets.get("argv", [])[:2] == ["docker", "inspect"],
                "OFF_WORKER_TARGET_SERVICES_CHANGED",
            )
            targets = json.loads(targets["stdout"])
        expected = {}
        target_runtime = runtime.view()
        for row in targets:
            labels = row["Config"]["Labels"]
            role = labels.get("com.docker.compose.service")
            if labels.get("com.docker.compose.project") == plan.project and role in set(
                plan.services
            ) - {WORKER}:
                require(role not in expected, "OFF_WORKER_TARGET_SERVICES_CHANGED")
                expected[role] = identity(target_runtime, row)
        require(
            expected == runtime.target_services(target_runtime),
            "OFF_WORKER_TARGET_SERVICES_CHANGED",
        )
        if original["detail"] == "CONTROL_OFF_STATE_CHANGED":
            require(
                all(original.get("activation_receipt", {}).get(k) is True for k in FIVE)
                and not original.get("off_worker_attempted"),
                "OFF_WORKER_ORIGINAL_INVALID",
            )
        rows = json.loads(reference(a["before_containers"]))
        if isinstance(rows, dict):
            require(
                rows.get("exit") == 0
                and rows.get("argv", [])[:2] == ["docker", "inspect"],
                "OFF_WORKER_BEFORE_CHANGED",
            )
            rows = json.loads(rows["stdout"])
        bindings = json.loads(reference(a["bindings"]))
        before = (
            context.get("off_worker_before")
            if context.get("off_worker_attempted")
            else runtime.repair_snapshot(rows, bindings, low)
        )
        require(before is not None, "OFF_WORKER_BEFORE_CHANGED")
        require(
            before.get("target_services", expected) == expected,
            "OFF_WORKER_TARGET_SERVICES_CHANGED",
        )
        before["target_services"] = expected
        require(
            before == json.loads(reference(a["before_projection"])),
            "OFF_WORKER_BEFORE_CHANGED",
        )
        if context.get("off_worker_attempted"):
            folder = (
                engine._journal_path(plan.operation_id).with_suffix("")
                / "off-worker-native"
            )
            runtime.native_receipt(folder, context["off_worker_native_intent"])
            # Its immutable pre-stage baseline must match the approved before-image.
            byrole = {
                r["Config"]["Labels"].get("com.docker.compose.service"): r
                for r in rows
                if r["Config"]["Labels"].get("com.docker.compose.project")
                == plan.project
            }
            require(
                before["worker"] == identity(runtime.view(source=True), byrole[WORKER])
                and before["data"]
                == {r: identity(runtime.view(), byrole[r]) for r in DATA},
                "OFF_WORKER_BEFORE_CHANGED",
            )
        return original_raw, before

    def verify_native_files(self, plan):
        """The approved original native streams remain immutable at every prefix."""
        from .deploy_confirmation import read

        native_base = self.engine._journal_path(plan.operation_id).with_suffix("")
        for relative, digest in self.a["native_files"].items():
            path = Path(relative)
            require(
                not path.is_absolute()
                and ".." not in path.parts
                and sha256(read(native_base / path)) == digest,
                "OFF_WORKER_NATIVE_CHANGED",
            )

    def verify_historical_completion(self, context, plan):
        """Read the operation's immutable completion pair, never today's state."""
        from .application import _trusted_file
        from .config import CONTROLLED_CAPABILITY_KEY, parse_env

        require(
            context["status"] == context.get("phase") == "COMPLETE"
            and all(
                context.get(key) is True
                for key in (
                    "external_effects_confirmed",
                    "effect_completed",
                    "active_published",
                    "current_published",
                )
            )
            and isinstance(context.get("off_worker_staged"), dict)
            and bool(context["off_worker_staged"]),
            "OFF_WORKER_HISTORY_INVALID",
        )
        owned_path = (
            self.app.registry_root / "owner" / f"owned-{plan.operation_id}.json"
        )
        effects_path = (
            self.engine._journal_path(plan.operation_id).with_suffix("")
            / "effects.json"
        )
        owned_raw = read_ordinary(
            _trusted_file(owned_path), expected_uid=0, private=True
        )
        effects_raw = read_ordinary(
            _trusted_file(effects_path), expected_uid=0, private=True
        )
        owned = json.loads(owned_raw)
        env_raw = bytes.fromhex(owned["raw_hex"])
        env_sha = sha256(env_raw)
        values = parse_env(env_raw.decode("utf-8"))
        capability = values.pop(CONTROLLED_CAPABILITY_KEY)
        revision = self.app.store.read_revision(plan.target_revision)
        require(
            capability in {"true", "false"}
            and values == dict(revision.values)
            and values.get("COMPOSE_PROJECT_NAME") == plan.project
            and revision.environment == plan.environment == self.app.environment
            and revision.source.source_commit == plan.source_commit
            and revision.source.version_root == plan.version_root
            and env_sha
            == owned["raw_sha256"]
            == self.a["target_env"]["sha256"]
            == plan.metadata["target_env_sha256"],
            "OFF_WORKER_HISTORY_INVALID",
        )
        expected_owner = self.app._completion_owner_payload(
            plan, Path(plan.version_root), env_raw, capability == "true"
        )
        require(
            owned_raw == canonical_bytes(expected_owner), "OFF_WORKER_HISTORY_INVALID"
        )
        effects = json.loads(effects_raw)
        identity_keys = {
            "st_dev",
            "st_ino",
            "st_uid",
            "st_gid",
            "st_mode",
            "st_nlink",
            "st_size",
            "st_mtime_ns",
        }
        for key in ("env_identity", "compose_identity"):
            identity = effects[key]
            require(
                isinstance(identity, dict)
                and set(identity) == identity_keys
                and all(type(value) is int for value in identity.values())
                and identity["st_uid"] == 0
                and identity["st_gid"] >= 0
                and identity["st_nlink"] == 1
                and identity["st_ino"] > 0
                and identity["st_size"] > 0
                and identity["st_mtime_ns"] > 0
                and stat.S_ISREG(identity["st_mode"])
                and stat.S_IMODE(identity["st_mode"]) == 0o600,
                "OFF_WORKER_HISTORY_INVALID",
            )
        require(
            effects["env_identity"]["st_size"] == len(env_raw)
            and self.a["target_compose"]["sha256"]
            == plan.metadata["target_compose_sha256"],
            "OFF_WORKER_HISTORY_INVALID",
        )
        expected_effects = {
            "operation_id": plan.operation_id,
            "source_commit": plan.source_commit,
            "target_revision": plan.target_revision,
            "version_root": plan.version_root,
            "env_sha256": env_sha,
            "compose_sha256": plan.metadata["target_compose_sha256"],
            "status": "EFFECTS_CONFIRMED",
            "env_identity": effects["env_identity"],
            "compose_identity": effects["compose_identity"],
            "control_observation": {
                "env_enabled": capability == "true",
                "db_enabled": False,
                "worker_state": "STOPPED",
                "admission": False,
                "inflight": False,
            },
        }
        require(
            effects_raw == canonical_bytes(expected_effects),
            "OFF_WORKER_HISTORY_INVALID",
        )

    def run(self, operation_id):
        from .deploy_confirmation import directory, read
        from .operations import OperationPlan

        engine = self.engine
        a = self.a
        with engine._operation_lock() as high:
            context = engine._read_journal(engine._journal_path(operation_id))
            plan = OperationPlan.from_value(context["plan"])
            require(
                operation_id == plan.operation_id == a["operation_id"]
                and needs_stage(plan)
                and plan.environment
                == context["environment"]
                == a["environment"]
                == self.app.environment
                and a["registry_root"] == str(self.app.registry_root)
                and a["business_source"] == plan.source_commit
                and context.get("admission_before") is False
                and not DATA & set(plan.services)
            )
            require(
                context.get("observation_target")
                == {
                    "operation_id": plan.operation_id,
                    "version_root": plan.version_root,
                    "source_commit": plan.source_commit,
                    "project": plan.project,
                },
                "OFF_WORKER_TARGET_CHANGED",
            )
            engine._validate_plan(plan)
            dest = (
                engine._journal_path(operation_id).with_suffix("")
                / "off-worker-recovery"
            )
            binding = {
                "approval_sha256": sha256(self.raw),
                "controller": a["controller"],
                "operation_id": operation_id,
                "plan_sha256": sha256(canonical_bytes(plan.as_dict())),
                "original_sha256": a["parent"]["sha256"],
                "business_source": plan.source_commit,
            }
            self.verify_native_files(plan)
            if context.get("off_worker_recovery") is not None:
                require(
                    context["off_worker_recovery"] == binding
                    and read(dest / "approval.json") == self.raw
                    and sha256(read(dest / "original-unknown.raw"))
                    == a["parent"]["sha256"],
                    "OFF_WORKER_APPROVAL_CHANGED",
                )
                from .deploy_confirmation import reference

                # These are immutable evidence inputs, unlike the live base
                # pointers/env which can lawfully advance after completion.
                for key in (
                    "parent",
                    "plan",
                    "cli_caller",
                    "cli_exit",
                    "before_containers",
                    "target_containers",
                    "bindings",
                ):
                    reference(a[key])
                require(
                    context["off_worker_before"]
                    == json.loads(reference(a["before_projection"])),
                    "OFF_WORKER_BEFORE_CHANGED",
                )
                if context["status"] in {"COMMITTED", "COMPLETE"}:
                    # Historical success returns zero action, even after lawful ON.
                    self.verify_historical_completion(context, plan)
                    folder = (
                        engine._journal_path(operation_id).with_suffix("")
                        / "off-worker-native"
                    )
                    proof_raw = read(folder / "verified.json")
                    OffWorkerRuntime(self.app, plan).native_receipt(
                        folder, context["off_worker_native_intent"], check_ended=False
                    )
                    proof = json.loads(proof_raw)
                    require(
                        sha256(proof_raw) == context["off_worker_verified_sha256"]
                        and proof["plan_sha256"] == binding["plan_sha256"]
                        and proof["before_sha256"]
                        == sha256(canonical_bytes(context["off_worker_before"]))
                        and proof["staged"] == context["off_worker_staged"]
                        and proof["native_result_sha256"]
                        == sha256(read(folder / "result.json")),
                        "OFF_WORKER_HISTORY_INVALID",
                    )
                    return engine._result(context)
            else:
                engine._assert_no_pending(exclude=operation_id)
                runtime = OffWorkerRuntime(self.app, plan)
                with high.control(engine.control_lock_path) as low:
                    original, before = self.initial(context, plan, runtime, low)
                dest.mkdir(mode=0o700, parents=True, exist_ok=True)
                directory(dest, private=True)
                for name, raw in [
                    ("approval.json", self.raw),
                    ("original-unknown.raw", original),
                ]:
                    path = dest / name
                    if path.exists():
                        require(read(path) == raw, "OFF_WORKER_APPROVAL_CHANGED")
                    else:
                        atomic_write(path, raw, replace=False)
                context["off_worker_recovery"] = binding
                context["off_worker_before"] = before
                engine._write_journal(context)
            engine._assert_no_pending(exclude=operation_id)
            engine._bind_target(context)
            runtime = OffWorkerRuntime(self.app, plan)
            from .deploy_confirmation import reference

            require(
                context["off_worker_before"]
                == json.loads(reference(a["before_projection"])),
                "OFF_WORKER_BEFORE_CHANGED",
            )
            if not context.get("external_effects_confirmed"):
                # Before an unissued step, the original base pointers must still
                # match. Once the shared tail starts, its own CAS/readbacks rule.
                for k, p in [
                    ("current", self.app.store.pointer_path),
                    ("active", self.app.store.active_selection_path),
                    ("owner", self.app.registry_root / "owner/current.json"),
                ]:
                    reference(a[k], p)
                engine._stage_off_worker(context, plan, high, runtime)
                validation = engine.adapter.validate_deployment(plan, "after")
                require(
                    validation.status == "PASS"
                    and all(validation.fields.get(k) is True for k in FIVE),
                    "OFF_WORKER_TARGET_UNVERIFIED",
                )
                observed = engine.adapter.observe()
                require(
                    observed.db_enabled is False
                    and observed.admission is False
                    and observed.inflight is False
                    and observed.worker_state == "STOPPED",
                    "OFF_WORKER_TARGET_OFF_UNKNOWN",
                )
                context.update(
                    status="IN_PROGRESS",
                    phase="FEATURES_RESTORED",
                    external_effects_confirmed=True,
                    activation_receipt=dict(validation.fields),
                    detail="",
                )
                engine._write_journal(context)
            return engine._resume_metadata(context, plan)
