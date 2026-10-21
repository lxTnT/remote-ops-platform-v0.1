"""Ordinary entry -> real strict observer/shared tail; only external IO is synthetic.

Linux cases use real root files, flock, gated child processes and new source CLI
processes. The Docker executable is a private finite fixture, never a daemon.
"""
# ruff: noqa: E402

import hashlib
import json
import os
import stat
import subprocess
import sys
import unittest
import tempfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SOURCE = Path(__file__).parents[2]
sys.path[:0] = [str(SOURCE / "tools"), str(Path(__file__).parent)]
if os.environ.get("REMOTEOPS_FROZEN_SDK"):
    sys.path.insert(0, os.environ["REMOTEOPS_FROZEN_SDK"])
from runtime_release import config
from runtime_release.core import atomic_write, canonical_bytes, sha256
from runtime_release.cli import main
from test_runtime_release_deploy_confirmation import ExternalWorld, put, ref
import test_runtime_release_deploy_control_scope as scope_fixture

ROLES = (
    "api",
    "frontend",
    "sync-worker",
    "revoke-worker",
    "gateway",
    "gateway-worker",
    "guacamole",
)
DATA = {"app-mysql", "gateway-db", "guac-db", "guacd"}
KEY = config.CONTROLLED_CAPABILITY_KEY


class OffWorkerEligibilityTests(unittest.TestCase):
    def test_cross_head_is_refused_before_any_native_step(self):
        from runtime_release.off_worker import OffWorkerRuntime
        from runtime_release.core import ReleaseError

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            old = root / "old"
            target = root / "target"
            old.mkdir()
            target.mkdir()
            revisions = {}
            for name, path, source in [("r1", old, "a" * 40), ("r2", target, "b" * 40)]:
                revisions[name] = SimpleNamespace(
                    source=SimpleNamespace(version_root=str(path), source_commit=source)
                )
                (path / "VERSION.json").write_bytes(
                    canonical_bytes(
                        {
                            "source_commit": source,
                            "required_db_schemas": [
                                {"service": "backend", "heads": ["same-head"]}
                            ],
                        }
                    )
                )
            plan = SimpleNamespace(
                kind="deploy",
                metadata={
                    "profile": "ordinary",
                    "previous_version_root": str(old),
                    "previous_source_commit": "a" * 40,
                },
                base_revision="r1",
                target_revision="r2",
                version_root=str(target),
                source_commit="b" * 40,
                need_drain=("pve",),
                final_state="preserve",
                services=ROLES,
            )
            app = SimpleNamespace(
                store=SimpleNamespace(read_revision=lambda name: revisions[name])
            )
            OffWorkerRuntime(app, plan)
            record = json.loads((target / "VERSION.json").read_bytes())
            record["required_db_schemas"][0]["heads"] = ["different-head"]
            (target / "VERSION.json").write_bytes(canonical_bytes(record))
            with self.assertRaisesRegex(
                ReleaseError, "OFF_WORKER_SCHEMA_TRANSITION_FORBIDDEN"
            ):
                OffWorkerRuntime(app, plan)

    def test_data_recreate_is_not_a_missing_worker_repair(self):
        from runtime_release.off_worker import OffWorkerRuntime
        from runtime_release.core import ReleaseError

        plan = SimpleNamespace(
            kind="deploy",
            metadata={
                "profile": "ordinary",
                "previous_version_root": "/old",
                "previous_source_commit": "a" * 40,
            },
            base_revision="r1",
            version_root="/target",
            source_commit="b" * 40,
            need_drain=("pve",),
            final_state="preserve",
            services=("api", "app-mysql"),
        )
        with self.assertRaisesRegex(ReleaseError, "OFF_WORKER_SCOPE_INVALID"):
            OffWorkerRuntime(None, plan)


