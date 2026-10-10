from __future__ import annotations

import tempfile
import unittest
import json
import sys
import os
from pathlib import Path

TOOLS = Path(__file__).parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

from runtime_release.owner import (  # noqa: E402
    CONTROL_CAPABILITY_KEY,
    CapabilityState,
    FakeControlAdapter,
    OwnedCapabilitySnapshot,
    OwnerController,
    load_owned_snapshot,
)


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
