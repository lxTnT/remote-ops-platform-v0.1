from __future__ import annotations

import json
import os
import tempfile
import unittest
import sys
import uuid
from pathlib import Path
from unittest.mock import patch

TOOLS = Path(__file__).parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

from runtime_release.operations import (  # noqa: E402
    ControlObservation,
    FakeActionAdapter,
    LegacySubprocessActionAdapter,
    OperationEngine,
    OperationError,
    SubprocessActionAdapter,
)
from runtime_release.locks import HeldLock  # noqa: E402


@unittest.skipUnless(
    os.name == "posix", "journal durability gate requires POSIX directory fsync"
)
class OperationTests(unittest.TestCase):
    def _engine(self, root: Path, adapter: FakeActionAdapter | None = None):
        return OperationEngine(
            root=root,
            environment="test",
            project="synthetic",
            adapter=adapter or FakeActionAdapter(),
            high_lock_path=root / "high.lock",
            control_lock_path=root / "control.lock",
        )

    def test_plan_is_read_only_and_rejects_unknown_drain(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            engine = self._engine(root)
            with self.assertRaisesRegex(OperationError, "DRAIN_POLICY_UNKNOWN"):
                engine.plan_config(
                    target_revision="r2",
                    need_drain=("mystery",),
                )
            self.assertEqual(list(root.iterdir()), [])

    def test_plan_rejects_missing_runtime_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            engine = self._engine(Path(directory))
            with self.assertRaisesRegex(OperationError, "VERSION_ROOT_INVALID"):
                engine.plan_config(target_revision="r2")

    def test_private_plan_artifact_does_not_block_operation_gate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            engine = self._engine(root)
            engine.journal_dir.mkdir(parents=True)
            artifact = engine.journal_dir / "config-plan.json"
            artifact.write_text(
                json.dumps({"status": "PLANNED", "plan_id": "synthetic"}),
                encoding="utf-8",
            )
            artifact.chmod(0o600)
            plan = engine.plan_config(
                target_revision="r2",
                version_root=str(root / "v1"),
                source_commit="a" * 40,
            )
            self.assertEqual(plan.target_revision, "r2")

    def test_corrupt_uuid_journal_blocks_new_operation_and_has_safe_status_identity(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            engine = self._engine(root)
            engine.journal_dir.mkdir(parents=True)
            operation_id = str(uuid.uuid4())
            corrupt = engine.journal_dir / f"{operation_id}.json"
            corrupt.write_bytes(b"not-json\n")
            corrupt.chmod(0o600)
            with self.assertRaisesRegex(OperationError, "OPERATION_IN_PROGRESS"):
                engine.plan_config(
                    target_revision="r2",
                    version_root=str(root / "v1"),
                    source_commit="a" * 40,
                )
            status = engine.status()
            self.assertEqual(status["journal"]["operation_id"], operation_id)
            self.assertEqual(status["journal"]["status"], "UNKNOWN")
            self.assertEqual(status["journal"]["phase"], "UNKNOWN")

    def test_config_apply_captures_real_admission_and_restores_original_on(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            adapter = FakeActionAdapter(db_enabled=True, env_enabled=True)
            engine = self._engine(root, adapter)
            plan = engine.plan_config(
                target_revision="r2",
                version_root=str(root / "v1"),
                source_commit="a" * 40,
                need_drain=("pve",),
            )
            result = engine.apply(plan)
            self.assertEqual(result.status, "COMMITTED")
            self.assertIn("observe", adapter.calls)
            self.assertEqual(adapter.calls.count("disable"), 1)
            self.assertEqual(adapter.calls.count("enable"), 1)
            self.assertTrue(result.admission_before)

    def test_config_apply_from_off_does_not_enable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            adapter = FakeActionAdapter(db_enabled=False, env_enabled=False)
            engine = self._engine(root, adapter)
            plan = engine.plan_config(
                target_revision="r2",
                version_root=str(root / "v1"),
                source_commit="a" * 40,
                need_drain=("pve",),
            )
            result = engine.apply(plan)
            self.assertEqual(result.status, "COMMITTED")
            self.assertNotIn("enable", adapter.calls)
            self.assertFalse(adapter.db_enabled)

    def test_config_off_state_does_not_start_controlled_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            adapter = FakeActionAdapter(db_enabled=False, env_enabled=False)
            engine = self._engine(root, adapter)
            plan = engine.plan_config(
                target_revision="r2",
                version_root=str(root / "v1"),
                source_commit="a" * 40,
                services=("proxmox-refresh-worker", "api"),
                need_drain=("pve",),
            )
            result = engine.apply(plan)
            self.assertEqual(result.status, "COMMITTED")
            self.assertNotIn("enable", adapter.calls)
            self.assertEqual(adapter.service_argv[-1], "api")
            self.assertNotIn("proxmox-refresh-worker", adapter.service_argv)
            self.assertEqual(adapter.worker_state, "STOPPED")

    def test_on_state_worker_proof_failure_blocks_pointer_publication(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            class BadWorkerObservationAdapter(FakeActionAdapter):
                def observe(self):
                    observed = super().observe()
                    if self.db_enabled:
                        return ControlObservation(
                            env_enabled=observed.env_enabled,
                            db_enabled=observed.db_enabled,
                            worker_state="UNKNOWN",
                            admission=observed.admission,
                            inflight=observed.inflight,
                        )
                    return observed

            class Store:
                def __init__(self):
                    self.published = []

                def read_revision(self, revision):
                    return type("Revision", (), {"revision": revision})()

                def publish(self, *, base_revision, revision):
                    self.published.append((base_revision, revision.revision))

            adapter = BadWorkerObservationAdapter(db_enabled=True, env_enabled=True)
            store = Store()
            engine = OperationEngine(
                root=root,
                environment="test",
                project="synthetic",
                adapter=adapter,
                high_lock_path=root / "high.lock",
                control_lock_path=root / "control.lock",
                revision_store=store,
            )
            plan = engine.plan_config(
                target_revision="r2",
                version_root=str(root / "v1"),
                source_commit="a" * 40,
                need_drain=("pve",),
            )
            result = engine.apply(plan)
            self.assertEqual(result.status, "UNKNOWN")
            self.assertEqual(store.published, [])
            self.assertEqual(adapter.calls.count("enable"), 1)

    def test_unconnected_config_apply_preserves_existing_on_without_pve_observation(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            adapter = FakeActionAdapter(db_enabled=True, env_enabled=True)
            engine = self._engine(root, adapter)
            plan = engine.plan_config(
                target_revision="r2",
                version_root=str(root / "v1"),
                source_commit="a" * 40,
                need_drain=(),
            )
            result = engine.apply(plan)
            self.assertEqual(result.status, "COMMITTED")
            self.assertNotIn("disable", adapter.calls)
            self.assertNotIn("enable", adapter.calls)

    def test_real_config_diff_requires_paired_file_publication_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            adapter = FakeActionAdapter(db_enabled=True, env_enabled=True)
            engine = self._engine(root, adapter)
            plan = engine.plan_config(
                target_revision="r2",
                base_revision="r1",
                version_root=str(root / "v1"),
                source_commit="a" * 40,
                need_drain=(),
            )
            result = engine.apply(plan)
            self.assertEqual(result.status, "UNKNOWN")
            self.assertNotIn("disable", adapter.calls)

    def test_real_config_diff_calls_stage_then_publish_after_quiesce(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            adapter = FakeActionAdapter(db_enabled=True, env_enabled=True)
            phases: list[str] = []

            def publish(plan, phase):
                del plan
                phases.append(phase)
                if phase == "stage":
                    return {
                        "status": "PASS",
                        "fields": {"staged": True, "published": False},
                    }
                return {"status": "PASS", "fields": {"staged": True, "published": True}}

            engine = OperationEngine(
                root=root,
                environment="test",
                project="synthetic",
                adapter=adapter,
                high_lock_path=root / "high.lock",
                control_lock_path=root / "control.lock",
                file_publisher=publish,
            )
            plan = engine.plan_config(
                target_revision="r2",
                base_revision="r1",
                version_root=str(root / "v1"),
                source_commit="a" * 40,
                need_drain=(),
            )
            result = engine.apply(plan)
            self.assertEqual(result.status, "COMMITTED")
            self.assertEqual(phases, ["stage", "publish"])
            self.assertNotIn("disable", adapter.calls)

    def test_completion_receipt_failure_holds_pointer_publication(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            adapter = FakeActionAdapter(db_enabled=False, env_enabled=False)

            class Store:
                def __init__(self):
                    self.published = []

                def read_revision(self, revision):
                    return type("Revision", (), {"revision": revision})()

                def publish(self, *, base_revision, revision):
                    self.published.append((base_revision, revision.revision))

                def current(self):
                    return None

            store = Store()
            engine = OperationEngine(
                root=root,
                environment="test",
                project="synthetic",
                adapter=adapter,
                high_lock_path=root / "high.lock",
                control_lock_path=root / "control.lock",
                revision_store=store,
                completion_publisher=lambda _plan: {
                    "status": "UNKNOWN",
                    "code": "OWNER_RECEIPT_UNKNOWN",
                },
            )
            plan = engine.plan_config(
                target_revision="r2",
                version_root=str(root / "v1"),
                source_commit="a" * 40,
                need_drain=(),
            )
            result = engine.apply(plan)
            self.assertEqual(result.status, "FINALIZATION_PENDING")
            self.assertEqual(store.published, [])

    def test_unknown_file_publish_resume_holds_before_services_and_pointer(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            adapter = FakeActionAdapter(db_enabled=False, env_enabled=False)
            publish_phases: list[str] = []

            class Store:
                def __init__(self):
                    self.published = []

                def read_revision(self, revision):
                    return type("Revision", (), {"revision": revision})()

                def publish(self, *, base_revision, revision):
                    self.published.append((base_revision, revision.revision))

            store = Store()

            def publish(_plan, phase):
                publish_phases.append(phase)
                if phase == "stage":
                    return {
                        "status": "PASS",
                        "fields": {"staged": True, "published": False},
                    }
                if publish_phases.count("publish") == 1:
                    return {"status": "UNKNOWN", "code": "FILES_PUBLISH_UNKNOWN"}
                return {"status": "PASS", "fields": {"staged": True, "published": True}}

            engine = OperationEngine(
                root=root,
                environment="test",
                project="synthetic",
                adapter=adapter,
                high_lock_path=root / "high.lock",
                control_lock_path=root / "control.lock",
                revision_store=store,
                file_publisher=publish,
            )
            plan = engine.plan_config(
                target_revision="r2",
                base_revision="r1",
                version_root=str(root / "v1"),
                source_commit="a" * 40,
                services=("api",),
            )

            first = engine.apply(plan)
            self.assertEqual(first.status, "UNKNOWN")
            self.assertEqual(adapter.calls, [])
            resumed = engine.resume(first.operation_id)
            self.assertEqual(resumed.status, "UNKNOWN")
            self.assertEqual(resumed.detail, "FILES_PUBLISHED_NEEDS_CONTINUATION")
            self.assertEqual(adapter.calls, [])
            self.assertEqual(store.published, [])
            journal = json.loads(Path(first.journal_path).read_text(encoding="utf-8"))
            self.assertFalse(journal["external_effects_confirmed"])
            self.assertFalse(journal["effect_completed"])
            self.assertIsNone(
                journal["effect_receipt"],
                "receipt must not be fabricated on held effects",
            )

            held = engine.resume(first.operation_id)
            self.assertEqual(held.status, "UNKNOWN")
            self.assertEqual(held.detail, "FILES_PUBLISHED_NEEDS_CONTINUATION")
            self.assertEqual(publish_phases, ["stage", "publish", "publish"])
            self.assertNotIn("disable", adapter.calls)
            self.assertNotIn("enable", adapter.calls)
            self.assertNotIn("up", adapter.calls)
            self.assertEqual(store.published, [])

    def test_completion_receipt_is_persisted_before_pointer_publication(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            adapter = FakeActionAdapter(db_enabled=False, env_enabled=False)

            class Store:
                def __init__(self):
                    self.published = []

                def read_revision(self, revision):
                    return type("Revision", (), {"revision": revision})()

                def publish(self, *, base_revision, revision):
                    self.published.append((base_revision, revision.revision))

            store = Store()
            engine = OperationEngine(
                root=root,
                environment="test",
                project="synthetic",
                adapter=adapter,
                high_lock_path=root / "high.lock",
                control_lock_path=root / "control.lock",
                revision_store=store,
                completion_publisher=lambda _plan: {
                    "status": "PASS",
                    "code": "OWNER_RECEIPT_ACCEPTED",
                    "fields": {
                        "effect_completed": True,
                        "receipt_id": "synthetic-receipt",
                    },
                },
            )
            plan = engine.plan_config(
                target_revision="r2",
                version_root=str(root / "v1"),
                source_commit="a" * 40,
            )
            result = engine.apply(plan)
            self.assertEqual(result.status, "COMMITTED")
            self.assertEqual(store.published, [("", "r2")])
            journal = json.loads(Path(result.journal_path).read_text(encoding="utf-8"))
            self.assertTrue(journal["effect_completed"])
            self.assertEqual(
                journal["effect_receipt"],
                {"effect_completed": True, "receipt_id": "synthetic-receipt"},
            )

    def test_completion_receipt_failure_retries_metadata_only_after_effects_confirmed(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            adapter = FakeActionAdapter(db_enabled=False, env_enabled=False)
            completion_calls: list[str] = []

            class Store:
                def __init__(self):
                    self.published = []

                def read_revision(self, revision):
                    return type("Revision", (), {"revision": revision})()

                def publish(self, *, base_revision, revision):
                    self.published.append((base_revision, revision.revision))

            def complete(_plan):
                completion_calls.append("complete")
                if len(completion_calls) == 1:
                    return {"status": "UNKNOWN", "code": "OWNER_RECEIPT_UNKNOWN"}
                return {
                    "status": "PASS",
                    "code": "OWNER_RECEIPT_ACCEPTED",
                    "fields": {"effect_completed": True, "receipt_id": "retry-receipt"},
                }

            store = Store()
            engine = OperationEngine(
                root=root,
                environment="test",
                project="synthetic",
                adapter=adapter,
                high_lock_path=root / "high.lock",
                control_lock_path=root / "control.lock",
                revision_store=store,
                completion_publisher=complete,
            )
            plan = engine.plan_config(
                target_revision="r2",
                version_root=str(root / "v1"),
                source_commit="a" * 40,
                services=("api",),
            )

            first = engine.apply(plan)
            self.assertEqual(first.status, "FINALIZATION_PENDING")
            self.assertEqual(completion_calls, ["complete"])
            self.assertEqual(adapter.calls, ["up"])
            journal = json.loads(Path(first.journal_path).read_text(encoding="utf-8"))
            self.assertTrue(journal["external_effects_confirmed"])
            self.assertFalse(journal["effect_completed"])
            self.assertIsNone(journal["effect_receipt"])
            self.assertEqual(store.published, [])

            resumed = engine.resume(first.operation_id)
            self.assertEqual(resumed.status, "COMMITTED")
            self.assertEqual(completion_calls, ["complete", "complete"])
            self.assertEqual(
                adapter.calls, ["up"], "resume must not replay external service actions"
            )
            self.assertEqual(store.published, [("", "r2")])
            journal = json.loads(Path(first.journal_path).read_text(encoding="utf-8"))
            self.assertTrue(journal["effect_completed"])
            self.assertEqual(
                journal["effect_receipt"],
                {"effect_completed": True, "receipt_id": "retry-receipt"},
            )

    def test_metadata_retry_rejects_unknown_worker_effect_fact(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            adapter = FakeActionAdapter(db_enabled=True, env_enabled=True)

            class Store:
                def __init__(self):
                    self.published = []

                def read_revision(self, revision):
                    return type("Revision", (), {"revision": revision})()

                def publish(self, *, base_revision, revision):
                    self.published.append((base_revision, revision.revision))

            store = Store()
            engine = OperationEngine(
                root=root,
                environment="test",
                project="synthetic",
                adapter=adapter,
                high_lock_path=root / "high.lock",
                control_lock_path=root / "control.lock",
                revision_store=store,
                completion_publisher=lambda _plan: {
                    "status": "UNKNOWN",
                    "code": "OWNER_RECEIPT_UNKNOWN",
                },
            )
            plan = engine.plan_config(
                target_revision="r2",
                version_root=str(root / "v1"),
                source_commit="a" * 40,
                need_drain=("pve",),
            )
            first = engine.apply(plan)
            self.assertEqual(first.status, "FINALIZATION_PENDING")
            adapter.worker_state = "UNKNOWN"
            resumed = engine.resume(first.operation_id)
            self.assertEqual(resumed.status, "UNKNOWN")
            self.assertEqual(store.published, [])
            self.assertEqual(adapter.calls.count("disable"), 1)
            self.assertEqual(adapter.calls.count("enable"), 1)

    def test_unknown_external_action_is_never_replayed_by_resume(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            adapter = FakeActionAdapter(db_enabled=True, env_enabled=True)
            adapter.fail_unknown_on = "disable"
            engine = self._engine(root, adapter)
            plan = engine.plan_config(
                target_revision="r2",
                version_root=str(root / "v1"),
                source_commit="a" * 40,
                need_drain=("pve",),
            )
            result = engine.apply(plan)
            self.assertEqual(result.status, "UNKNOWN")
            calls = list(adapter.calls)
            resumed = engine.resume(result.operation_id)
            self.assertEqual(resumed.status, "UNKNOWN")
            self.assertEqual(adapter.calls, calls + ["observe", "admission"])

    def test_service_update_uses_fixed_safe_compose_arguments(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            adapter = FakeActionAdapter(db_enabled=False, env_enabled=False)
            engine = self._engine(root, adapter)
            plan = engine.plan_deployment(
                version_root=str(root / "v2"),
                source_commit="a" * 40,
                services=("api", "worker"),
                target_revision="r2",
            )
            result = engine.apply(plan)
            self.assertEqual(result.status, "COMPLETE")
            argv = adapter.service_argv
            self.assertIn("--no-deps", argv)
            self.assertIn("--no-build", argv)
            self.assertIn("--wait", argv)
            self.assertIn("--wait-timeout", argv)
            self.assertEqual(argv[argv.index("--wait-timeout") + 1], "180")
            self.assertIn("--pull", argv)
            self.assertIn("never", argv)
            self.assertNotIn("--remove-orphans", argv)

    def test_secret_recreation_is_exact_and_unknown_is_not_replayed(self):
        for uncertain in (False, True):
            with self.subTest(uncertain=uncertain), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                adapter = FakeActionAdapter(db_enabled=False, env_enabled=False)
                calls = []
                real_up = adapter.up

                def up(services, **kwargs):
                    calls.append((tuple(services), kwargs.get("force_recreate", False)))
                    adapter.fail_unknown_on_service = uncertain and kwargs.get("force_recreate", False)
                    return real_up(services, **kwargs)

                adapter.up = up
                engine = self._engine(root, adapter)
                plan = engine.plan_config(target_revision="r2", version_root=str(root / "v1"),
                    source_commit="a" * 40, services=("api", "guacamole"),
                    metadata={"secret_recreate_services": ["guacamole"]})
                result = engine.apply(plan)
                self.assertEqual(calls, [(("api",), False), (("guacamole",), True)])
                self.assertEqual(result.status, "UNKNOWN" if uncertain else "COMMITTED")
                self.assertNotIn("disable", adapter.calls)
                self.assertNotIn("enable", adapter.calls)
                if uncertain:
                    engine.resume(plan.operation_id)
                    self.assertEqual(len(calls), 2)

    def test_secret_recreation_invalid_scope_rejected_before_actions(self):
        for invalid in (["unrelated"], ["api", "api"], "api", [7], None):
            with self.subTest(invalid=invalid), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                adapter = FakeActionAdapter()
                engine = self._engine(root, adapter)
                plan = engine.plan_config(target_revision="r2", version_root=str(root / "v1"),
                    source_commit="a" * 40, services=("api",),
                    metadata={"secret_recreate_services": invalid})
                with self.assertRaisesRegex(OperationError, "SERVICE_TARGET_INVALID"):
                    engine.apply(plan)
                self.assertEqual(adapter.calls, [])

    def test_secret_recreation_production_argv_and_default_are_distinct(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            calls = []

            def runner(argv, **_kwargs):
                calls.append(tuple(argv))
                return SimpleNamespace(returncode=0)

            adapter = SubprocessActionAdapter(
                root=root,
                project="synthetic",
                control_script=root / "unused",
                service_runner=runner,
            )
            for force in (False, True):
                with self.subTest(force=force):
                    self.assertEqual(adapter.up(("guacamole",), root=root, project="synthetic",
                                                force_recreate=force).status, "PASS")
                    expected = ["docker", "compose", "--project-name", "synthetic",
                        "--project-directory", str(root), "--env-file", str(root / ".env"),
                        "-f", str(root / "docker-compose.yml"), "up", "-d", "--wait",
                        "--wait-timeout", "180", "--pull", "never", "--no-build", "--no-deps"]
                    if force:
                        expected.append("--force-recreate")
                    self.assertEqual(list(calls[-1]), expected + ["guacamole"])

    def test_deployment_switches_control_to_target_adapter_after_active_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = FakeActionAdapter(db_enabled=True, env_enabled=True)
            target = FakeActionAdapter(db_enabled=False, env_enabled=True)
            engine = OperationEngine(
                root=root,
                environment="test",
                project="synthetic",
                adapter=old,
                high_lock_path=root / "high.lock",
                control_lock_path=root / "control.lock",
                target_adapter_factory=lambda _plan: target,
            )
            plan = engine.plan_deployment(
                version_root=str(root / "v2"),
                source_commit="a" * 40,
                services=("api",),
                need_drain=("pve",),
                target_revision="r2",
            )
            result = engine.apply(plan)
            self.assertEqual(result.status, "COMPLETE")
            self.assertIn("disable", old.calls)
            self.assertIn("up", old.calls)
            self.assertNotIn("enable", old.calls)
            self.assertIn("enable", target.calls)
            self.assertIn("observe", target.calls)
            self.assertNotIn("disable", target.calls)

    def test_deployment_off_target_does_not_enable_target_adapter(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = FakeActionAdapter(db_enabled=False, env_enabled=False)
            target = FakeActionAdapter(db_enabled=False, env_enabled=False)
            engine = OperationEngine(
                root=root,
                environment="test",
                project="synthetic",
                adapter=old,
                high_lock_path=root / "high.lock",
                control_lock_path=root / "control.lock",
                target_adapter_factory=lambda _plan: target,
            )
            plan = engine.plan_deployment(
                version_root=str(root / "v2"),
                source_commit="a" * 40,
                services=("api",),
                need_drain=("pve",),
                target_revision="r2",
            )
            result = engine.apply(plan)
            self.assertEqual(result.status, "COMPLETE")
            self.assertIn("disable", old.calls)
            self.assertNotIn("enable", old.calls)
            self.assertNotIn("enable", target.calls)
            self.assertIn("observe", target.calls)

    def test_deployment_off_state_does_not_start_controlled_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = FakeActionAdapter(db_enabled=False, env_enabled=False)
            target = FakeActionAdapter(db_enabled=False, env_enabled=False)
            engine = OperationEngine(
                root=root,
                environment="test",
                project="synthetic",
                adapter=old,
                high_lock_path=root / "high.lock",
                control_lock_path=root / "control.lock",
                target_adapter_factory=lambda _plan: target,
            )
            plan = engine.plan_deployment(
                version_root=str(root / "v2"),
                source_commit="a" * 40,
                services=("proxmox-refresh-worker", "api"),
                need_drain=("pve",),
                target_revision="r2",
            )
            result = engine.apply(plan)
            self.assertEqual(result.status, "COMPLETE")
            self.assertEqual(old.service_argv[-1], "api")
            self.assertNotIn("proxmox-refresh-worker", old.service_argv)
            self.assertNotIn("enable", old.calls)
            self.assertNotIn("enable", target.calls)

    def test_deployment_unknown_target_control_is_not_replayed_on_resume(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = FakeActionAdapter(db_enabled=True, env_enabled=True)
            target = FakeActionAdapter(db_enabled=False, env_enabled=True)
            target.fail_unknown_on = "enable"
            engine = OperationEngine(
                root=root,
                environment="test",
                project="synthetic",
                adapter=old,
                high_lock_path=root / "high.lock",
                control_lock_path=root / "control.lock",
                target_adapter_factory=lambda _plan: target,
            )
            plan = engine.plan_deployment(
                version_root=str(root / "v2"),
                source_commit="a" * 40,
                services=("api",),
                need_drain=("pve",),
                target_revision="r2",
            )
            result = engine.apply(plan)
            self.assertEqual(result.status, "UNKNOWN")
            old_calls = list(old.calls)
            target_calls = list(target.calls)
            resumed = engine.resume(result.operation_id)
            self.assertEqual(resumed.status, "UNKNOWN")
            self.assertEqual(old.calls, old_calls)
            self.assertEqual(target.calls, target_calls + ["observe", "admission"])
            self.assertEqual(target.calls.count("enable"), 1)
            self.assertEqual(old.calls.count("disable"), 1)
            self.assertEqual(old.calls.count("up"), 1)


class SubprocessAdapterTests(unittest.TestCase):
    @unittest.skipUnless(os.name == 'posix', 'native process gate requires POSIX')
    def test_compose_health_budget_leaves_real_outer_process_margin(self):
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            child = Mock(pid=123, returncode=0)
            child.communicate.return_value = (b'', b'')
            adapter = SubprocessActionAdapter(root=root, project='synthetic',
                control_script=root/'unused')
            intents = []
            adapter.service_intent_hook = intents.append
            with patch('runtime_release.operations.subprocess.Popen', return_value=child) as spawn, \
                    patch('runtime_release.operations._child_starttime', return_value='1234'), \
                    patch('runtime_release.operations._boot_id', return_value='synthetic-boot'), \
                    patch('runtime_release.operations.os.write', return_value=8):
                result = adapter.up(('api',), root=root, project='synthetic')
            self.assertEqual(result.status, 'PASS')
            argv = spawn.call_args.args[0]
            self.assertEqual(argv[argv.index('--wait-timeout')+1], '180')
            child.communicate.assert_called_once_with(timeout=240)
            self.assertLess(180, child.communicate.call_args.kwargs['timeout'])
            self.assertEqual(len(intents), 1)

    def test_up_uses_fixed_wait_readiness_and_unknown_on_nonzero(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            completed = type(
                "Completed", (), {"returncode": 0, "stdout": "", "stderr": ""}
            )()
            current = [completed]

            def runner(_argv, **_kwargs):
                return current[0]

            adapter = SubprocessActionAdapter(
                root=root,
                project="synthetic",
                control_script=root / "proxmox-refresh-control.sh",
                service_runner=runner,
            )
            ready = adapter.up(("api",), root=root, project="synthetic")
            self.assertEqual(ready.status, "PASS")
            self.assertIn("--wait", adapter.last_argv)
            self.assertEqual(
                adapter.last_argv[adapter.last_argv.index("--wait-timeout") + 1], "180"
            )
            failed = type(
                "Completed", (), {"returncode": 1, "stdout": "", "stderr": "unsafe"}
            )()
            current[0] = failed
            uncertain = adapter.up(("api",), root=root, project="synthetic")
            self.assertEqual(uncertain.status, "UNKNOWN")
            self.assertEqual(uncertain.code, "SERVICE_ACTION_UNKNOWN")

    def test_observation_uses_safe_structured_projection_and_never_raw_stderr(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            adapter = SubprocessActionAdapter(
                root=root,
                project="synthetic",
                control_script=root / "proxmox-refresh-control.sh",
            )
            completed = type(
                "Completed",
                (),
                {
                    "returncode": 0,
                    "stdout": (
                        "RESULT: PASS\nCODE: STATUS_OK\nCONTROL_CODE: NOT_ATTEMPTED\n"
                        "FENCE_STATE: CONFIRMED_FALSE\nDRAIN_STATE: CONFIRMED\n"
                        "RESIDUAL_PRESENT: false\n"
                        'OBSERVATION: {"admission":false,"db_enabled":false,'
                        '"env_enabled":true,"inflight":false,"worker_state":"STOPPED"}\n'
                    ),
                    "stderr": "secret.invalid token=must-not-leak\n",
                },
            )()
            with patch(
                "runtime_release.operations.subprocess.run", return_value=completed
            ):
                observed = adapter.observe()
            self.assertEqual(observed.admission, False)
            self.assertEqual(observed.worker_state, "STOPPED")
            self.assertEqual(adapter.last_argv[-1], "observation")
            outcome = adapter.disable(reason="MAINTENANCE_DISABLE")
            self.assertNotIn("secret.invalid", outcome.detail)

    @unittest.skipUnless(os.name == 'posix' and Path('/usr/bin/bash').is_file(),
                         'fixed legacy Bash trust requires POSIX')
    def test_legacy_adapter_requires_original_admission_reader_and_does_not_cache_pass(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'legacy-control.sh').write_bytes(b'#!/bin/bash\nexit 0\n')
            (root / 'legacy-control.sh').chmod(0o600)
            from runtime_release.core import read_ordinary as original_read
            def read_control_env(path, **kwargs):
                return (b'APP_PROXMOX_BACKGROUND_REFRESH_ENABLED=false\n'
                        if Path(path).name == '.env' else original_read(path, **kwargs))
            output = (
                "RESULT: PASS\nCODE: STATUS_OK\nCONTROL_CODE: NOT_ATTEMPTED\n"
                "FENCE_STATE: CONFIRMED_FALSE\nDRAIN_STATE: NOT_ATTEMPTED\n"
                "RESIDUAL_PRESENT: false\n"
            )
            completed = type(
                "Completed", (), {"returncode": 0, "stdout": output, "stderr": ""}
            )()
            adapter = LegacySubprocessActionAdapter(
                root=root,
                project="synthetic",
                control_script=root / "legacy-control.sh",
                admission_reader=lambda fields: False,
                worker_projection=lambda _root, _project: "STOPPED",
            )
            with (
                patch(
                    "runtime_release.operations.subprocess.run", return_value=completed
                ),
                patch(
                    "runtime_release.operations.read_ordinary",
                    side_effect=read_control_env,
                ),
            ):
                observed = adapter.observe()
            self.assertFalse(observed.db_enabled)
            self.assertFalse(observed.admission)
            self.assertEqual(observed.worker_state, "STOPPED")
            adapter.admission_reader = None
            with (
                patch(
                    "runtime_release.operations.subprocess.run", return_value=completed
                ),
                patch(
                    "runtime_release.operations.read_ordinary",
                    side_effect=read_control_env,
                ),
            ):
                unknown = adapter.observe()
            self.assertIsNone(unknown.admission)

    @unittest.skipUnless(os.name == 'posix' and Path('/usr/bin/bash').is_file(),
                         'fixed legacy Bash trust requires POSIX')
    def test_legacy_mutation_requires_window_and_never_sends_v2_parent_fd(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'legacy-control.sh').write_bytes(b'#!/bin/bash\nexit 0\n')
            (root / 'legacy-control.sh').chmod(0o600)
            adapter = LegacySubprocessActionAdapter(
                root=root,
                project="synthetic",
                control_script=root / "legacy-control.sh",
            )
            parent_lock = HeldLock(root / "high.lock", 0, "high", 1)
            with patch("runtime_release.operations.subprocess.run") as run:
                rejected = adapter.disable(
                    reason="MAINTENANCE_DISABLE",
                    parent_lock=parent_lock,
                    journal_path=root / "journal.json",
                )
            self.assertEqual(rejected.status, "FAIL")
            self.assertEqual(rejected.code, "LEGACY_WINDOW_REQUIRED")
            run.assert_not_called()

            completed = type(
                "Completed",
                (),
                {
                    "returncode": 0,
                    "stdout": "RESULT: PASS\nCODE: STATUS_OK\n",
                    "stderr": "",
                },
            )()
            adapter.maintenance_window_validator = lambda _lock, _journal: True
            with patch(
                "runtime_release.operations.subprocess.run", return_value=completed
            ) as run:
                allowed = adapter.disable(
                    reason="MAINTENANCE_DISABLE",
                    parent_lock=parent_lock,
                    journal_path=root / "journal.json",
                )
            self.assertEqual(allowed.status, "PASS")
            argv = run.call_args.args[0]
            self.assertNotIn("--parent-fd", argv)


if __name__ == "__main__":
    unittest.main()
