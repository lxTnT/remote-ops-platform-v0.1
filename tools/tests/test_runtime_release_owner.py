from __future__ import annotations

import tempfile
import unittest
import json
import hashlib
import sys
import os
import runpy
import importlib.util
from dataclasses import replace
import shutil
import subprocess
from contextlib import contextmanager
from pathlib import Path

TOOLS = Path(__file__).parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

from runtime_release.owner import (  # noqa: E402
    ActionOutcome,
    CONTROL_CAPABILITY_KEY,
    CapabilityState,
    FakeControlAdapter,
    OwnedCapabilitySnapshot,
    OwnerController,
    SourceVerification,
    _read_trusted_private_json,
    load_owned_snapshot,
)
from runtime_release.locks import HeldLock, HighMutex  # noqa: E402
from runtime_release.locks import DEFAULT_HIGH_LOCK_PATH  # noqa: E402
from runtime_release.operations import SubprocessActionAdapter  # noqa: E402


def _env(enabled: bool, suffix: bytes = b"OTHER=value\n") -> bytes:
    value = b"true" if enabled else b"false"
    return b"APP_PROXMOX_BACKGROUND_REFRESH_ENABLED=" + value + b"\n" + suffix


def _snapshot(enabled: bool, *, root: str = "/versions/v1", revision: str = "r1"):
    raw = _env(enabled)
    return OwnedCapabilitySnapshot(
        key=CONTROL_CAPABILITY_KEY,
        value=enabled,
        raw=raw,
        version_root=root,
        source_commit="a" * 40,
        config_revision=revision,
        trusted=True,
        completed=True,
        producer="initial_import",
        accepted=True,
        owner_uid=0,
    )


