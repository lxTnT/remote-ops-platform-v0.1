"""Public commands with real material, configuration, files and journals.

Only daemon/DB effects are synthetic. Compose rendering is the approved real
binary; no current pointer or runtime file is seeded by this fixture.
"""
import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
from runtime_release.application import RuntimeApplication  # noqa: E402
from runtime_release.cli import main  # noqa: E402
from runtime_release.config import (  # noqa: E402
    CONTROLLED_CAPABILITY_KEY, SubprocessComposeRenderer, parse_env,
    synthetic_role_snapshots_from_compose,
)
from runtime_release.core import ReleaseError  # noqa: E402
from runtime_release.material import prepare_release  # noqa: E402
from runtime_release.operations import FakeActionAdapter  # noqa: E402
from test_runtime_release_config import actual_env_text  # noqa: E402
import test_runtime_release_material as material_fixture  # noqa: E402
SOURCE = material_fixture.SOURCE


@unittest.skipUnless(os.name == 'posix' and os.environ.get('REMOTEOPS_TEST_COMPOSE'),
                     'requires authorized isolated Linux and real Compose')
class PublicProductionChainTests(unittest.TestCase):
    def setUp(self):
        fixture = material_fixture.MaterialTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.root = fixture.root
        self.target = self.root / 'target'
        result = prepare_release(fixture.native, output_root=self.target,
            source_commit=SOURCE, version='v2.0.0-rc.1', source_root=fixture.source_root,
            change_notes='Synthetic private material.\n')
        self.assertEqual(result.status, 'MATERIAL_READY')
        self.registry = self.root / 'registry'
        self.registry.mkdir(mode=0o700)
        self.renderer = SubprocessComposeRenderer(os.environ['REMOTEOPS_TEST_COMPOSE'])
        self.adapter = FakeActionAdapter(db_enabled=False, env_enabled=False)
        self.app = RuntimeApplication(self.registry, 'synthetic', self.target,
                                     adapter=self.adapter)
        values = parse_env(actual_env_text())
        values.update(self.app._material_config_fields(result.version_record, self.target))
        values[CONTROLLED_CAPABILITY_KEY] = 'false'
        template = (self.target / 'templates/docker-compose.yml').read_text()
        actual = self.renderer.render_json(template, values, project_directory=str(self.target))
        roles = synthetic_role_snapshots_from_compose(actual, values)
        snapshot = {'environment': 'synthetic', 'source': {'version_root': str(self.target),
                    'source_commit': SOURCE}, 'values': values,
                    'role_values': {name: role.to_mapping() for name, role in roles.items()}}
        self.snapshot = self.root / 'synthetic-snapshot.json'
        self.snapshot.write_text(json.dumps(snapshot))
        self.snapshot.chmod(0o600)

    def command(self, *args, expect=0):
        out, err = io.StringIO(), io.StringIO()
        # Host-runtime is an explicit trusted input. Runtime env, Compose,
        # revision and current pointer are produced only by the public facade.
        descriptor = self.app.registry_root / 'host-runtime.json'
        if self.app.registry_root.exists() and not descriptor.exists():
            descriptor.write_text(json.dumps({'python': str(Path(sys.executable).resolve()),
                'path': [str(Path(os.environ['REMOTEOPS_TEST_COMPOSE']).parent), '/usr/local/bin', '/usr/bin']}))
            descriptor.chmod(0o600)
        def fresh_application(**kwargs):
            fail_owner = self.app.owner_controller.fail_publication
            self.app = RuntimeApplication(**kwargs, adapter=self.adapter)
            self.app.owner_controller.fail_publication = fail_owner
            return self.app
        code = main(['--registry-root', str(self.registry), '--environment', 'synthetic',
                     '--version-directory', str(self.target), *args],
                    application_factory=fresh_application, stdout=out, stderr=err)
        self.assertEqual(code, expect, out.getvalue() + err.getvalue())
        return json.loads((out.getvalue() or err.getvalue()).strip())

    def prepare(self):
        self.command('config', 'import', '--snapshot', str(self.snapshot), '--revision', 'r1')
        result = self.command('config', 'prepare', '--target-revision', 'r1')
        self.assertEqual(result['status'], 'CONFIGURED')
        self.assertIsNone(self.app.store.current())
        self.assertIsNone(self.app.store.read_active_selection())
        self.assertEqual(parse_env((self.target / '.env').read_text())[CONTROLLED_CAPABILITY_KEY], 'false')
        return result

    def test_new_material_public_configuration_and_deployment_commit(self):
        self.assertFalse((self.target / '.env').exists())
        self.assertFalse((self.target / 'docker-compose.yml').exists())
        self.prepare()
        plan = self.root / 'deploy-plan.json'
        self.command('deploy', 'plan', '--target-revision', 'r1', '--services', 'api', '--output', str(plan))
        result = self.command('deploy', 'apply', '--plan', str(plan))
        self.assertEqual(result['status'], 'COMPLETE')
        self.assertEqual(self.app.store.current().revision, 'r1')
        self.assertEqual(self.app.store.read_active_selection()['source_commit'], SOURCE)

    def test_configuration_partial_publish_reuses_original_stage(self):
        self.command('config', 'import', '--snapshot', str(self.snapshot), '--revision', 'r1')
        operation = '11111111-1111-1111-1111-111111111111'
        from runtime_release import application
        atomic = application.atomic_write
        def interrupted(path, *args, **kwargs):
            if Path(path) == self.target / 'docker-compose.yml':
                raise ReleaseError('PUBLICATION_UNKNOWN')
            return atomic(path, *args, **kwargs)
        with patch('runtime_release.application.atomic_write', side_effect=interrupted):
            self.command('config', 'prepare', '--target-revision', 'r1', '--operation-id', operation, expect=1)
        staged = (self.app.registry_root / 'preparations' / operation / '.env').read_bytes()
        self.assertIsNone(self.app.store.current())
        result = self.command('config', 'prepare', '--target-revision', 'r1', '--operation-id', operation)
        self.assertEqual(result['status'], 'CONFIGURED')
        self.assertEqual((self.target / '.env').read_bytes(), staged)

    def test_configuration_and_deployment_reject_external_drift(self):
        self.prepare()
        plan = self.root / 'deploy-plan.json'
        self.command('deploy', 'plan', '--target-revision', 'r1', '--services', 'api', '--output', str(plan))
        with (self.target / '.env').open('ab') as stream:
            stream.write(b'OTHER=external\n')
        self.command('deploy', 'apply', '--plan', str(plan), expect=1)
        self.assertNotIn('up', self.adapter.calls)
        self.assertIsNone(self.app.store.current())
        self.assertIsNone(self.app.store.read_active_selection())

    def deploy(self):
        self.prepare()
        plan = self.root / 'deploy-plan.json'
        self.command('deploy', 'plan', '--target-revision', 'r1', '--services', 'api', '--output', str(plan))
        self.assertEqual(self.command('deploy', 'apply', '--plan', str(plan))['status'], 'COMPLETE')

    def enable_with_original_env_producer(self):
        import importlib.util
        from runtime_release.core import atomic_write
        path = self.target / 'scripts/proxmox-refresh-env.py'
        spec = importlib.util.spec_from_file_location('synthetic_original_env', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        original = self.adapter.enable
        def effect(*, reason):
            result = original(reason=reason)
            raw = (self.target / '.env').read_bytes()
            atomic_write(self.target / '.env', module.enabled_bytes(raw), expected=raw)
            return result
        return patch.object(self.adapter, 'enable', side_effect=effect)

    def test_public_control_source_and_owner_resume_do_not_replay_effects(self):
        self.deploy()
        with self.enable_with_original_env_producer():
            self.command('pve', 'enable')
        observation = self.app.resolver.resolve(environment='synthetic', version_root=str(self.target),
                                                source_commit=SOURCE, config_revision='r2')
        self.assertTrue(observation.value)
        self.command('pve', 'disable')
        self.assertEqual(parse_env((self.target / '.env').read_text())[CONTROLLED_CAPABILITY_KEY], 'true')
        owned_capability = parse_env((self.target / '.env').read_text())[CONTROLLED_CAPABILITY_KEY]
        self.assertFalse(self.adapter.db_enabled)
        self.app.owner_controller.fail_publication = True
        pending = self.command('pve', 'restore-off')
        self.assertEqual(pending['status'], 'FINALIZATION_PENDING')
        counts = (self.adapter.calls.count('disable'), self.adapter.calls.count('enable'))
        self.app.owner_controller.fail_publication = False
        resumed = self.command('deploy', 'resume', '--operation-id', pending['operation_id'])
        self.assertEqual(resumed['status'], 'COMMITTED')
        self.assertEqual((self.adapter.calls.count('disable'), self.adapter.calls.count('enable')), counts)
        # R1 restore-off keeps the verified owned capability (true here),
        # while DB admission and the worker remain OFF.
        self.assertEqual(parse_env((self.target / '.env').read_text())[CONTROLLED_CAPABILITY_KEY], owned_capability)
        self.assertFalse(self.adapter.db_enabled)
        self.assertEqual(self.adapter.worker_state, 'STOPPED')

    def test_public_control_metadata_resume_rejects_external_bytes(self):
        self.deploy()
        owner_path = self.app.registry_root / 'owner/current.json'
        before_owner = owner_path.read_bytes()
        from runtime_release import application
        atomic = application.atomic_write
        def interrupted(path, *args, **kwargs):
            if Path(path) == owner_path:
                raise ReleaseError('PUBLICATION_UNKNOWN')
            return atomic(path, *args, **kwargs)
        with self.enable_with_original_env_producer(), patch('runtime_release.application.atomic_write', side_effect=interrupted):
            pending = self.command('pve', 'enable')
        self.assertEqual(pending['status'], 'FINALIZATION_PENDING')
        counts = self.adapter.calls.count('enable')
        with (self.target / '.env').open('ab') as stream:
            stream.write(b'OTHER=external\n')
        resumed = self.command('deploy', 'resume', '--operation-id', pending['operation_id'])
        self.assertEqual(resumed['status'], 'UNKNOWN')
        self.assertEqual(self.adapter.calls.count('enable'), counts)
        self.assertEqual(owner_path.read_bytes(), before_owner)

    def test_public_control_metadata_failure_resumes_without_control(self):
        self.deploy()
        owner_path = self.app.registry_root / 'owner/current.json'
        from runtime_release import application
        atomic = application.atomic_write
        def interrupted(path, *args, **kwargs):
            if Path(path) == owner_path:
                raise ReleaseError('PUBLICATION_UNKNOWN')
            return atomic(path, *args, **kwargs)
        with self.enable_with_original_env_producer(), patch('runtime_release.application.atomic_write', side_effect=interrupted):
            pending = self.command('pve', 'enable')
        self.assertEqual(pending['status'], 'FINALIZATION_PENDING')
        counts = self.adapter.calls.count('enable')
        resumed = self.command('deploy', 'resume', '--operation-id', pending['operation_id'])
        self.assertEqual(resumed['phase'], 'COMPLETE')
        self.assertEqual(self.adapter.calls.count('enable'), counts)
        self.assertTrue(self.app.resolver.resolve(environment='synthetic', version_root=str(self.target),
                                                source_commit=SOURCE, config_revision='r2').value)

    def test_accepted_active_source_prepares_new_target_and_preserves_pointer(self):
        self.deploy()
        with self.enable_with_original_env_producer():
            self.command('pve', 'enable')
        old_root = self.target
        values = parse_env((old_root / '.env').read_text())
        actual = self.renderer.render_json((old_root / 'templates/docker-compose.yml').read_text(),
                                          values, project_directory=str(old_root))
        roles = synthetic_role_snapshots_from_compose(actual, values)
        snapshot = {'environment': 'synthetic', 'source': {'version_root': str(old_root),
                    'source_commit': SOURCE}, 'values': values,
                    'role_values': {name: role.to_mapping() for name, role in roles.items()}}
        self.snapshot.write_text(json.dumps(snapshot))
        fixture = material_fixture.MaterialTests()
        with patch.object(material_fixture, 'SOURCE', 'b' * 40):
            fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        new_root = fixture.root / 'next-target'
        prepare_release(fixture.native, output_root=new_root, source_commit='b' * 40,
                        version='v2.0.0-rc.2', source_root=fixture.source_root, change_notes='Next synthetic.\n')
        self.target = new_root
        self.app = RuntimeApplication(self.registry, 'synthetic', new_root,
                                     adapter=self.adapter)
        self.command('config', 'import', '--snapshot', str(self.snapshot), '--revision', 'r2')
        self.command('config', 'prepare', '--target-revision', 'r2')
        self.assertEqual(parse_env((new_root / '.env').read_text())[CONTROLLED_CAPABILITY_KEY], 'true')
        self.assertEqual(self.app.store.current().revision, 'r1')
        self.assertEqual(self.app.store.read_active_selection()['version_root'], str(old_root))
        plan = self.root / 'next-deploy-plan.json'
        self.command('deploy', 'plan', '--target-revision', 'r2', '--services', 'api', '--output', str(plan))
        self.assertEqual(self.app.store.current().revision, 'r1')

    def pending_deployment(self):
        self.prepare()
        plan = self.root / 'deploy-plan.json'
        self.command('deploy', 'plan', '--target-revision', 'r1', '--services', 'api', '--output', str(plan))
        with patch('runtime_release.config.CurrentConfigStore.write_active_selection', side_effect=ReleaseError('PUBLICATION_UNKNOWN')):
            pending = self.command('deploy', 'apply', '--plan', str(plan))
        self.assertEqual(pending['status'], 'FINALIZATION_PENDING')
        self.assertIsNone(self.app.store.current())
        self.assertIsNone(self.app.store.read_active_selection())
        return pending

    def test_public_activation_metadata_resume_reuses_confirmed_effects(self):
        pending = self.pending_deployment()
        calls = self.adapter.calls.count('up')
        resumed = self.command('deploy', 'resume', '--operation-id', pending['operation_id'])
        self.assertEqual(resumed['status'], 'COMPLETE')
        self.assertEqual(self.adapter.calls.count('up'), calls)
        self.assertEqual(self.app.store.current().revision, 'r1')

    def test_public_activation_metadata_resume_rejects_compose_drift(self):
        pending = self.pending_deployment()
        calls = self.adapter.calls.count('up')
        with (self.target / 'docker-compose.yml').open('ab') as stream:
            stream.write(b'# external bytes\n')
        resumed = self.command('deploy', 'resume', '--operation-id', pending['operation_id'])
        self.assertEqual(resumed['status'], 'UNKNOWN')
        self.assertEqual(self.adapter.calls.count('up'), calls)
        self.assertIsNone(self.app.store.current())
        self.assertIsNone(self.app.store.read_active_selection())

    def test_approved_ordinary_projection_survives_next_public_config_plan(self):
        self.deploy()
        snapshot = json.loads(self.snapshot.read_text())
        for base, target, level in (('r1', 'r2', 'DEBUG'), ('r2', 'r3', 'WARNING')):
            snapshot['values'] = parse_env((self.target / '.env').read_text())
            snapshot['values']['APP_LOG_LEVEL'] = level
            self.snapshot.write_text(json.dumps(snapshot))
            self.command('config', 'import', '--snapshot', str(self.snapshot), '--revision', target)
            plan = self.root / f'{target}-config-plan.json'
            self.command('config', 'plan', '--base-revision', base, '--target-revision', target,
                         '--fields', 'APP_LOG_LEVEL', '--output', str(plan))
            result = self.command('config', 'apply', '--plan', str(plan))
            self.assertEqual(result['status'], 'COMMITTED')
            self.assertEqual(self.app.store.current().revision, target)
            self.assertEqual(parse_env((self.target / '.env').read_text())['APP_LOG_LEVEL'], level)


if __name__ == '__main__':
    unittest.main()
