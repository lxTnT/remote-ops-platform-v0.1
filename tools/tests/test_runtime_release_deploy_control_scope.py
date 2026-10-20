"""Real ordinary deploy scope/observer/tail; external Docker/DB/material are synthetic.

No observe/completion/store/lock method is replaced on the target.  Tiny source
layouts replace full release archives; daemon/status/control replies are finite
synthetic IO, and the normal SDK owns journals, active, effects, owner and CAS.
"""

import json
import os
import sys
import tempfile
import unittest
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
from runtime_release import config
from runtime_release.application import RuntimeApplication
from runtime_release.core import ReleaseError, atomic_write, canonical_bytes, sha256
from runtime_release.legacy import LegacyRuntimeReader, MigrationRuntime
from runtime_release.operations import ActionOutcome, FakeActionAdapter, SubprocessActionAdapter
from test_runtime_release_config import actual_env_text, role_snapshots

KEY = config.CONTROLLED_CAPABILITY_KEY
GATE = Path("/var/lib/remote-ops/proxmox-refresh-control/inflight.json")


@unittest.skipUnless(
    os.name == "posix" and os.geteuid() == 0,
    "real root-owned journals and SDK locks require isolated root Linux",
)
class DeployControlScopeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.registry = self.root / "registry"
        self.registry.mkdir(mode=0o700)
        self.old, self.target = self.root / "old", self.root / "target"
        self.sources = {self.old: "a" * 40, self.target: "b" * 40}
        env_values = config.parse_env(actual_env_text())
        env_values["COMPOSE_PROJECT_NAME"] = "synthetic"
        self.env_text = "".join(f"{key}={env_values[key]}\n" for key in sorted(env_values))
        for root, source in self.sources.items():
            root.mkdir(mode=0o700)
            (root / "VERSION.json").write_text("{}")
            (root / "SOURCE-COMMIT.txt").write_text(source)
            (root / ".env").write_text(self.env_text)
            (root / ".env").chmod(0o600)
            (root / "docker-compose.yml").write_text("services: {}\n")
            (root / "docker-compose.yml").chmod(0o600)
            (root / "offline-images").mkdir()
            (root / "offline-images/MANIFEST.json").write_bytes(
                canonical_bytes([{"image": "synthetic", "image_id": "sha256:" + "d" * 64}])
            )
        self.world = {"on": True, "worker": True, "root": self.old, "source": "a" * 40}
        self.actions = []
        self.backend_overrides = {}
        self.worker_overrides = None
        self.status_bad = False
        self.gate_present = False
        self.bad_drain = False
        self.enable_unknown = False
        self.control_reads = 0
        self.fake_old = FakeActionAdapter(db_enabled=True, env_enabled=True)
        original_disable, original_up = self.fake_old.disable, self.fake_old.up

        def disable(**kwargs):
            self.actions.append("disable")
            self.world.update(on=False, worker=False)
            return original_disable(**kwargs)

        def up(*args, **kwargs):
            self.actions.append("up")
            self.world.update(root=self.target, source="b" * 40, worker=True)
            return original_up(*args, **kwargs)

        self.fake_old.disable, self.fake_old.up = disable, up
        self.app = RuntimeApplication(
            self.registry,
            "synthetic",
            self.target,
            adapter=self.fake_old,
            material_verifier=self.material,
        )
        self.app.engine.high_lock_path = self.root / "high.lock"
        self.app.engine.control_lock_path = self.root / "control.lock"
        self.revisions = {}
        for name, root in [("r1", self.old), ("r2", self.target)]:
            source = config.SourceIdentity(str(root), self.sources[root], "c" * 64)
            draft = config.import_actual(
                self.env_text,
                environment="synthetic",
                source=source,
                role_values=role_snapshots(actual=True),
            )
            revision = config.ConfigRevision.from_draft(
                name, draft, parent_revision="r1" if name == "r2" else None
            )
            self.revisions[name] = revision
        self.app.store.bootstrap(self.revisions["r1"])
        self.app.store._write_immutable_revision(self.revisions["r2"])
        self.app.store.write_active_selection(
            {
                "source_commit": "a" * 40,
                "version_root": str(self.old),
                "config_revision_at_selection": "r1",
            }
        )
        configured = {
            "status": "CONFIGURED",
            "target_revision": "r2",
            "revision_fingerprint": self.revisions["r2"].fingerprint,
        }
        (self.target / "config").mkdir()
        atomic_write(
            self.target / "config/CONFIGURED.json", canonical_bytes(configured), mode=0o600
        )
        self.plan = self.app.engine.plan_deployment(
            target_revision="r2",
            base_revision="r1",
            version_root=str(self.target),
            source_commit="b" * 40,
            services=("api", "proxmox-refresh-worker"),
            metadata={
                "profile": "ordinary",
                "previous_version_root": str(self.old),
                "previous_source_commit": "a" * 40,
                "target_env_sha256": sha256((self.target / ".env").read_bytes()),
                "target_compose_sha256": sha256((self.target / "docker-compose.yml").read_bytes()),
            },
        )
        self.app._injected_adapter = None
        self.native = SubprocessActionAdapter(
            root=self.target,
            project="synthetic",
            control_script=self.target / "unused",
            scoped_on_observer=self.app._observe_rc5_on,
        )
        self.native._control = self.control_io
        self.native.validate_deployment = self.deployment_io
        self.app._build_adapter = lambda root: (self.native, "synthetic")
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(
            patch.object(
                LegacyRuntimeReader,
                "run",
                lambda _reader, argv, **kwargs: self.docker_io(argv, **kwargs),
            )
        )
        self.stack.enter_context(
            patch.object(MigrationRuntime, "rendered", lambda external: self.rendered(external))
        )
        # No host gate directory or business file is used by this synthetic fixture.
        from runtime_release import application

        trusted = application._trusted_directory
        lexists = os.path.lexists
        self.stack.enter_context(
            patch(
                "runtime_release.application._trusted_directory",
                lambda path, **kw: (
                    path if path in (GATE.parent, GATE.parent.parent) else trusted(path, **kw)
                ),
            )
        )
        self.stack.enter_context(
            patch(
                "runtime_release.application.os.path.lexists",
                lambda path: self.gate_present if Path(path) == GATE else lexists(path),
            )
        )

    def material(self, root, *, expected_source=None):
        source = (root / "SOURCE-COMMIT.txt").read_text()
        if expected_source is not None and source != expected_source:
            raise ReleaseError("SOURCE_COMMIT_MISMATCH")
        return SimpleNamespace(
            layout=SimpleNamespace(root=root, source_commit=source), version_record={}
        )

    def rendered(self, _external):
        return {
            "services": {
                role: {
                    "image": "synthetic",
                    "command": ["python"],
                    "environment": {KEY: "true"} if role == "proxmox-refresh-worker" else {},
                }
                for role in ("api", "proxmox-refresh-worker")
            },
            "networks": {},
        }

    def row(self, role):
        running = role == "api" or self.world["worker"]
        row = {
            "Id": ("e" if role == "api" else "f") * 64,
            "Image": "sha256:" + "d" * 64,
            "Config": {
                "Image": "synthetic",
                "Env": [KEY + "=true"] if role == "proxmox-refresh-worker" else [],
                "Cmd": ["python"],
                "Entrypoint": None,
                "Labels": {
                    "com.docker.compose.project": "synthetic",
                    "com.docker.compose.service": role,
                    "org.opencontainers.image.revision": self.world["source"],
                    "com.docker.compose.project.working_dir": str(self.world["root"]),
                    "com.docker.compose.project.config_files": str(
                        self.world["root"] / "docker-compose.yml"
                    ),
                },
            },
            "State": {
                "Status": "running" if running else "exited",
                "Running": running,
                "Pid": 123 if running else 0,
                "Paused": False,
                "Restarting": False,
                "OOMKilled": False,
                "Health": {"Status": "healthy"},
                "StartedAt": "synthetic",
            },
            "Created": "synthetic",
            "Mounts": [],
            "NetworkSettings": {"Networks": {}},
            "RestartCount": 0,
        }
        if role == "proxmox-refresh-worker" and self.worker_overrides:
            self.worker_overrides(row)
        return row

    def docker_io(self, argv, **_kwargs):
        if argv[:2] == ["docker", "ps"]:
            role = argv[-1].rsplit("=", 1)[1]
            self.assertIn(role, ("api", "proxmox-refresh-worker"))
            return ((("e" if role == "api" else "f") * 64) + "\n").encode()
        if argv[:2] == ["docker", "inspect"]:
            return canonical_bytes(
                [self.row("api" if argv[2] == "e" * 64 else "proxmox-refresh-worker")]
            )
        if argv[:3] == ["docker", "image", "inspect"]:
            return canonical_bytes([{"Id": "sha256:" + "d" * 64, "Config": {}}])
        self.assertEqual(argv[:3], ["docker", "exec", "e" * 64])
        self.assertIn("status,drain_snapshot", argv[6])
        self.assertNotIn("commit()", argv[6])
        self.control_reads += 1
        on = self.world["on"]
        control = {
            "enabled": on,
            "schema_ok": True,
            "db_time_ok": True,
            "time_block": False,
            "circuit_active": False,
            "owner_present": False,
            "claim_active": False,
            "pending_present": False,
            **self.backend_overrides,
        }
        return canonical_bytes(
            {
                "control": control,
                "drain": [
                    "CONFIRMED_TRUE" if on else "CONFIRMED_FALSE",
                    "UNKNOWN" if self.bad_drain else "BLOCKED" if on else "CONFIRMED",
                ],
            }
        )

    def control_io(self, action, **_kwargs):
        if action == "enable":
            self.assertEqual(self.app.store.current().revision, "r1")
            self.assertEqual(self.app.store.read_active_selection()["source_commit"], "b" * 40)
            self.actions.append("enable")
            self.world["on"] = True
            if self.enable_unknown:
                return ActionOutcome("UNKNOWN", "SYNTHETIC_ENABLE_LOST_RETURN")
            return ActionOutcome("PASS", "ENABLE_CONFIRMED")
        self.assertEqual(action, "status")
        return ActionOutcome(
            "PASS",
            "STATUS_OK",
            fields={
                "RESULT": "FAIL" if self.status_bad else "PASS",
                "FENCE_STATE": "CONFIRMED_TRUE" if self.world["on"] else "CONFIRMED_FALSE",
            },
        )

    def deployment_io(self, plan, phase):
        # Full release/daemon/H checks are external fixture facts, separate from
        # the real target factory, observe path and ordinary completion publisher.
        valid = plan.source_commit == "b" * 40 and Path(plan.version_root) == self.target
        if phase == "after":
            valid = valid and self.world["source"] == "b" * 40 and self.world["root"] == self.target
        return ActionOutcome(
            "PASS" if valid else "UNKNOWN",
            "SYNTHETIC_DEPLOYMENT_CHECK",
            fields={
                key: valid
                for key in (
                    "source_verified",
                    "images_verified",
                    "schema_verified",
                    "dependencies_verified",
                    "healthy",
                )
            },
        )

    def finish(self):
        result = self.app.apply(self.plan)
        self.assertEqual(
            result["status"],
            "COMPLETE",
            (result, getattr(self.native, "last_observation_evidence", None)),
        )
        self.assertEqual(self.actions, ["disable", "up", "enable"])
        self.assertGreaterEqual(self.control_reads, 3)
        self.assertEqual(self.native.deploy_operation_plan, self.plan)
        self.assertEqual(self.app.store.current().revision, "r2")
        owner = json.loads((self.app.registry_root / "owner/current.json").read_text())
        self.assertEqual(owner["source_commit"], "b" * 40)
        self.assertTrue(owner["trusted"] and owner["completed"] and owner["accepted"])
        self.assertEqual(
            (
                self.app.registry_root / "owner" / ("owned-" + self.plan.operation_id + ".json")
            ).read_bytes(),
            (self.app.registry_root / "owner/current.json").read_bytes(),
        )
        return result

    def test_real_application_factory_observer_and_normal_tail_complete_on_upgrade(self):
        self.finish()
        self.assertEqual(self.native.last_observation_evidence["kind"], "deploy")
        self.assertEqual(
            self.native.last_observation_evidence["operation_id"], self.plan.operation_id
        )

    def test_unknown_enable_is_not_replayed(self):
        self.enable_unknown = True
        self.assertEqual(self.app.apply(self.plan)["status"], "UNKNOWN")
        counts = list(self.actions)
        self.assertEqual(self.app.engine.resume(self.plan.operation_id).status, "UNKNOWN")
        self.assertEqual(self.actions, counts)

    def test_current_metadata_failure_resumes_without_replaying_effects(self):
        from runtime_release import config as module

        original = module.atomic_write
        pointer = self.app.store.pointer_path

        def interrupted(path, *args, **kwargs):
            if path == pointer:
                raise ReleaseError("SYNTHETIC_CAS_INTERRUPTED")
            return original(path, *args, **kwargs)

        # Store writer is captured at construction; replace only the finite IO.
        self.app.store._writer = interrupted
        result = self.app.apply(self.plan)
        self.assertEqual(result["status"], "FINALIZATION_PENDING", result)
        self.app.store._writer = original
        self.assertEqual(self.app.engine.resume(self.plan.operation_id).status, "COMPLETE")
        self.assertEqual(self.actions, ["disable", "up", "enable"])

    def test_deploy_scope_and_fresh_control_facts_fail_closed(self):
        self.finish()
        before = {path: path.read_bytes() for path in self.app.registry_root.rglob("*.json")}
        baseline = self.plan
        scope_changes = {
            "kind": {"kind": "config"},
            "operation": {"operation_id": "1" * 8 + "-1111-1111-1111-" + "1" * 12},
            "environment": {"environment": "other"},
            "project": {"project": "other"},
            "root": {"version_root": str(self.old)},
            "source": {"source_commit": "a" * 40},
            "base": {"base_revision": "missing"},
            "target": {"target_revision": "r1"},
            "schema": {"metadata": {**baseline.metadata, "schema_transition": True}},
            "legacy": {"metadata": {**baseline.metadata, "profile": "legacy-supersession"}},
        }
        for name, changes in scope_changes.items():
            with self.subTest(scope=name):
                self.native.deploy_operation_plan = replace(baseline, **changes)
                self.assertIsNone(self.native.observe().db_enabled)
        self.native.deploy_operation_plan = baseline
        with patch.object(
            self.app.store, "current", return_value=SimpleNamespace(revision="third")
        ):
            self.assertIsNone(self.native.observe().db_enabled)
        source_file = self.target / "SOURCE-COMMIT.txt"
        source_raw = source_file.read_bytes()
        try:
            source_file.write_text("a" * 40)
            self.assertIsNone(self.native.observe().db_enabled)
        finally:
            source_file.write_bytes(source_raw)
        for name in (".env", "docker-compose.yml"):
            path = self.target / name
            raw = path.read_bytes()
            try:
                path.write_bytes(raw + b"\n# synthetic external drift\n")
                self.assertIsNone(self.native.observe().db_enabled)
            finally:
                path.write_bytes(raw)
        for key, value in [
            ("enabled", False),
            ("schema_ok", False),
            ("db_time_ok", False),
            ("time_block", True),
            ("circuit_active", True),
            ("owner_present", True),
            ("claim_active", True),
            ("pending_present", True),
        ]:
            with self.subTest(backend=key):
                self.backend_overrides = {key: value}
                self.assertIsNone(self.native.observe().db_enabled)
        self.backend_overrides = {}
        for name in ("status_bad", "gate_present", "bad_drain"):
            with self.subTest(fact=name):
                setattr(self, name, True)
                self.assertIsNone(self.native.observe().db_enabled)
                setattr(self, name, False)
        for mutate in (
            lambda row: row["Config"]["Labels"].update(
                {"org.opencontainers.image.revision": "a" * 40}
            ),
            lambda row: row["State"]["Health"].update(Status="unhealthy"),
            lambda row: row["State"].update(Running=False, Pid=0),
            lambda row: (
                row["HostConfig"].update(ExtraHosts=["unexpected=192.0.2.1"])
                if "HostConfig" in row
                else row.update(HostConfig={"ExtraHosts": ["unexpected=192.0.2.1"]})
            ),
        ):
            self.worker_overrides = mutate
            self.assertIsNone(self.native.observe().db_enabled)
        self.worker_overrides = None
        self.assertEqual({path: path.read_bytes() for path in before}, before)
        self.assertEqual(self.actions, ["disable", "up", "enable"])

    def test_config_schema_and_legacy_target_factory_keep_their_existing_scope(self):
        config_plan = replace(self.plan, kind="config")
        self.app._target_adapter(config_plan)
        self.assertIs(self.native.config_operation_plan, config_plan)
        self.assertIsNone(self.native.deploy_operation_plan)
        schema = replace(
            self.plan, metadata={**self.plan.metadata, "schema_transition": {"version": 1}}
        )
        self.app._target_adapter(schema)
        self.assertEqual(self.native.config_operation_plan, replace(schema, kind="config"))
        self.assertIsNone(self.native.deploy_operation_plan)
        legacy = replace(self.plan, metadata={**self.plan.metadata, "profile": "legacy-migrate"})
        self.app._target_adapter(legacy)
        self.assertIsNone(self.native.deploy_operation_plan)
        self.assertIsNone(self.native.config_operation_plan)

    def test_off_running_worker_is_not_accepted_as_stopped(self):
        self.finish()
        self.world["on"] = False
        self.assertIsNone(self.native.observe().db_enabled)
        self.world["worker"] = False
        observed = self.native.observe()
        self.assertIs(observed.db_enabled, False)
        self.assertEqual(observed.worker_state, "STOPPED")