class World(ExternalWorld):
    def rendered(self, _external=None):
        value = super().rendered(_external)
        for role in DATA - {"guacd"}:
            value["services"][role]["healthcheck"] = {"test": ["CMD", "true"]}
        return value

    def row(self, role):
        state = self.state()
        old = role in DATA or (
            role == "proxmox-refresh-worker" and not state.get("staged")
        )
        self.f.world = {
            **state,
            "root": self.f.old if old else Path(state["root"]),
            "source": "a" * 40 if old else state["source"],
            "worker": state.get("worker", False),
        }
        row = self.f.row(
            "proxmox-refresh-worker" if role == "proxmox-refresh-worker" else "api"
        )
        row["Id"] = hashlib.sha256(
            (
                role
                + (
                    "-new"
                    if role == "proxmox-refresh-worker" and state.get("staged")
                    else ""
                )
            ).encode()
        ).hexdigest()
        if role == "api" and state.get("api_recreated"):
            row["Id"] = hashlib.sha256(b"foreign-api-id").hexdigest()
        row["Config"]["Labels"]["com.docker.compose.service"] = role
        row["Config"]["Healthcheck"] = (
            {"Test": ["CMD", "true"]}
            if role in DATA - {"guacd"} or role == "proxmox-refresh-worker"
            else None
        )
        row["HostConfig"] = {"PortBindings": {}, "ExtraHosts": []}
        if role != "proxmox-refresh-worker":
            row["State"].pop("Health", None)
            if role in DATA - {"guacd"}:
                row["State"]["Health"] = {"Status": "healthy"}
        elif state.get("staged"):
            row["State"].update(
                Status="created", Running=False, Pid=0, StartedAt="0001-01-01T00:00:00Z"
            )
        if state.get("data_changed") and role == "app-mysql":
            row["Created"] = "changed"
        if state.get("unhealthy") and role == "api":
            row["State"].update(Status="exited", Running=False, Pid=0)
        return row

    def io(self, argv, **kwargs):
        if argv[:2] == ["docker", "ps"] and any(x.startswith("id=") for x in argv):
            wanted = next(x[3:] for x in argv if x.startswith("id="))
            return (
                (wanted + "\n").encode()
                if wanted in {self.row(r)["Id"] for r in config.RUNTIME_ROLE_NAMES}
                else b""
            )
        if (
            argv[:2] == ["docker", "exec"]
            and "from app.workspaces.onboarding import _activity_reason" in argv[-2]
        ):
            state = self.state()
            control = {
                k: False
                for k in (
                    "enabled",
                    "time_block",
                    "circuit_active",
                    "owner_present",
                    "claim_active",
                    "pending_present",
                )
            }
            control.update(schema_ok=True, db_time_ok=True)
            return canonical_bytes(
                {
                    "control": control,
                    "drain": ["CONFIRMED_FALSE", "CONFIRMED"],
                    "activity": "BUSY" if state.get("activity") else None,
                    "reserved": int(state.get("reserved", 0)),
                    "fence": [{"held": 0, "phase": "IDLE", "generation": 7}],
                    "bindings": [
                        [
                            "synthetic-instance",
                            "synthetic-pool",
                            None,
                            "synthetic-node",
                            111,
                            "synthetic-connection",
                        ]
                    ],
                    "leases": [
                        [
                            "synthetic-lease",
                            "RELEASED",
                            "synthetic-instance",
                            "fingerprint",
                        ]
                    ],
                }
            )
        return super().io(argv, **kwargs)

    def app(self, **kwargs):
        self.f.material = lambda root, expected_source=None: SimpleNamespace(
            layout=SimpleNamespace(root=root, source_commit=self.f.sources[root]),
            version_record=json.loads((root / "VERSION.json").read_text()),
        )
        app = super().app(**kwargs)
        build = app._build_adapter

        def logged(root=None):
            native, project = build(root)
            control = native._control

            def recorded(action, **kw):
                outcome = control(action, **kw)
                p = self.root / "private/control-debug.json"
                rows = json.loads(p.read_text()) if p.exists() else []
                rows.append(
                    {
                        "action": action,
                        "status": outcome.status,
                        "code": outcome.code,
                        "fields": dict(outcome.fields),
                    }
                )
                put(p, rows)
                return outcome

            native._control = recorded
            return native, project

        app._build_adapter = logged
        app.engine.adapter = logged(self.f.old)[0]
        if self.fault in {"before-stage", "bound-before-stage"}:

            def before_stage(*args, **kwargs):
                if self.fault == "bound-before-stage":
                    raise SystemExit(77)
                raise OSError("synthetic before missing stage")

            app.engine._stage_off_worker = before_stage
        if self.fault == "metadata-before":

            def before_metadata(*args, **kwargs):
                raise SystemExit(77)

            app.engine._resume_metadata = before_metadata
        if self.fault == "active-after":
            writer = app.store._writer

            def active(path, *args, **kwargs):
                result = writer(path, *args, **kwargs)
                if path == app.store.active_selection_path:
                    raise SystemExit(77)
                return result

            app.store._writer = active
        if self.fault == "stage-parent":
            persist = app.engine._persist_service_receipt

            def lost(context, **kw):
                if context.get("off_worker_attempted") and not context.get(
                    "off_worker_staged"
                ):
                    raise OSError("synthetic lost parent return")
                return persist(context, **kw)

            app.engine._persist_service_receipt = lost
        if self.fault == "completion-after":
            complete = app.engine.completion_publisher

            def completed(plan):
                result = complete(plan)
                if result.status == "PASS":
                    raise OSError("synthetic lost completion return")
                return result

            app.engine.completion_publisher = completed
        return app

    def install(self):
        from runtime_release import application

        stack = super().install()
        write = application.atomic_write

        def cut(path, *args, **kwargs):
            result = write(path, *args, **kwargs)
            if (
                self.fault == "owner-after"
                and Path(path).parent.name == "owner"
                and Path(path).name == "current.json"
            ):
                raise OSError("synthetic owner written before return")
            if self.fault == "effects-after" and Path(path).name == "effects.json":
                raise OSError("synthetic effects written before return")
            return result

        stack.enter_context(patch.object(application, "atomic_write", cut))
        return stack