class OwnerControllerTests(unittest.TestCase):
    def _controller(self, adapter: FakeControlAdapter, directory: Path):
        return OwnerController(
            adapter=adapter,
            journal_dir=directory / "journal",
            owner_dir=directory / "owner",
        )

    def _state(
        self,
        baseline: bool,
        current: bool,
        db: bool,
        *,
        worker: str = "worker-1",
        admission: bool | None = True,
        environment: str = "test",
        project: str = "test-project",
    ) -> CapabilityState:
        baseline_snapshot = _snapshot(baseline)
        return CapabilityState(
            env_path=None,
            current_env=_env(current),
            baseline=baseline_snapshot,
            version_root="/versions/v1",
            source_commit="a" * 40,
            config_revision="r1",
            db_enabled=db,
            worker_state=worker,
            admission=admission,
            inflight=False,
            environment=environment,
            project=project,
        )

    def test_adopt_is_explicitly_rejected_without_side_effect(self):
        with tempfile.TemporaryDirectory() as directory:
            adapter = FakeControlAdapter()
            controller = self._controller(adapter, Path(directory))
            state = self._state(True, False, True)
            with self.assertRaisesRegex(Exception, "CONTROL_FIELD_ADOPT_UNSUPPORTED"):
                controller.adopt(state)
            self.assertEqual(adapter.calls, [])

    def test_restore_preserve_db_true_disables_before_enable(self):
        with tempfile.TemporaryDirectory() as directory:
            adapter = FakeControlAdapter(db_enabled=True, env_enabled=False)
            controller = self._controller(adapter, Path(directory))
            result = controller.restore(self._state(True, False, True), final_state="preserve")
            self.assertEqual(result.status, "COMMITTED")
            self.assertLess(adapter.calls.index("disable"), adapter.calls.index("enable"))
            self.assertTrue(adapter.env_enabled)
            self.assertTrue(adapter.db_enabled)
            self.assertEqual(
                adapter.reasons,
                [("disable", "MAINTENANCE_DISABLE"), ("enable", "ACTIVATION_BEGIN")],
            )

    def test_on_route_leaves_capability_write_to_original_enable(self):
        class RecordingAdapter(FakeControlAdapter):
            def __init__(self):
                super().__init__(db_enabled=True, env_enabled=False)
                self.setter_calls = 0

            def set_env_bytes(self, raw: bytes) -> None:
                self.setter_calls += 1
                super().set_env_bytes(raw)

        with tempfile.TemporaryDirectory() as directory:
            adapter = RecordingAdapter()
            controller = self._controller(adapter, Path(directory))
            result = controller.restore(
                self._state(True, False, True), final_state="preserve"
            )
            self.assertEqual(result.status, "COMMITTED")
            self.assertEqual(adapter.setter_calls, 0)
            self.assertEqual(adapter.reasons[-1], ("enable", "ACTIVATION_BEGIN"))

            journal = json.loads(
                (Path(directory) / "journal" / f"{result.operation_id}.json").read_text()
            )
            self.assertEqual(journal["kind"], "owner")
            self.assertEqual(journal["action"], "restore-preserve")
            self.assertEqual(journal["environment"], "test")
            self.assertEqual(journal["project"], "test-project")
            self.assertEqual(journal["revision"], "r1")
            self.assertRegex(journal["target_sha256"], r"^[0-9a-f]{64}$")
            self.assertTrue(journal["target_raw_hex"])

    def test_off_child_adapter_requires_explicit_control_lock_factory(self):
        class ChildAdapter(FakeControlAdapter):
            child_acquires_control_lock = True

            def disable(self, *, reason: str, **_kwargs):
                outcome = super().disable(reason=reason)
                return type(outcome)(
                    outcome.status,
                    outcome.code,
                    outcome.detail,
                    {
                        "FENCE_STATE": "CONFIRMED_FALSE",
                        "DRAIN_STATE": "CONFIRMED",
                        "RESIDUAL_PRESENT": "false",
                    },
                )

        with tempfile.TemporaryDirectory() as directory:
            adapter = ChildAdapter(db_enabled=True, env_enabled=True)
            controller = self._controller(adapter, Path(directory))
            parent = HeldLock(Path(directory) / "high", -1, "high", 1)
            with self.assertRaisesRegex(Exception, "CONTROL_LOCK_REQUIRED"):
                controller.restore(
                    self._state(False, True, True),
                    final_state="off",
                    parent_lock=parent,
                    journal_path=Path(directory) / "journal" / "pending.json",
                )
            self.assertNotIn("enable", adapter.calls)

    @unittest.skipUnless(os.name == "posix", "real owner file publication is POSIX-only")
    def test_off_recovery_uses_typed_control_lock_and_preserves_before_bytes(self):
        class ChildAdapter(FakeControlAdapter):
            child_acquires_control_lock = True

            def disable(self, *, reason: str, **_kwargs):
                outcome = super().disable(reason=reason)
                return type(outcome)(
                    outcome.status,
                    outcome.code,
                    outcome.detail,
                    {
                        "FENCE_STATE": "CONFIRMED_FALSE",
                        "DRAIN_STATE": "CONFIRMED",
                        "RESIDUAL_PRESENT": "false",
                    },
                )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env_path = root / "env"
            env_path.write_bytes(_env(True))
            env_path.chmod(0o600)
            adapter = ChildAdapter(db_enabled=True, env_enabled=True)
            entered: list[str] = []

            @contextmanager
            def control_factory(_parent):
                from runtime_release.locks import HeldLock

                entered.append("control")
                yield HeldLock(root / "control", -1, "control", 2)

            controller = OwnerController(
                adapter=adapter,
                journal_dir=root / "journal",
                owner_dir=root / "owner",
                control_lock_factory=control_factory,
            )
            state = self._state(False, True, True)
            state.env_path = env_path
            result = controller.restore(
                state,
                final_state="off",
                parent_lock=HeldLock(root / "high", -1, "high", 1),
                journal_path=root / "journal" / "pending.json",
            )
            self.assertEqual(result.status, "COMMITTED")
            self.assertEqual(entered, ["control"])
            self.assertEqual(env_path.read_bytes(), _env(False))
            self.assertNotIn("enable", adapter.calls)
            journal = json.loads(
                (root / "journal" / f"{result.operation_id}.json").read_text()
            )
            self.assertEqual(bytes.fromhex(journal["before_raw_hex"]), _env(True))
            self.assertEqual(bytes.fromhex(journal["target_raw_hex"]), _env(False))
            self.assertEqual(journal["disable_receipt"]["FENCE_STATE"], "CONFIRMED_FALSE")
            self.assertEqual(journal["disable_receipt"]["DRAIN_STATE"], "CONFIRMED")

    @unittest.skipUnless(os.name == "posix", "real owner file publication is POSIX-only")
    def test_fresh_resume_rejects_other_byte_drift_without_new_owner_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env_path = root / "env"
            env_path.write_bytes(_env(False))
            env_path.chmod(0o600)
            adapter = FakeControlAdapter(db_enabled=False, env_enabled=False)
            controller = self._controller(adapter, root)
            controller.fail_publication = True
            state = self._state(True, False, False)
            state.env_path = env_path
            first = controller.restore(state, final_state="preserve")
            self.assertEqual(first.status, "FINALIZATION_PENDING")

            env_path.write_bytes(_env(True, b"OTHER=drifted\n"))
            env_path.chmod(0o600)
            resumed = self._controller(adapter, root).resume(first.operation_id)
            self.assertEqual(resumed.status, "UNKNOWN")
            self.assertFalse((root / "owner" / "current.json").exists())

    @unittest.skipUnless(os.name == "posix", "real file identity gate is POSIX-only")
    def test_fresh_resume_rejects_same_bytes_on_replaced_target_inode(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env_path = root / "env"
            env_path.write_bytes(_env(False))
            env_path.chmod(0o600)
            adapter = FakeControlAdapter(db_enabled=False, env_enabled=False)
            controller = self._controller(adapter, root)
            controller.fail_publication = True
            state = self._state(True, False, False)
            state.env_path = env_path
            first = controller.restore(state, final_state="preserve")
            self.assertEqual(first.status, "FINALIZATION_PENDING")

            replacement = root / "env.replacement"
            replacement.write_bytes(_env(True))
            replacement.chmod(0o600)
            os.replace(replacement, env_path)
            resumed = self._controller(adapter, root).resume(first.operation_id)
            self.assertEqual(resumed.status, "UNKNOWN")
            self.assertFalse((root / "owner" / "current.json").exists())

    @unittest.skipUnless(os.name == "posix", "real parent/high-control resume is POSIX-only")
    def test_resume_parent_high_rechecks_under_low_without_observing_under_low(self):
        class ChildAdapter(FakeControlAdapter):
            child_acquires_control_lock = True

            def __init__(self):
                super().__init__(db_enabled=False, env_enabled=False)
                self.low_active = False

            def observe(self):
                if self.low_active:
                    raise AssertionError("observation must not reacquire control lock")
                return super().observe()

            def disable(self, *, reason: str, **_kwargs):
                outcome = super().disable(reason=reason)
                return ActionOutcome(
                    outcome.status,
                    outcome.code,
                    outcome.detail,
                    {
                        "FENCE_STATE": "CONFIRMED_FALSE",
                        "DRAIN_STATE": "CONFIRMED",
                        "RESIDUAL_PRESENT": "false",
                    },
                )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env_path = root / "env"
            env_path.write_bytes(_env(False))
            env_path.chmod(0o600)
            high_path = root / "high.lock"
            control_path = root / "control.lock"
            operation_id = "11111111-1111-1111-1111-111111111111"
            adapter = ChildAdapter()
            phase = "restore"
            low_intervals: list[str] = []

            @contextmanager
            def control_factory(parent):
                with parent.control(control_path) as low:
                    adapter.low_active = True
                    low_intervals.append(f"{phase}:enter")
                    try:
                        yield low
                    finally:
                        low_intervals.append(f"{phase}:exit")
                        adapter.low_active = False

            state = self._state(True, False, False)
            state.env_path = env_path
            state.source_manifest_sha256 = "b" * 64
            verification = SourceVerification(
                version_root=state.version_root,
                source_commit=state.source_commit,
                manifest_sha256=state.source_manifest_sha256,
            )
            first_controller = OwnerController(
                adapter=adapter,
                journal_dir=root / "journal",
                owner_dir=root / "owner",
                control_lock_factory=control_factory,
                source_verifier=lambda _state: verification,
            )
            first_controller.fail_publication = True
            with HighMutex(high_path) as high:
                first = first_controller.restore(
                    state,
                    final_state="preserve",
                    operation_id=operation_id,
                    parent_lock=high,
                    journal_path=root / "journal" / f"{operation_id}.json",
                )
            self.assertEqual(first.status, "FINALIZATION_PENDING")
            persisted = json.loads(
                (root / "journal" / f"{operation_id}.json").read_text()
            )
            self.assertEqual(persisted["source_manifest_sha256"], "b" * 64)
            counts = (adapter.calls.count("disable"), adapter.calls.count("enable"))

            phase = "missing-proof-rejection"
            missing_proof_controller = OwnerController(
                adapter=adapter,
                journal_dir=root / "journal",
                owner_dir=root / "owner",
                control_lock_factory=control_factory,
            )
            with HighMutex(high_path) as high:
                with self.assertRaisesRegex(
                    Exception, "CONTROL_SOURCE_VERIFICATION_REQUIRED"
                ):
                    missing_proof_controller.resume(operation_id, parent_lock=high)

            phase = "fresh-finalization"
            second_controller = OwnerController(
                adapter=adapter,
                journal_dir=root / "journal",
                owner_dir=root / "owner",
                control_lock_factory=control_factory,
                source_verifier=lambda _state: verification,
            )
            with HighMutex(high_path) as high:
                resumed = second_controller.resume(operation_id, parent_lock=high)
            self.assertEqual(resumed.status, "COMMITTED")
            self.assertEqual(
                (adapter.calls.count("disable"), adapter.calls.count("enable")),
                counts,
            )
            self.assertEqual(
                low_intervals,
                [
                    "restore:enter",
                    "restore:exit",
                    "missing-proof-rejection:enter",
                    "missing-proof-rejection:exit",
                    "fresh-finalization:enter",
                    "fresh-finalization:exit",
                ],
            )
            self.assertTrue((root / "owner" / "current.json").exists())

    @unittest.skipUnless(
        os.name == "posix" and os.environ.get("REMOTEOPS_TEST_ISOLATED") == "GOV-V2-02",
        "standalone root mutation gate requires the approved isolated Linux run",
    )
    def test_current_root_rejects_standalone_mutation_before_external_action(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scripts = root / "scripts"
            scripts.mkdir(mode=0o755)
            script = scripts / "proxmox-refresh-control.sh"
            source = (
                Path(__file__).parents[2]
                / "deploy/p2-003/scripts/proxmox-refresh-control.sh"
            )
            shutil.copyfile(source, script)
            script.chmod(0o755)
            for name, contents in (
                (".env", "COMPOSE_PROJECT_NAME=synthetic\n"),
                ("docker-compose.yml", "services: {}\n"),
            ):
                path = root / name
                path.write_text(contents)
                path.chmod(0o600)
            result = subprocess.run(
                ["/bin/bash", str(script), "enable", "--reason", "ACTIVATION_BEGIN"],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("CODE: PARENT_JOIN_UNTRUSTED", result.stdout)

    def test_root_helper_parser_matches_runtime_codec_on_generated_and_invalid_env(self):
        from runtime_release.config import parse_env, render_env

        helper = runpy.run_path(
            str(
                Path(__file__).parents[2]
                / "deploy/p2-003/scripts/proxmox-refresh-env.py"
            )
        )
        helper_parse = helper["parse_env"]
        generated = render_env(
            {
                "COMPOSE_PROJECT_NAME": "quoted $ project",
                "APP_CORS_ORIGINS": '["https://dollar-$/", "https://quoted.example/"]',
                "APP_GATEWAY_KEY_FILE": "keys/o'neil\\\\key",
                "EMPTY_VALUE": "",
                "COMMENT_VALUE": "value # literal",
            },
            schema=None,
        )
        self.assertEqual(helper_parse(generated), parse_env(generated, schema=None))
        for invalid in (
            "A=one\nA=two\n",
            "A='unterminated\n",
            'A="unterminated\n',
            "A bad\n",
        ):
            with self.assertRaises(Exception):
                parse_env(invalid, schema=None)
            with self.assertRaises(RuntimeError):
                helper_parse(invalid)

    @unittest.skipUnless(
        os.name == "posix"
        and os.geteuid() == 0
        and os.environ.get("REMOTEOPS_TEST_ISOLATED") == "GOV-V2-02",
        "production root FD gate requires the approved isolated Linux run",
    )
    def test_production_adapter_parent_join_reaches_root_input_gate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scripts = root / "scripts"
            offline = root / "offline-images"
            scripts.mkdir(mode=0o755)
            offline.mkdir(mode=0o700)
            source = (
                Path(__file__).parents[2]
                / "deploy/p2-003/scripts/proxmox-refresh-control.sh"
            )
            helper_source = (
                Path(__file__).parents[2]
                / "deploy/p2-003/scripts/proxmox-refresh-env.py"
            )
            script = scripts / "proxmox-refresh-control.sh"
            shutil.copyfile(source, script)
            script.chmod(0o755)
            shutil.copyfile(helper_source, scripts / "proxmox-refresh-env.py")
            (scripts / "proxmox-refresh-env.py").chmod(0o600)
            source_commit = "a" * 40
            (offline / "SOURCE-COMMIT.txt").write_text(
                source_commit + "\n", encoding="ascii"
            )
            (offline / "SOURCE-COMMIT.txt").chmod(0o600)
            from runtime_release.config import (
                CapabilityObservation,
                SourceIdentity,
                render_env,
            )

            fixture_spec = importlib.util.spec_from_file_location(
                "_runtime_release_config_fixtures",
                Path(__file__).with_name("test_runtime_release_config.py"),
            )
            self.assertIsNotNone(fixture_spec)
            self.assertIsNotNone(fixture_spec.loader)
            fixture_module = importlib.util.module_from_spec(fixture_spec)
            fixture_spec.loader.exec_module(fixture_module)
            draft = fixture_module.actual_draft()
            values = dict(draft.values)
            values.update(
                {
                    "COMPOSE_PROJECT_NAME": "synthetic",
                    "API_IMAGE": "remote-ops/api:test",
                    "APP_PROXMOX_API_BASE_URL": "https://synthetic.invalid/$json",
                    "FE012_21_IMAGE_REVISION": source_commit,
                    "OFFLINE_IMAGE_DIR": "offline-images",
                    "APP_CORS_ORIGINS": '["https://dollar-$/", "https://quoted.example/"]',
                    "APP_GATEWAY_KEY_FILE": "keys/o'neil\\\\key",
                }
            )
            draft = replace(
                draft,
                source=SourceIdentity(
                    version_root=str(root),
                    source_commit=source_commit,
                    material_digest="b" * 64,
                ),
                values=values,
            )

            class FalseCapabilityResolver:
                def resolve(self, **kwargs):
                    return CapabilityObservation(
                        key="APP_PROXMOX_BACKGROUND_REFRESH_ENABLED",
                        value=False,
                        resolver="inherit_active",
                        validated=True,
                        source_commit=kwargs["source_commit"],
                        config_revision=kwargs.get("config_revision"),
                    )

            env_raw = render_env(
                draft,
                config_revision="r1",
                capability_resolver=FalseCapabilityResolver(),
            ).encode("utf-8")
            env_path = root / ".env"
            env_path.write_bytes(env_raw)
            env_path.chmod(0o600)
            compose = root / "docker-compose.yml"
            compose.write_text(
                "services:\n"
                "  api:\n"
                "    image: ${API_IMAGE:?set API_IMAGE}\n"
                "  admin-cli:\n"
                "    image: ${API_IMAGE:?set API_IMAGE}\n",
                encoding="ascii",
            )
            compose.chmod(0o600)
            manifest = offline / "MANIFEST.json"
            manifest.write_text(
                json.dumps(
                    [
                        {
                            "image": "remote-ops/api:test",
                            "image_id": "sha256:" + "a" * 64,
                            "source_commit": source_commit,
                        }
                    ]
                ),
                encoding="ascii",
            )
            manifest.chmod(0o600)
            for relative in (
                "scripts/runtime-env.sh",
                "scripts/ubuntu-deploy.sh",
                "scripts/ubuntu-preflight.sh",
                "scripts/validate-network-policy.py",
            ):
                path = root / relative
                path.write_text("# synthetic trusted input\n", encoding="ascii")
                path.chmod(0o600)

            operation_id = "22222222-2222-2222-2222-222222222222"
            digest = hashlib.sha256(env_raw).hexdigest()
            journal = root / f"{operation_id}.json"
            journal.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "operation_id": operation_id,
                        "operation": "owner-restore",
                        "kind": "owner",
                        "action": "restore-off",
                        "status": "IN_PROGRESS",
                        "phase": "DISABLE_STARTED",
                        "high_lock_path": str(DEFAULT_HIGH_LOCK_PATH),
                        "environment": "synthetic",
                        "project": "synthetic",
                        "version_root": str(root),
                        "source_commit": source_commit,
                        "config_revision": "r1",
                        "revision": "r1",
                        "target_enabled": False,
                        "before_sha256": digest,
                        "target_sha256": digest,
                    }
                ),
                encoding="utf-8",
            )
            journal.chmod(0o600)

            adapter = SubprocessActionAdapter(
                root=root,
                project="synthetic",
                control_script=script,
            )
            with HighMutex(DEFAULT_HIGH_LOCK_PATH) as high:
                outcome = adapter.disable(
                    reason="MAINTENANCE_DISABLE",
                    parent_lock=high,
                    journal_path=journal,
                )
            self.assertIn("--parent-fd", adapter.last_argv)
            self.assertIn("--parent-journal", adapter.last_argv)
            self.assertIn("MAINTENANCE_DISABLE", adapter.last_argv)
            self.assertNotEqual(outcome.code, "PARENT_JOIN_UNTRUSTED")
            self.assertNotEqual(outcome.code, "CONTROL_REQUEST_INVALID")
            self.assertNotEqual(outcome.code, "CONTROL_LOCK_LOST")
            self.assertNotEqual(outcome.code, "CONTROL_PRECONDITION_CHANGED")

            duplicate_env = env_raw + b"COMPOSE_PROJECT_NAME='other'\n"
            env_path.write_bytes(duplicate_env)
            env_path.chmod(0o600)
            with HighMutex(DEFAULT_HIGH_LOCK_PATH) as high:
                duplicate = adapter.disable(
                    reason="MAINTENANCE_DISABLE",
                    parent_lock=high,
                    journal_path=journal,
                )
            self.assertEqual(duplicate.code, "CONTROL_INPUT_CHANGED")

            standalone = SubprocessActionAdapter(
                root=root,
                project="synthetic",
                control_script=script,
            )
            rejected = standalone.disable(reason="MAINTENANCE_DISABLE")
            self.assertEqual(rejected.code, "PARENT_JOIN_UNTRUSTED")

    def test_restore_preserve_off_restores_bytes_without_enable(self):
        with tempfile.TemporaryDirectory() as directory:
            adapter = FakeControlAdapter(db_enabled=False, env_enabled=False)
            controller = self._controller(adapter, Path(directory))
            result = controller.restore(self._state(True, False, False), final_state="preserve")
            self.assertEqual(result.status, "COMMITTED")
            self.assertIn("disable", adapter.calls)
            self.assertNotIn("enable", adapter.calls)
            self.assertTrue(adapter.env_enabled)
            self.assertFalse(adapter.db_enabled)

    def test_restore_off_never_enables_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            adapter = FakeControlAdapter(db_enabled=True, env_enabled=True)
            controller = self._controller(adapter, Path(directory))
            result = controller.restore(self._state(False, True, True), final_state="off")
            self.assertEqual(result.status, "COMMITTED")
            self.assertNotIn("enable", adapter.calls)
            self.assertFalse(adapter.db_enabled)
            self.assertFalse(adapter.env_enabled)

    def test_already_on_preserve_is_observed_without_reenable(self):
        with tempfile.TemporaryDirectory() as directory:
            adapter = FakeControlAdapter(db_enabled=True, env_enabled=True)
            controller = self._controller(adapter, Path(directory))
            result = controller.restore(self._state(True, True, True), final_state="preserve")
            self.assertEqual(result.status, "COMMITTED")
            self.assertNotIn("disable", adapter.calls)
            self.assertNotIn("enable", adapter.calls)

    def test_preserve_baseline_conflict_is_rejected_before_control(self):
        with tempfile.TemporaryDirectory() as directory:
            adapter = FakeControlAdapter(db_enabled=True, env_enabled=True)
            controller = self._controller(adapter, Path(directory))
            with self.assertRaisesRegex(Exception, "CONTROL_BASELINE_CONFLICT"):
                controller.restore(self._state(False, True, True), final_state="preserve")
            self.assertNotIn("disable", adapter.calls)
            self.assertNotIn("enable", adapter.calls)

    def test_failed_owner_publication_is_finalization_pending_and_resume_is_metadata_only(self):
        with tempfile.TemporaryDirectory() as directory:
            adapter = FakeControlAdapter(db_enabled=False, env_enabled=False)
            controller = self._controller(adapter, Path(directory),)
            controller.fail_publication = True
            first = controller.restore(self._state(True, False, False), final_state="preserve")
            self.assertEqual(first.status, "FINALIZATION_PENDING")
            before = list(adapter.calls)
            controller.fail_publication = False
            resumed = controller.resume(first.operation_id)
            self.assertEqual(resumed.status, "COMMITTED")
            self.assertEqual(adapter.calls, before + ["observe"])

    @unittest.skipUnless(os.name == "posix", "cross-process durable owner resume is POSIX-only")
    def test_pending_owner_finalization_can_resume_from_journal_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            adapter = FakeControlAdapter(db_enabled=False, env_enabled=False)
            first_controller = self._controller(adapter, root)
            first_controller.fail_publication = True
            env_path = root / "env"
            env_path.write_bytes(_env(False))
            env_path.chmod(0o600)
            state = self._state(True, False, False)
            state.env_path = env_path
            first = first_controller.restore(state, final_state="preserve")
            second_controller = self._controller(adapter, root)
            resumed = second_controller.resume(first.operation_id)
            self.assertEqual(resumed.status, "COMMITTED")
            self.assertTrue((root / "owner" / "current.json").exists())

    def test_arbitrary_key_or_boolean_setter_is_not_exposed(self):
        self.assertFalse(hasattr(OwnerController, "set_value"))
        self.assertFalse(hasattr(OwnerController, "set_key"))

    def test_snapshot_mapping_rejects_string_boolean_and_missing_provenance(self):
        with self.assertRaisesRegex(Exception, "CONTROL_BASELINE_INVALID"):
            OwnedCapabilitySnapshot.from_mapping(
                {
                    "key": CONTROL_CAPABILITY_KEY,
                    "value": "false",
                    "raw": _env(False),
                }
            )

    def test_state_mapping_rejects_string_inflight(self):
        with tempfile.TemporaryDirectory() as directory:
            controller = self._controller(FakeControlAdapter(), Path(directory))
            state = self._state(False, False, False)
            payload = {
                "current_env": state.current_env,
                "baseline": {
                    "key": state.baseline.key,
                    "value": state.baseline.value,
                    "raw": state.baseline.raw,
                    "version_root": state.baseline.version_root,
                    "source_commit": state.baseline.source_commit,
                    "config_revision": state.baseline.config_revision,
                    "trusted": True,
                    "completed": True,
                    "producer": "initial_import",
                    "accepted": True,
                    "owner_uid": 0,
                },
                "version_root": state.version_root,
                "source_commit": state.source_commit,
                "config_revision": state.config_revision,
                "db_enabled": False,
                "inflight": "false",
                "environment": "test",
                "project": "test-project",
            }
            with self.assertRaisesRegex(Exception, "CONTROL_STATE_UNKNOWN"):
                controller.restore(payload, final_state="off")

    @unittest.skipUnless(os.name == "posix", "trusted journal parent chain is POSIX-only")
    def test_trusted_journal_allows_sticky_tmp_but_rejects_writable_parent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            trusted = root / "journal.json"
            trusted.write_text(json.dumps({"operation_id": "synthetic"}))
            trusted.chmod(0o600)
            self.assertEqual(
                _read_trusted_private_json(trusted)["operation_id"], "synthetic"
            )

            untrusted_dir = root / "untrusted"
            untrusted_dir.mkdir(mode=0o777)
            untrusted_dir.chmod(0o777)
            untrusted = untrusted_dir / "journal.json"
            untrusted.write_text(json.dumps({"operation_id": "synthetic"}))
            untrusted.chmod(0o600)
            with self.assertRaisesRegex(Exception, "UNSAFE_FILE"):
                _read_trusted_private_json(untrusted)

    @unittest.skipUnless(os.name == "posix", "root-owned private snapshot gate is POSIX-only")
    def test_snapshot_loader_requires_root_owned_private_provenance_record(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "snapshot.json"
            raw = _env(False)
            path.write_text(
                json.dumps(
                    {
                        "key": CONTROL_CAPABILITY_KEY,
                        "value": False,
                        "raw_hex": raw.hex(),
                        "version_root": "/versions/v1",
                        "source_commit": "a" * 40,
                        "config_revision": "r1",
                        "trusted": True,
                        "completed": True,
                        "producer": "initial_import",
                        "accepted": True,
                        "owner_uid": 0,
                    }
                ),
                encoding="utf-8",
            )
            path.chmod(0o600)
            snapshot = load_owned_snapshot(path)
            self.assertFalse(snapshot.value)
            self.assertEqual(snapshot.producer, "initial_import")


if __name__ == "__main__":
    unittest.main()
