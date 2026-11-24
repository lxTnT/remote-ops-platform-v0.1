"""D-122 finite target supersession contract tests.

Direct parser, UNKNOWN confirm-only, and invalid pending-link tests.
The actual preparation, high/low/parent-FD and publication/recovery chain
is covered by test_runtime_release_supersession_linux.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))

from runtime_release.cli import _parser  # noqa: E402
from runtime_release.config import ConfigRevision, CurrentConfigStore, SourceIdentity  # noqa: E402
from runtime_release.core import ReleaseError, canonical_bytes, sha256  # noqa: E402
from runtime_release.legacy import SupersessionMigration  # noqa: E402
from runtime_release.operations import (  # noqa: E402
    OperationEngine, OperationError, _require_retired_supersession_successor,
)


class _High:
    def assert_valid(self):
        return None


class _Engine:
    def __init__(self):
        self.writes = []

    def _write_journal(self, value):
        self.writes.append(json.loads(canonical_bytes(value)))


class SupersessionEffectTests(unittest.TestCase):
    def test_unknown_effect_is_confirm_only_on_retry(self):
        engine = _Engine()
        runner = SupersessionMigration.__new__(SupersessionMigration)
        runner.engine = engine
        runner.approval = {}
        runner.old_context = {}
        from test_runtime_release_maintenance_renewal import MaintenanceBoundaryTests
        authorized, plan, _ = MaintenanceBoundaryTests.fixture(self)
        runner.approval = authorized.approval
        runner.old_context = authorized.old_context
        engine._context_plan = lambda context: plan
        context = {"supersession_effects": {}}
        high = _High()
        calls = []

        def first_action():
            calls.append("action")
            return {"status": "UNKNOWN", "code": "BOUNDARY_UNKNOWN"}

        with self.assertRaisesRegex(ReleaseError, "SUPERSESSION_EXTERNAL_EFFECT_UNKNOWN"):
            runner._effect(
                context,
                high,
                "supersession-start-writers",
                {"target": "new"},
                first_action,
                lambda _intent: None,
            )
        self.assertEqual(calls, ["action"])
        self.assertEqual(
            context["supersession_effects"]["supersession-start-writers"]["state"],
            "UNKNOWN",
        )

        def replay_forbidden():
            raise AssertionError("UNKNOWN effect was replayed")

        receipt = runner._effect(
            context,
            high,
            "supersession-start-writers",
            {"target": "new"},
            replay_forbidden,
            lambda _intent: {"confirmed": True},
        )
        self.assertEqual(receipt, {"confirmed": True})
        self.assertEqual(calls, ["action"])
        self.assertEqual(
            context["supersession_effects"]["supersession-start-writers"]["state"],
            "CONFIRMED",
        )


class SupersessionPendingTests(unittest.TestCase):
    def test_bare_complete_child_and_invalid_link_do_not_release_old_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            journal = root / "journal"
            journal.mkdir()
            old_id = "11111111-1111-1111-1111-111111111111"
            child_id = "22222222-2222-2222-2222-222222222222"
            old = {
                "operation_id": old_id,
                "kind": "deploy",
                "status": "UNKNOWN",
                "plan": {"source_commit": "a" * 40},
                "migration_effects": {"start-writers": {"state": "UNKNOWN"}},
            }
            old_raw = canonical_bytes(old)
            (journal / f"{old_id}.json").write_bytes(old_raw)
            child = {
                "operation_id": child_id,
                "kind": "deploy",
                "supersession_contract": "GOV-V2-04K-SUPERSESSION-v1",
                "superseded_operation_id": old_id,
                "status": "COMPLETE",
                "old_journal_sha256": sha256(old_raw),
                "old_plan_sha256": sha256(canonical_bytes(old["plan"])),
                "old_effects_sha256": sha256(canonical_bytes(old["migration_effects"])),
            }
            (journal / f"{child_id}.json").write_bytes(canonical_bytes(child))
            link_dir = journal / old_id
            link_dir.mkdir()
            (link_dir / "supersession-link.json").write_bytes(
                canonical_bytes(
                    {
                        "contract": "GOV-V2-04K-SUPERSESSION-v1",
                        "old_operation_id": old_id,
                        "child_operation_id": child_id,
                        "child_journal_path": str(journal / f"{child_id}.json"),
                        "old_journal_sha256": sha256(old_raw),
                        "old_plan_sha256": sha256(canonical_bytes(old["plan"])),
                        "old_effects_sha256": sha256(canonical_bytes(old["migration_effects"])),
                        "target": {"source_commit": "b" * 40},
                    }
                )
            )
            engine = OperationEngine(
                root=root,
                environment="synthetic",
                project="synthetic",
                adapter=object(),
                journal_dir=journal,
                high_lock_path=root / "high.lock",
                control_lock_path=root / "control.lock",
            )
            with self.assertRaisesRegex(OperationError, "OPERATION_IN_PROGRESS"):
                engine._assert_no_pending_except()


class SupersessionCliTests(unittest.TestCase):
    def test_public_parser_exposes_single_supersede_command(self):
        parsed = _parser().parse_args(
            [
                "--environment",
                "synthetic",
                "deploy",
                "supersede",
                "--operation-id",
                "11111111-1111-1111-1111-111111111111",
                "--approval",
                "/private/approval.json",
            ]
        )
        self.assertEqual(parsed.action, "supersede")
        self.assertEqual(parsed.operation_id, "11111111-1111-1111-1111-111111111111")
        self.assertEqual(parsed.approval, "/private/approval.json")


class RetiredSupersessionSuccessorTests(unittest.TestCase):
    def setUp(self):
        from test_runtime_release_config import actual_draft

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.registry = Path(temp.name) / 'registry'
        self.journal = self.registry / 'journal'
        self.journal.mkdir(parents=True)
        platform = Path(temp.name) / 'platform'
        self.retired = platform / 'retired'
        self.previous = platform / 'previous'
        self.selected = platform / 'selected'
        self.previous.mkdir(parents=True)
        self.selected.mkdir()
        self.draft = actual_draft()
        self.successor_id = '33333333-3333-4333-a333-333333333333'
        self.child_id = '22222222-2222-4222-a222-222222222222'
        self.child_plan = {'environment': 'synthetic', 'project': 'synthetic'}
        self.active = {
            'operation_id': self.successor_id, 'environment_ref': 'synthetic', 'project': 'synthetic',
            'version_root': str(self.selected), 'source_commit': 'b' * 40,
            'config_revision_at_selection': 'deployed', 'previous_version_root': str(self.previous),
        }
        self.successor = {
            'status': 'COMPLETE', 'kind': 'deploy', 'operation_id': self.successor_id,
            'active_published': True, 'effect_completed': True,
            'plan': {
                **self.child_plan, 'kind': 'deploy', 'operation_id': self.successor_id,
                'version_root': str(self.selected), 'source_commit': 'b' * 40,
                'target_revision': 'deployed', 'base_revision': 'base',
                'metadata': {'previous_version_root': str(self.previous), 'previous_source_commit': 'a' * 40},
            },
        }
        self.write(self.registry / 'active-deployment.json', self.active)
        self.write(self.journal / f'{self.successor_id}.json', self.successor)

    def write(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(canonical_bytes(value))
        path.chmod(0o600)

    def current(self, name, version_root, source_commit):
        revision = ConfigRevision.from_values(
            name, 'synthetic', SourceIdentity(str(version_root), source_commit), self.draft.values,
            role_values=self.draft.role_values, capability_rules=self.draft.capability_rules,
        )
        store = CurrentConfigStore(self.registry, environment='synthetic')
        self.write(store.revisions / f'{name}.json', revision.to_mapping())
        self.write(store.pointer_path, {
            'schema_version': revision.to_mapping()['schema_version'], 'environment': 'synthetic',
            'revision': name, 'config_digest': revision.config_digest,
        })

    def check(self, continuing_ids=()):
        _require_retired_supersession_successor(
            self.journal, self.retired, self.child_id, self.child_plan, continuing_ids,
        )

    def test_complete_successor_allows_later_config_of_same_runtime(self):
        self.current('current-after-deploy', self.selected, 'b' * 40)
        self.check()

    def test_complete_successor_does_not_allow_stale_current_config(self):
        self.current('retired-current', self.retired, 'c' * 40)
        with self.assertRaisesRegex(OperationError, 'SUPERSESSION_TARGET_CONFIG_INVALID'):
            self.check()

    def test_still_selected_retired_target_does_not_pass(self):
        self.current('retired-current', self.retired, 'c' * 40)
        self.write(self.registry / 'active-deployment.json', {
            **self.active, 'version_root': str(self.retired), 'operation_id': self.child_id,
        })
        with self.assertRaisesRegex(OperationError, 'SUPERSESSION_TARGET_CONFIG_INVALID'):
            self.check()

    def test_only_exact_confirmed_continuation_can_have_previous_current(self):
        self.current('base', self.previous, 'a' * 40)
        self.successor.update(
            status='FINALIZATION_PENDING', active_published=False, external_effects_confirmed=True,
            activation_receipt=dict.fromkeys((
                'source_verified', 'images_verified', 'schema_verified', 'dependencies_verified', 'healthy',
            ), True),
        )
        journal = self.journal / f'{self.successor_id}.json'
        self.write(journal, self.successor)
        with self.assertRaisesRegex(OperationError, 'SUPERSESSION_TARGET_CONFIG_INVALID'):
            self.check()
        self.check((self.successor_id,))
        self.successor['activation_receipt']['healthy'] = False
        self.write(journal, self.successor)
        with self.assertRaisesRegex(OperationError, 'SUPERSESSION_TARGET_CONFIG_INVALID'):
            self.check((self.successor_id,))


if __name__ == '__main__':
    unittest.main()