@unittest.skipUnless(
    os.name == "posix" and os.geteuid() == 0 and sys.flags.isolated,
    "real isolated root Linux -I required",
)
class OrdinaryOffWorkerTests(unittest.TestCase):
    def setUp(self):
        self.fixture = scope_fixture.DeployControlScopeTests(
            "test_unknown_enable_is_not_replayed"
        )
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = self.fixture.root
        self.private = self.root / "private"
        self.private.mkdir(mode=0o700)
        self.world = World(self.root)
        self.plan = replace(self.fixture.plan, services=ROLES)
        self.app = self.fixture.app
        self.calls = []
        self.bin = self.root / "bin"
        self.bin.mkdir(mode=0o700)
        script = (
            """#!PYTHON
import json,sys
from pathlib import Path
p=Path(WORLD);s=json.loads(p.read_text());action=sys.argv[1] if len(sys.argv)>1 else 'up'
if action=='compose':action='stage' if '--no-start' in sys.argv else 'up'
if action in ('disable','up','stage','enable'):
 s['actions'].append(action)
 if action=='disable':s.update(on=False,worker=False)
 if action=='up':s.update(root=TARGET,source='b'*40)
 if action=='stage':s.update(staged=True,worker=False)
 if action=='enable':s.update(on=True,worker=True)
 p.write_text(json.dumps(s))
if action=='disable':print('RESULT: PASS\\nCODE: DISABLE_DRAIN_CONFIRMED\\nCONTROL_CODE: CONTROL_CHANGED\\nFENCE_STATE: CONFIRMED_FALSE\\nDRAIN_STATE: CONFIRMED\\nRESIDUAL_PRESENT: false')
elif action=='status':print('RESULT: PASS\\nCODE: STATUS_OK\\nFENCE_STATE: '+('CONFIRMED_TRUE' if s['on'] else 'CONFIRMED_FALSE'))
elif action=='observation':print('RESULT: PASS\\nCODE: STATUS_OK\\nOBSERVATION: '+json.dumps(dict(env_enabled=True,db_enabled=s['on'],admission=s['on'],inflight=False,worker_state='RUNNING' if s['worker'] else 'STOPPED')))
""".replace("PYTHON", sys.executable)
            .replace("WORLD", repr(str(self.root / "world.json")))
            .replace("TARGET", repr(str(self.fixture.target)))
        )
        for root in (self.fixture.old, self.fixture.target):
            (root / "scripts").mkdir()
            for name in (
                "proxmox-refresh-control.sh",
                "fe012-21-contract-preflight.sh",
            ):
                p = root / "scripts" / name
                p.write_text(script)
                p.chmod(0o755)
            put(
                root / "VERSION.json",
                {
                    "source_commit": self.fixture.sources[root],
                    "image_manifest": {"path": "offline-images/MANIFEST.json"},
                    "jar": {"path": "test.jar"},
                    "required_db_schemas": [
                        {"service": "backend", "heads": ["synthetic-head"]},
                        {"service": "gateway", "heads": ["gateway-head"]},
                    ],
                },
            )
            (root / "VERSION.json").chmod(0o644)
            (root / "MANIFEST-SHA256.txt").write_text("synthetic\n")
            (root / "test.jar").write_bytes(b"jar")
            put(
                root / "offline-images/MANIFEST.json",
                [
                    {
                        "image": "synthetic" if n == 0 else "synthetic" + str(n),
                        "image_id": "sha256:" + "d" * 64,
                        "source_commit": self.fixture.sources[root],
                    }
                    for n in range(8)
                ],
            )
        (self.bin / "docker").write_text(script)
        (self.bin / "docker").chmod(0o755)
        put(
            self.root / "world.json",
            {
                "on": False,
                "worker": False,
                "root": str(self.fixture.old),
                "source": "a" * 40,
                "actions": [],
            },
        )
        (self.app.registry_root / "owner").mkdir(mode=0o700)
        env_raw = (self.fixture.old / ".env").read_bytes()
        put(
            self.app.registry_root / "owner/current.json",
            {
                "key": KEY,
                "value": True,
                "raw_hex": env_raw.hex(),
                "raw_sha256": sha256(env_raw),
                "version_root": str(self.fixture.old),
                "source_commit": "a" * 40,
                "config_revision": "r1",
                "trusted": True,
                "completed": True,
                "producer": "initial_import",
                "accepted": True,
                "owner_uid": 0,
            },
        )
        put(
            self.app.registry_root / "host-runtime.json",
            {
                "python": sys.executable,
                "path": [str(self.bin), "/usr/local/bin", "/usr/bin"],
            },
        )
        configured = json.loads(
            (self.fixture.target / "config/CONFIGURED.json").read_text()
        )
        configured.update(
            base_revision="r1",
            source_commit="b" * 40,
            version_root=str(self.fixture.target),
            env_sha256=self.plan.metadata["target_env_sha256"],
            compose_sha256=self.plan.metadata["target_compose_sha256"],
        )
        put(self.fixture.target / "config/CONFIGURED.json", configured)
        put(
            self.private / "before.json",
            [self.world.row(role) for role in config.RUNTIME_ROLE_NAMES],
        )
        put(
            self.private / "bindings.json",
            {
                "binding_rows": [
                    [
                        "synthetic-instance",
                        "synthetic-pool",
                        None,
                        "synthetic-node",
                        111,
                        "synthetic-connection",
                    ]
                ],
                "history": {
                    "leases": [
                        [
                            "synthetic-lease",
                            "RELEASED",
                            "synthetic-instance",
                            "fingerprint",
                        ]
                    ]
                },
            },
        )
        put(self.private / "plan.json", {"operation_plan": self.plan.as_dict()})
        self.parent = self.app.engine._journal_path(self.plan.operation_id)

    def command(self, action, fault=None, frozen=False, expect=0):
        put(
            self.root / "request.json",
            {
                "root": str(self.root),
                "action": action,
                "operation": self.plan.operation_id,
                "fault": fault,
            },
        )
        env = dict(os.environ)
        env.pop("REMOTEOPS_FROZEN_SDK", None)
        if frozen:
            env["REMOTEOPS_FROZEN_SDK"] = os.environ["REMOTEOPS_OFF_FROZEN_TOOLS"]
        r = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                str(Path(__file__).resolve()),
                "--child",
                str(self.root / "request.json"),
            ],
            capture_output=True,
            text=True,
            timeout=90,
            env=env,
        )
        self.calls.append(
            {"action": action, "fault": fault, "frozen": frozen, "exit": r.returncode}
        )
        debug = self.private / "debug.json"
        self.assertEqual(
            r.returncode,
            expect,
            r.stdout + r.stderr + (debug.read_text() if debug.exists() else ""),
        )
        if expect == 77:
            return None
        result = json.loads((r.stdout or r.stderr).strip())
        if self.parent.exists():
            j = json.loads(self.parent.read_text())
            result["_detail"] = j.get("detail")
        if result.get("status") == "UNKNOWN":
            result["_debug"] = json.loads(debug.read_text()) if debug.exists() else None
            p = self.private / "control-debug.json"
            result["_control"] = json.loads(p.read_text()) if p.exists() else None
        return result

    def approval(self):
        from runtime_release.off_worker import CONTRACT

        original = self.parent.read_bytes()
        atomic_write(self.private / "unknown.raw", original, replace=False)
        self.original = original
        manifest = {"source": "c" * 40, "files": []}
        for p in sorted(SOURCE.rglob("*")):
            if p.is_file() and ".git" not in p.parts and "__pycache__" not in p.parts:
                b = p.read_bytes()
                manifest["files"].append(
                    {
                        "path": p.relative_to(SOURCE).as_posix(),
                        "bytes": len(b),
                        "sha256": sha256(b),
                        "git_blob": hashlib.sha1(
                            b"blob " + str(len(b)).encode() + b"\0" + b
                        ).hexdigest(),
                        "mode": "100755"
                        if stat.S_IMODE(p.stat().st_mode) == 0o755
                        else "100644",
                    }
                )
        put(self.private / "controller.json", manifest)
        (self.private / "controller.json").chmod(0o644)
        target = self.fixture.target
        base = self.parent.with_suffix("")
        put(
            self.private / "target-containers.json",
            [self.world.row(role) for role in config.RUNTIME_ROLE_NAMES],
        )
        original_context = json.loads(original)
        if original_context.get("off_worker_before"):
            projection = original_context["off_worker_before"]
            from runtime_release.legacy import container_identity

            projection.setdefault(
                "target_services",
                {
                    role: {
                        **container_identity(self.world.row(role)),
                        "created": self.world.row(role)["Created"],
                        "host_config_sha256": sha256(
                            canonical_bytes(self.world.row(role)["HostConfig"])
                        ),
                    }
                    for role in ROLES
                },
            )
        else:
            from runtime_release.legacy import container_identity

            def bound(row):
                return {
                    **container_identity(row),
                    "created": row["Created"],
                    "host_config_sha256": sha256(canonical_bytes(row["HostConfig"])),
                }

            rows = json.loads((self.private / "before.json").read_text())
            byrole = {
                r["Config"]["Labels"]["com.docker.compose.service"]: r for r in rows
            }
            bindings = json.loads((self.private / "bindings.json").read_text())
            projection = {
                "worker": bound(byrole["proxmox-refresh-worker"]),
                "data": {r: bound(byrole[r]) for r in DATA},
                "db": {
                    "bindings": bindings["binding_rows"],
                    "leases": bindings["history"]["leases"],
                },
                "target_services": {r: bound(self.world.row(r)) for r in ROLES},
            }
        put(self.private / "before-projection.json", projection)
        self.a = {
            "contract": CONTRACT,
            "approved_by": "PM",
            "operation_id": self.plan.operation_id,
            "environment": "synthetic",
            "registry_root": str(self.app.registry_root),
            "business_source": "b" * 40,
            "controller": {
                "controller_root": str(SOURCE),
                "controller_source": "c" * 40,
                "controller_manifest": str(self.private / "controller.json"),
                "controller_manifest_sha256": sha256(
                    (self.private / "controller.json").read_bytes()
                ),
            },
            "parent": ref(self.private / "unknown.raw"),
            "plan": ref(self.private / "plan.json"),
            "cli_caller": ref(self.private / "apply-caller.json"),
            "cli_exit": ref(self.private / "apply-exit.json"),
            "current": ref(self.app.store.pointer_path),
            "active": ref(self.app.store.active_selection_path),
            "owner": ref(self.app.registry_root / "owner/current.json"),
            "host": ref(self.app.registry_root / "host-runtime.json"),
            "source_env": ref(self.fixture.old / ".env"),
            "target_env": ref(target / ".env"),
            "target_compose": ref(target / "docker-compose.yml"),
            "configured": ref(target / "config/CONFIGURED.json"),
            "materials": {
                k: ref(target / n)
                for k, n in {
                    "version": "VERSION.json",
                    "manifest": "MANIFEST-SHA256.txt",
                    "images": "offline-images/MANIFEST.json",
                    "jar": "test.jar",
                }.items()
            },
            "before_containers": ref(self.private / "before.json"),
            "target_containers": ref(self.private / "target-containers.json"),
            "before_projection": ref(self.private / "before-projection.json"),
            "bindings": ref(self.private / "bindings.json"),
            "native_files": {
                p.relative_to(base).as_posix(): sha256(p.read_bytes())
                for folder in ("native-control-captures", "service-calls")
                for p in (base / folder).rglob("*")
                if p.is_file() and "off-worker-native" not in p.parts
            },
        }
        # Only the original seven-service up's raw files belong to native_files.
        original_context = json.loads(original)
        stage_calls = {
            i["call_id"]
            for i in original_context.get("service_action_intents", [])
            if "--no-start" in i["argv"]
        }
        self.a["native_files"] = {
            k: v
            for k, v in self.a["native_files"].items()
            if not any("/" + c + "/" in k for c in stage_calls)
        }
        put(self.private / "approval.json", self.a)

    def test_ordinary_off_cross_source_keeps_data_and_creates_worker_once(self):
        result = self.command("apply")
        self.assertEqual(result["status"], "COMPLETE", result)
        self.assertEqual(self.world.state()["actions"], ["disable", "up", "stage"])
        j = json.loads(self.parent.read_text())
        self.assertTrue(j["off_worker_staged"]["never_started"])
        self.assertEqual(j["admission_before"], False)
        self.assertEqual(self.app.store.current().revision, "r2")

    @unittest.skipUnless(
        os.environ.get("REMOTEOPS_OFF_FROZEN_TOOLS"), "exact frozen S tools required"
    )
    def test_frozen_missing_step_and_explicit_new_process_repair(self):
        result = self.command("apply", frozen=True)
        self.assertEqual(result["status"], "UNKNOWN")
        j = json.loads(self.parent.read_text())
        self.assertEqual(j["detail"], "CONTROL_OFF_STATE_CHANGED")
        self.assertTrue(
            all(
                j["activation_receipt"][k]
                for k in (
                    "source_verified",
                    "images_verified",
                    "schema_verified",
                    "dependencies_verified",
                    "healthy",
                )
            )
        )
        self.assertEqual(self.world.state()["actions"], ["disable", "up"])
        self.approval()
        self.assertEqual(self.command("resume")["status"], "UNKNOWN")
        self.assertEqual(self.command("repair")["status"], "COMPLETE")
        self.assertEqual(self.world.state()["actions"], ["disable", "up", "stage"])
        self.assertEqual(
            (
                self.parent.with_suffix("") / "off-worker-recovery/original-unknown.raw"
            ).read_bytes(),
            self.original,
        )
        state = self.world.state()
        state.update(on=True, worker=True, activity=True)
        put(self.root / "world.json", state)
        before = {
            p: (p.read_bytes(), p.stat().st_mtime_ns)
            for p in self.app.registry_root.rglob("*")
            if p.is_file()
        }
        self.assertEqual(self.command("repair")["status"], "COMPLETE")
        self.assertEqual(
            before,
            {
                p: (p.read_bytes(), p.stat().st_mtime_ns)
                for p in self.app.registry_root.rglob("*")
                if p.is_file()
            },
        )
        parent_before = self.parent.read_bytes()
        (self.parent.with_suffix("") / "off-worker-native/stdout.bin").write_bytes(
            b"corrupt-stage-stream"
        )
        self.command("repair", expect=1)
        self.assertEqual(self.parent.read_bytes(), parent_before)
        self.assertEqual(self.world.state()["actions"], ["disable", "up", "stage"])

    def test_native_completed_parent_receipt_lost_does_not_recreate(self):
        result = self.command("apply", fault="stage-parent")
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertEqual(self.world.state()["actions"], ["disable", "up", "stage"])
        self.approval()
        self.assertEqual(self.command("repair")["status"], "COMPLETE")
        self.assertEqual(self.world.state()["actions"], ["disable", "up", "stage"])

    def test_completion_written_parent_return_lost_new_process(self):
        result = self.command("apply", fault="completion-after")
        self.assertIn(result["status"], ("UNKNOWN", "FINALIZATION_PENDING"))
        self.assertEqual(self.command("resume")["status"], "COMPLETE")
        self.assertEqual(self.world.state()["actions"], ["disable", "up", "stage"])

    def test_shared_owner_effects_active_current_write_boundaries(self):
        for fault in (
            "owner-after",
            "effects-after",
            "active-after",
            "pointer-before",
            "pointer-after",
        ):
            with self.subTest(fault=fault):
                case = OrdinaryOffWorkerTests(
                    "test_ordinary_off_cross_source_keeps_data_and_creates_worker_once"
                )
                case.setUp()
                try:
                    case.command(
                        "apply",
                        fault=fault,
                        expect=77
                        if fault in ("active-after", "pointer-before", "pointer-after")
                        else 0,
                    )
                    self.assertEqual(case.command("resume")["status"], "COMPLETE")
                    self.assertEqual(
                        case.world.state()["actions"], ["disable", "up", "stage"]
                    )
                finally:
                    case.doCleanups()

    @unittest.skipUnless(
        os.environ.get("REMOTEOPS_OFF_FROZEN_TOOLS"), "exact frozen S tools required"
    )
    def test_explicit_repair_owner_active_current_prefixes(self):
        for fault in ("owner-after", "active-after", "pointer-after"):
            with self.subTest(fault=fault):
                case = OrdinaryOffWorkerTests(
                    "test_ordinary_off_cross_source_keeps_data_and_creates_worker_once"
                )
                case.setUp()
                try:
                    case.command("apply", frozen=True)
                    case.approval()
                    case.command(
                        "repair",
                        fault=fault,
                        expect=77 if fault != "owner-after" else 0,
                    )
                    self.assertEqual(case.command("repair")["status"], "COMPLETE")
                    self.assertEqual(
                        case.world.state()["actions"], ["disable", "up", "stage"]
                    )
                    self.assertEqual(
                        (
                            case.parent.with_suffix("")
                            / "off-worker-recovery/original-unknown.raw"
                        ).read_bytes(),
                        case.original,
                    )
                finally:
                    case.doCleanups()

    def test_missing_or_unknown_native_stage_result_never_recreates(self):
        self.command("apply", fault="stage-parent")
        self.approval()
        path = self.parent.with_suffix("") / "off-worker-native/result.json"
        raw = path.read_bytes()
        for value in (
            None,
            {**json.loads(raw), "exit": 1},
            {**json.loads(raw), "exit": False},
            {**json.loads(raw), "timeout": True},
        ):
            if value is None:
                path.unlink()
            else:
                put(path, value)
            self.command("repair", expect=1)
            self.assertEqual(self.parent.read_bytes(), self.original)
            self.assertEqual(self.world.state()["actions"], ["disable", "up", "stage"])
            path.write_bytes(raw)

    @unittest.skipUnless(
        os.environ.get("REMOTEOPS_OFF_FROZEN_TOOLS"), "exact frozen S tools required"
    )
    def test_approval_pointer_native_and_activity_drift_rejected(self):
        self.command("apply", frozen=True)
        self.approval()
        for key in ("business_source", "operation_id"):
            old = self.a[key]
            self.a[key] = "wrong"
            put(self.private / "approval.json", self.a)
            self.command("repair", expect=1)
            self.a[key] = old
        put(self.private / "approval.json", self.a)
        state = self.world.state()
        state["activity"] = True
        put(self.root / "world.json", state)
        self.command("repair", expect=1)
        self.assertEqual(self.parent.read_bytes(), self.original)
        state["activity"] = False
        state["data_changed"] = True
        put(self.root / "world.json", state)
        self.command("repair", expect=1)
        self.assertEqual(self.parent.read_bytes(), self.original)
        state["data_changed"] = False
        state["api_recreated"] = True
        put(self.root / "world.json", state)
        self.command("repair", expect=1)
        self.assertEqual(self.parent.read_bytes(), self.original)
        self.assertEqual(self.world.state()["actions"], ["disable", "up"])


