"""Real registration consumer; synthetic collector, Windows lock/fsync seams.

The production runtime_observation producer and register/_targets/_sample/
_resume bodies are never replaced. No Docker, DB or shared lock is accessed.
"""
import copy
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).parents[1]), str(Path(__file__).parent)]
from runtime_release import core, legacy  # noqa: E402
import test_runtime_release_first_migration as registration_fixtures  # noqa: E402


class RegistrationStabilityTests(unittest.TestCase):
    def setUp(self):
        self.fixture = f = registration_fixtures.RegistrationTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.rows = {}
        for role in legacy.RUNTIME_ROLE_NAMES:
            self.rows[role] = {
                'State': {'Status': 'running', 'Running': True, 'Paused': False,
                          'Restarting': False, 'Dead': False, 'Pid': 42,
                          'ExitCode': 0, 'OOMKilled': False, 'Error': '',
                          'StartedAt': '2026-10-12T00:00:00Z', 'FinishedAt': '',
                          'Health': {'Status': 'healthy', 'FailingStreak': 0,
                                     'Log': [{'Start': '2026-10-12T00:00:01Z',
                                              'End': '2026-10-12T00:00:02Z',
                                              'ExitCode': 0, 'Output': 'old diagnostic'}]},
                          'UnknownStateFact': {'Log': 'strict'}},
                'NetworkSettings': {'Networks': {'synthetic': {
                    'IPAddress': '192.0.2.10', 'GlobalIPv6Address': '',
                    'Gateway': '192.0.2.1', 'IPv6Gateway': '', 'EndpointID': 'e' * 64}}},
            }
        f.sample['runtime_observations'] = {
            role: legacy.runtime_observation(row) for role, row in self.rows.items()}
        f.sample['objects'] = {role: {'id': 'a' * 64, 'image': 'b' * 64,
                                     'mounts': ['synthetic'], 'networks': {'synthetic': 'c' * 64}}
                               for role in legacy.RUNTIME_ROLE_NAMES}
        f.sample['command_facts'] = {'api': {'image_id': 'b' * 64}}
        f.sample['actual_binding'] = {'approval_sha256': 'd' * 64}
        self.first = copy.deepcopy(f.sample)
        self.fresh = copy.deepcopy(self.first)
        self.calls = 0
        parent = self

        class Collector:
            def sample(self, payload, layout):
                parent.calls += 1
                return copy.deepcopy(parent.first if parent.calls == 1 else parent.fresh)

        self.registration = legacy.LegacyRegistration(
            f.registry, 'synthetic', collector=Collector(),
            high_lock_path=f.root / 'high.lock', control_lock_path=f.root / 'low.lock')
        self.journal_path = self.registration.root / 'journal' / (f.operation + '.json')

    def register(self):
        return self.registration.register(self.fixture.input, self.fixture.operation)

    def resume(self):
        return self.registration.resume(self.fixture.operation)

    def change_log(self):
        # Actual production observation generation at each synthetic timepoint.
        rows = copy.deepcopy(self.rows)
        for row in rows.values():
            row['State']['Health']['Log'] = [
                {'Start': '2026-10-12T00:01:01Z', 'End': '2026-10-12T00:01:02Z',
                 'ExitCode': 1, 'Output': 'rolled historical failure'},
                {'Start': '2026-10-12T00:02:01Z', 'End': '2026-10-12T00:02:02Z',
                 'ExitCode': 0, 'Output': 'new diagnostic'}]
        self.fresh['runtime_observations'] = {
            role: legacy.runtime_observation(row) for role, row in rows.items()}

    def test_log_changes_register_with_real_second_sample_and_preserve_raw(self):
        self.change_log()
        before_first = core.canonical_bytes(self.first)
        before_fresh = core.canonical_bytes(self.fresh)
        captured = []
        original_write = legacy.atomic_write

        def capture(path, data, **kwargs):
            if path == self.journal_path:
                captured.append(json.loads(data))
            return original_write(path, data, **kwargs)

        with patch.object(legacy, 'atomic_write', side_effect=capture):
            self.assertEqual(self.register()['status'], 'REGISTERED')
        self.assertEqual(self.calls, 2)
        self.assertEqual(captured[0]['status'], 'REGISTERING')
        self.assertTrue(all(j['sample'] == self.first for j in captured))
        journal = core.read_private_json(self.journal_path)
        acceptance = core.read_private_json(self.registration.root / 'legacy-acceptance.json')
        self.assertEqual(journal['sample'], self.first)
        self.assertEqual(acceptance['sample'], self.first)
        self.assertEqual(core.canonical_bytes(self.first), before_first)
        self.assertEqual(core.canonical_bytes(self.fresh), before_fresh)

    def test_log_presence_absence_and_each_role_are_diagnostic_only(self):
        self.register()
        for role in legacy.RUNTIME_ROLE_NAMES:
            with self.subTest(role=role):
                self.fresh = copy.deepcopy(self.first)
                del self.fresh['runtime_observations'][role]['state']['Health']['Log']
                calls = self.calls
                self.assertEqual(self.resume()['status'], 'REGISTERED')
                self.assertEqual(self.calls, calls + 1)
        # Saved absent vs fresh present is equally allowed; raw saved stays absent.
        for sample in (self.first, self.fresh):
            for observed in sample['runtime_observations'].values():
                observed['state']['Health'].pop('Log', None)
        f = self.fixture
        # A new self-owned registry keeps all actual registration gates.
        self.registration.root = f.registry / 'synthetic2'
        self.registration.environment = 'synthetic2'
        f.payload['environment'] = f.payload['window']['environment'] = 'synthetic2'
        f.write_input()
        self.calls = 0
        self.change_log()
        self.assertEqual(self.register()['status'], 'REGISTERED')
        self.assertNotIn('Log', core.read_private_json(
            self.registration.root / 'legacy-acceptance.json')['sample']
            ['runtime_observations']['api']['state']['Health'])

    def test_current_facts_and_unknown_fields_remain_strict(self):
        self.register()
        journal_bytes = self.journal_path.read_bytes()
        changes = [
            (('runtime_observations', 'api', 'state', 'Health', 'Status'), 'unhealthy'),
            (('runtime_observations', 'api', 'state', 'Health', 'FailingStreak'), 1),
            *((('runtime_observations', 'api', 'state', key), value) for key, value in
              [('ExitCode', 1), ('OOMKilled', True), ('Error', 'failure'),
               ('Running', False), ('Pid', 43), ('StartedAt', 'changed'),
               ('Dead', True), ('Paused', True), ('Restarting', True),
               ('FinishedAt', 'changed'), ('Status', 'exited')]),
            (('runtime_observations', 'api', 'state', 'UnknownStateFact', 'Log'), 'changed'),
            (('runtime_observations', 'api', 'state', 'Health', 'UnknownHealthFact'), 'changed'),
            (('runtime_observations', 'api', 'Log'), 'changed'),
            (('runtime_observations', 'api', 'networks', 'synthetic', 'IPAddress'), '192.0.2.11'),
            (('runtime_observations', 'api', 'networks', 'synthetic', 'EndpointID'), 'f' * 64),
            (('objects', 'api', 'id'), 'f' * 64),
            (('objects', 'api', 'image'), 'f' * 64),
            (('objects', 'api', 'mounts'), ['changed']),
            (('objects', 'api', 'networks', 'synthetic'), 'f' * 64),
            (('command_facts', 'api', 'image_id'), 'f' * 64),
            (('actual_binding', 'approval_sha256'), 'f' * 64),
            (('values', 'APP_CORS_ORIGINS'), '["https://changed.example.invalid"]'),
            (('role_values', 'api', 'environment', 'APP_CORS_ORIGINS'), '["https://changed.example.invalid"]'),
            (('runtime_observations', 'api', 'networks', 'synthetic', 'UnknownNetworkFact'), 'changed'),
            (('guac_schema_sha256',), 'f' * 64),
            (('observation', 'worker_state'), 'ENABLED'),
        ]
        for path, value in changes:
            with self.subTest(path=path):
                self.fresh = copy.deepcopy(self.first)
                current = self.fresh
                for key in path[:-1]:
                    current = current[key]
                current[path[-1]] = value
                calls = self.calls
                with self.assertRaisesRegex(core.ReleaseError, 'LEGACY_REGISTRATION_EXTERNAL_DRIFT'):
                    self.resume()
                self.assertEqual(self.calls, calls + 1)
                self.assertEqual(self.journal_path.read_bytes(), journal_bytes)
        self.fresh = copy.deepcopy(self.first)
        receipt = self.fresh['secret_file_bindings']['bindings'][0]
        receipt['approved_identity']['ino'] += 1
        receipt['source_identity']['ino'] += 1
        with self.assertRaisesRegex(core.ReleaseError, 'LEGACY_REGISTRATION_EXTERNAL_DRIFT'):
            self.resume()

    def test_health_and_runtime_structure_errors_are_never_equivalent(self):
        self.register()
        for path, value in [
            (('runtime_observations',), None),
            (('runtime_observations', 'api'), []),
            (('runtime_observations', 'api', 'state'), []),
            (('runtime_observations', 'api', 'networks'), []),
            (('runtime_observations', 'api', 'state', 'Health'), None),
            (('runtime_observations', 'api', 'state', 'Health'), []),
            (('runtime_observations', 'api', 'state', 'Health'), {}),
            (('runtime_observations', 'api', 'state', 'Health', 'Status'), 1),
            (('runtime_observations', 'api', 'state', 'Health', 'FailingStreak'), True),
        ]:
            for change_both in (False, True):
                with self.subTest(path=path, value=value, both=change_both):
                    saved = core.read_private_json(self.journal_path)
                    self.fresh = copy.deepcopy(self.first)
                    for sample in ([saved['sample'], self.fresh] if change_both else [self.fresh]):
                        current = sample
                        for key in path[:-1]:
                            current = current[key]
                        current[path[-1]] = value
                    if change_both:
                        self.journal_path.write_bytes(core.canonical_bytes(saved))
                    with self.assertRaisesRegex(core.ReleaseError, 'LEGACY_REGISTRATION_EXTERNAL_DRIFT'):
                        self.resume()
                    saved['sample'] = copy.deepcopy(self.first)
                    self.journal_path.write_bytes(core.canonical_bytes(saved))
        for field in ('Health',):
            self.fresh = copy.deepcopy(self.first)
            del self.fresh['runtime_observations']['api']['state'][field]
            with self.assertRaisesRegex(core.ReleaseError, 'LEGACY_REGISTRATION_EXTERNAL_DRIFT'):
                self.resume()
        # A role without a healthcheck may have no Health at either timepoint.
        saved = core.read_private_json(self.journal_path)
        self.fresh = copy.deepcopy(self.first)
        for sample in (saved['sample'], self.fresh):
            del sample['runtime_observations']['guacd']['state']['Health']
        self.journal_path.write_bytes(core.canonical_bytes(saved))
        self.assertEqual(self.resume()['status'], 'REGISTERED')
        self.fresh['runtime_observations']['guacd']['state']['Health'] = copy.deepcopy(
            self.first['runtime_observations']['guacd']['state']['Health'])
        with self.assertRaisesRegex(core.ReleaseError, 'LEGACY_REGISTRATION_EXTERNAL_DRIFT'):
            self.resume()
        self.fresh = copy.deepcopy(self.first)
        del self.fresh['runtime_observations']['api']
        with self.assertRaisesRegex(core.ReleaseError, 'LEGACY_REGISTRATION_EXTERNAL_DRIFT'):
            self.resume()

    def test_unchanged_and_interrupted_resume_keeps_second_sample(self):
        original_write = legacy.atomic_write

        def interrupt(path, *args, **kwargs):
            if path.parent.name != 'journal':
                raise core.ReleaseError('TEST_PUBLICATION_INTERRUPTED')
            return original_write(path, *args, **kwargs)

        with patch.object(legacy, 'atomic_write', side_effect=interrupt), self.assertRaisesRegex(
                core.ReleaseError, 'TEST_PUBLICATION_INTERRUPTED'):
            self.register()
        self.assertEqual(self.calls, 2)
        self.assertEqual(core.read_private_json(self.journal_path)['status'], 'REGISTERING')
        self.change_log()
        self.assertEqual(self.resume()['status'], 'REGISTERED')
        self.assertEqual(self.calls, 3)
        self.assertEqual(core.read_private_json(self.journal_path)['sample'], self.first)

    def test_old_collector_without_runtime_observations_keeps_strict_comparison(self):
        del self.first['runtime_observations']
        del self.fresh['runtime_observations']
        self.register()
        self.fresh['other'] = {'Log': 'new fact'}
        with self.assertRaisesRegex(core.ReleaseError, 'LEGACY_REGISTRATION_EXTERNAL_DRIFT'):
            self.resume()

    def absent_worker(self, sample):
        role = 'proxmox-refresh-worker'
        sample['runtime_observations'].pop(role, None)
        sample['objects'][role] = {
            'id': None, 'project': sample['values']['COMPOSE_PROJECT_NAME'],
            'service': role, 'absent': True}
        sample['observation'].update(worker_state='NONE', db_enabled=False, admission=False)

    def test_legal_absent_worker_register_resume_and_rolling_log(self):
        # Exact producer absence shape; env_enabled remains true by design.
        for sample in (self.first, self.fresh):
            self.absent_worker(sample)
        self.assertTrue(self.first['observation']['env_enabled'])
        self.assertEqual(len(self.first['runtime_observations']), 11)
        first_bytes = core.canonical_bytes(self.first)
        self.assertEqual(self.register()['status'], 'REGISTERED')
        self.assertEqual(self.calls, 2)
        self.change_log()
        self.absent_worker(self.fresh)
        fresh_bytes = core.canonical_bytes(self.fresh)
        self.assertEqual(self.resume()['status'], 'REGISTERED')
        self.assertEqual(self.calls, 3)
        self.assertEqual(core.canonical_bytes(self.first), first_bytes)
        self.assertEqual(core.canonical_bytes(self.fresh), fresh_bytes)
        self.assertEqual(core.read_private_json(self.journal_path)['sample'], self.first)

    def test_missing_observation_requires_exact_absence_proof(self):
        for sample in (self.first, self.fresh):
            self.absent_worker(sample)
        self.register()
        valid = copy.deepcopy(self.first)
        role = 'proxmox-refresh-worker'
        changes = [
            (('objects', role, 'absent'), None),
            (('objects', role, 'absent'), False),
            (('objects', role, 'id'), 'f' * 64),
            (('objects', role), {}),
            (('observation', 'worker_state'), 'STOPPED'),
            (('observation', 'db_enabled'), True),
            (('observation', 'admission'), True),
        ]
        before_journal = self.journal_path.read_bytes()
        for path, value in changes:
            with self.subTest(path=path, value=value):
                self.fresh = copy.deepcopy(valid)
                current = self.fresh
                for key in path[:-1]:
                    current = current[key]
                if value is None:
                    del current[path[-1]]
                else:
                    current[path[-1]] = value
                with self.assertRaisesRegex(core.ReleaseError, 'LEGACY_REGISTRATION_EXTERNAL_DRIFT'):
                    legacy.registration_sample_projection(self.fresh)
                # Invalid control combinations may be refused by the existing
                # observation gate before the new comparison; either must reject.
                with self.assertRaises(core.ReleaseError):
                    self.resume()
                self.assertEqual(self.journal_path.read_bytes(), before_journal)
        for change in ('missing-other', 'extra', 'missing-id', 'missing-object'):
            with self.subTest(change=change):
                self.fresh = copy.deepcopy(valid)
                if change == 'missing-other':
                    del self.fresh['runtime_observations']['api']
                elif change == 'extra':
                    self.fresh['runtime_observations']['unknown'] = copy.deepcopy(
                        self.fresh['runtime_observations']['api'])
                elif change == 'missing-id':
                    del self.fresh['objects'][role]['id']
                else:
                    del self.fresh['objects'][role]
                with self.assertRaisesRegex(core.ReleaseError, 'LEGACY_REGISTRATION_EXTERNAL_DRIFT'):
                    self.resume()

    def test_absent_worker_presence_changes_remain_strict(self):
        for sample in (self.first, self.fresh):
            self.absent_worker(sample)
        self.register()
        self.fresh['runtime_observations']['proxmox-refresh-worker'] = legacy.runtime_observation(
            self.rows['proxmox-refresh-worker'])
        with self.assertRaisesRegex(core.ReleaseError, 'LEGACY_REGISTRATION_EXTERNAL_DRIFT'):
            self.resume()
        # Both snapshots individually qualify, but observation presence differs.
        saved = core.read_private_json(self.journal_path)
        saved['sample']['runtime_observations']['proxmox-refresh-worker'] = copy.deepcopy(
            self.fresh['runtime_observations']['proxmox-refresh-worker'])
        self.journal_path.write_bytes(core.canonical_bytes(saved))
        self.absent_worker(self.fresh)
        with self.assertRaisesRegex(core.ReleaseError, 'LEGACY_REGISTRATION_EXTERNAL_DRIFT'):
            self.resume()


if __name__ == '__main__':
    unittest.main(verbosity=2)