class OffWorkerP2Tests(OrdinaryOffWorkerTests):
    """Only the two review findings; inherited matrices are not selected here."""

    def prefix(self, fault):
        self.command("apply", fault="before-stage")
        self.approval()
        self.command("repair", fault=fault, expect=77)

    def later_on(self):
        # A later authorized configuration is an external fixture fact. Use the
        # real revision/CAS store; do not call a live historical verifier.
        from runtime_release.application import RuntimeApplication

        revision = self.app.store.read_revision("r2")
        values = dict(revision.values)
        values["APP_FEISHU_SYNC_INTERVAL_SECONDS"] = "301"
        later = config.ConfigRevision.from_values(
            "later-r3",
            "synthetic",
            revision.source,
            values,
            role_values=revision.role_values,
            capability_rules=revision.capability_rules,
            pve_host_mapping=revision.pve_host_mapping,
        )
        self.app.store._write_immutable_revision(later)
        env = config._render_env_text({**values, KEY: "true"}).encode()
        (self.fixture.target / ".env").write_bytes(env)
        owner = RuntimeApplication._completion_owner_payload(
            replace(
                self.plan,
                target_revision="later-r3",
                operation_id="22222222-2222-4222-8222-222222222222",
            ),
            self.fixture.target,
            env,
            True,
        )
        put(self.app.registry_root / "owner/current.json", owner)
        self.app.store.publish(base_revision="r2", revision=later)
        active = self.app.store.read_active_selection()
        active["config_revision_at_selection"] = later.revision
        self.app.store.write_active_selection(active)
        state = self.world.state()
        state.update(on=True, worker=True, activity=True)
        put(self.root / "world.json", state)

    def test_p2_terminal_requires_complete_immutable_pair(self):
        self.prefix("metadata-before")
        stage = json.loads(self.parent.read_bytes())
        flags = (
            "external_effects_confirmed",
            "effect_completed",
            "active_published",
            "current_published",
        )
        corruptions = [("effect-type", value) for value in (1, "true", True)]
        corruptions += [("publish-type", 1), ("phase", "COMMITTED")]
        for kind, value in corruptions:
            with self.subTest(stage_only=kind, value=value):
                forged = {
                    **stage,
                    "status": "COMPLETE",
                    "phase": "COMPLETE",
                    **dict.fromkeys(flags, True),
                }
                if kind == "effect-type":
                    forged["effect_completed"] = value
                if kind == "publish-type":
                    forged["active_published"] = value
                if kind == "phase":
                    forged["phase"] = value
                put(self.parent, forged)
                before = self.parent.read_bytes()
                self.command("repair", expect=1)
                self.assertEqual(self.parent.read_bytes(), before)
                self.assertEqual(
                    self.world.state()["actions"], ["disable", "up", "stage"]
                )
        put(self.parent, stage)
        self.assertEqual(self.command("repair")["status"], "COMPLETE")
        self.later_on()
        self.assertEqual(self.command("repair")["status"], "COMPLETE")
        owned = (
            self.app.registry_root
            / "owner"
            / ("owned-" + self.plan.operation_id + ".json")
        )
        effects = self.parent.with_suffix("") / "effects.json"
        original = {owned: owned.read_bytes(), effects: effects.read_bytes()}
        cases = [
            ("missing-owner", owned, None),
            ("missing-effects", effects, None),
            ("owner-type", owned, lambda x: x.update(completed=1)),
            ("owner-raw", owned, lambda x: x.update(raw_sha256="0" * 64)),
            ("effects-scope", effects, lambda x: x.update(target_revision="wrong")),
            ("effects-digest", effects, lambda x: x.update(compose_sha256="0" * 64)),
            (
                "effects-off",
                effects,
                lambda x: x["control_observation"].update(db_enabled=True),
            ),
            (
                "effects-capability",
                effects,
                lambda x: x["control_observation"].update(env_enabled=False),
            ),
        ]
        for label, path, change in cases:
            with self.subTest(completion_pair=label):
                if change is None:
                    path.unlink()
                else:
                    value = json.loads(original[path])
                    change(value)
                    put(path, value)
                before = self.parent.read_bytes()
                self.command("repair", expect=1)
                self.assertEqual(self.parent.read_bytes(), before)
                self.assertEqual(
                    self.world.state()["actions"], ["disable", "up", "stage"]
                )
                path.write_bytes(original[path])
        self.assertEqual(self.command("repair")["status"], "COMPLETE")

    def test_p2_bound_native_drift_precedes_stage_and_metadata(self):
        for fault, actions in [
            ("bound-before-stage", ["disable", "up"]),
            ("metadata-before", ["disable", "up", "stage"]),
        ]:
            with self.subTest(prefix=fault):
                case = OffWorkerP2Tests(
                    "test_p2_bound_native_drift_precedes_stage_and_metadata"
                )
                case.setUp()
                try:
                    case.prefix(fault)
                    capture = next(
                        p
                        for p in (
                            case.parent.with_suffix("") / "native-control-captures"
                        ).iterdir()
                    )
                    path = capture / "stdout.private"
                    path.write_bytes(path.read_bytes() + b"\nchanged\n")
                    before = case.parent.read_bytes()
                    case.command("repair", expect=1)
                    self.assertEqual(case.parent.read_bytes(), before)
                    self.assertEqual(case.world.state()["actions"], actions)
                finally:
                    case.doCleanups()

    def test_p2_unchanged_bound_prefix_completes_once_and_later_on(self):
        self.prefix("bound-before-stage")
        self.assertEqual(self.command("repair")["status"], "COMPLETE")
        self.later_on()
        before = {
            p: (p.read_bytes(), p.stat().st_mtime_ns)
            for p in self.app.registry_root.rglob("*")
            if p.is_file()
        }
        self.assertEqual(self.command("repair")["status"], "COMPLETE")
        self.assertEqual(
            before,
            {
                p: (p.read_bytes(), p.stat().st_mtime_ns)
                for p in self.app.registry_root.rglob("*")
                if p.is_file()
            },
        )
        self.assertEqual(self.world.state()["actions"], ["disable", "up", "stage"])


def child(path):
    from runtime_release.deploy_confirmation import caller

    request = json.loads(path.read_text())
    root = Path(request["root"])
    world = World(root)
    world.fault = request["fault"]
    action = request["action"]
    operation = request["operation"]
    argv = [
        "--registry-root",
        str(root / "registry"),
        "--environment",
        "synthetic",
        "--version-directory",
        str(root / "target"),
    ]
    if action == "apply":
        put(root / "private/apply-caller.json", caller())
        argv += ["deploy", "apply", "--plan", str(root / "private/plan.json")]
    else:
        argv += ["deploy", "resume", "--operation-id", operation]
        if action == "repair":
            argv += ["--off-worker-approval", str(root / "private/approval.json")]
    errors = []

    def trace(frame, event, arg):
        if event == "exception" and "runtime_release" in frame.f_code.co_filename:
            e = arg[1]
            errors.append(
                [
                    Path(frame.f_code.co_filename).name,
                    frame.f_code.co_name,
                    frame.f_lineno,
                    type(e).__name__,
                    str(e),
                ]
            )
            del errors[:-12]
        return trace

    sys.settrace(trace)
    with world.install():
        result = main(argv)
    sys.settrace(None)
    put(root / "private/debug.json", errors)
    if action == "apply":
        put(root / "private/apply-exit.json", {"exit": result})
    raise SystemExit(result)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--child":
        child(Path(sys.argv[2]))
    unittest.main()
