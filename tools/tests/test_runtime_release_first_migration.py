"""First migration public contract; synthetic external daemon/DB only."""
import io
import os
import json
import sys
import unittest
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
from runtime_release.cli import main
from runtime_release.application import RuntimeApplication
from runtime_release.core import ReleaseError, canonical_bytes, sha256
from runtime_release.config import CurrentConfigStore, RUNTIME_ROLE_NAMES, ConfigRevision, SourceIdentity, import_actual
from runtime_release import legacy
from runtime_release.operations import OperationEngine, OperationPlan, FakeActionAdapter, ActionOutcome
from test_runtime_release_config import actual_env_text, actual_values, role_snapshots


class BootstrapDispatchTests(unittest.TestCase):
    def test_ordinary_deploy_retains_required_service_selection(self):
        out,err=io.StringIO(),io.StringIO()
        code=main(['--environment','synthetic','deploy','plan','--target-revision','r1',
                   '--output','/synthetic/plan.json'],stdout=out,stderr=err)
        self.assertEqual(code,2)
        self.assertEqual(json.loads(err.getvalue())['code'],'CLI_INPUT_INVALID')
    def test_register_dispatches_before_unavailable_runtime_constructor(self):
        class Factory:
            @classmethod
            def bootstrap_request(cls, **kwargs):
                self.assertEqual(kwargs['request']['command'], 'legacy register')
                return {'status': 'REGISTERED', 'operation_id': kwargs['request']['operation_id']}

            def __init__(self, **kwargs):
                self.fail('empty registry must not enter runtime root selection')

        out, err = io.StringIO(), io.StringIO()
        result = main(['--environment', 'synthetic', 'legacy', 'register', '--input',
                       '/synthetic/input.json', '--operation-id',
                       '11111111-1111-1111-1111-111111111111'],
                      application_factory=Factory, stdout=out, stderr=err)
        self.assertEqual(result, 0, err.getvalue())
        self.assertEqual(json.loads(out.getvalue())['status'], 'REGISTERED')

    def test_resume_dispatches_before_runtime_constructor(self):
        class Factory:
            @classmethod
            def bootstrap_request(cls, **kwargs):
                return {'status': 'REGISTERED'}

            def __init__(self, **kwargs):
                self.fail('registration journal alone must be sufficient')

        out, err = io.StringIO(), io.StringIO()
        code = main(['--environment', 'synthetic', 'deploy', 'resume', '--operation-id',
                     '11111111-1111-1111-1111-111111111111'],
                    application_factory=Factory, stdout=out, stderr=err)
        self.assertEqual(code, 0, err.getvalue())


class _WindowsLock:
    """Only the missing Windows POSIX seam; Linux uses real high/low FD."""
    def __init__(self, *args): pass
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def assert_valid(self): pass
    def control(self, *args): return nullcontext(self)


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.registry = self.root / 'registry'
        self.registry.mkdir(mode=0o700)
        self.package = self.root / 'old'
        self.old = self.package / 'deploy/p2-003'
        self.old.mkdir(parents=True)
        static = {'SOURCE-COMMIT.txt': (legacy.LEGACY_SOURCE + '\n').encode(),
                  'deploy/p2-003/docker-compose.yml': b'services: {}\n',
                  'deploy/p2-003/scripts/proxmox-refresh-control.sh': b'#!/bin/sh\nexit 0\n',
                  'deploy/p2-003/scripts/proxmox-refresh-env.py': b'# synthetic\n',
                  'deploy/p2-003/scripts/runtime-env.sh': b'#!/bin/sh\nexit 0\n'}
        for relative, data in static.items():
            path = self.package / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        manifest = ''.join(sha256(data) + '  ' + name + '\n' for name, data in sorted(static.items())).encode()
        (self.package / 'MANIFEST-SHA256.txt').write_bytes(manifest)
        (self.old / '.env').write_bytes(actual_env_text().encode())
        (self.old / '.env').chmod(0o600)
        roles = role_snapshots(actual=True)
        values = actual_values()
        for role in ('api', 'sync-worker', 'revoke-worker', 'proxmox-refresh-worker'):
            roles[role] = replace(roles[role], image=values['API_IMAGE'])
        for role in ('gateway', 'gateway-worker'):
            roles[role] = replace(roles[role], image=values['GATEWAY_IMAGE'])
        roles['frontend'] = replace(roles['frontend'], image=values['FRONTEND_IMAGE'])
        self.sample = {'values': values, 'role_values': {name: role.to_mapping() for name, role in roles.items()},
                       'guac_schema_sha256': 'e' * 64, 'objects': {},
                       'observation': {'env_enabled': True, 'db_enabled': True, 'admission': True,
                                       'worker_state': 'RUNNING', 'inflight': False}}
        password=self.root/'synthetic-password';password.write_bytes(b'synthetic-only');password.chmod(0o600)
        secret_actual={'values':{'APP_DB_PASSWORD_FILE':str(password)},'roles':{role:{'source':'synthetic'} for role in RUNTIME_ROLE_NAMES},'sources':{'synthetic':{}}}
        secret_render={'services':{role:{'secrets':[]} for role in RUNTIME_ROLE_NAMES},'secrets':{'app_db_password':{'file':str(password)}}}
        secret_render['services']['api']['secrets']=['app_db_password']
        self.sample['secret_file_bindings']=legacy.read_secret_file_bindings(secret_actual,{'synthetic':secret_render})
        self.operation = '11111111-1111-1111-1111-111111111111'
        now = datetime.now(timezone.utc)
        self.payload = {'task': 'GOV-V2-04A', 'operation_id': self.operation, 'environment': 'synthetic',
                        'source_commit': legacy.LEGACY_SOURCE, 'version_root': str(self.package),
                        'manifest_sha256': sha256(manifest),
                        'window': {'status': 'APPROVED', 'contract': 'GOV04', 'exclusive': True,
                                   'operation_id': self.operation, 'environment': 'synthetic',
                                   'project': 'synthetic', 'source_commit': legacy.LEGACY_SOURCE,
                                   'version_root': str(self.package),
                                   'opens_at': (now - timedelta(minutes=1)).isoformat(),
                                   'expires_at': (now + timedelta(hours=1)).isoformat()}}
        # Actual fixture project is read from env, not selected by caller.
        self.payload['window']['project'] = values['COMPOSE_PROJECT_NAME']
        self.input = self.root / 'input.json'
        self.write_input()
        parent = self
        class Collector:
            def sample(self, payload, layout): return json.loads(json.dumps(parent.sample))
        class Factory(RuntimeApplication):
            @classmethod
            def bootstrap_request(cls, **kwargs):
                return super().bootstrap_request(**kwargs, collector=Collector(),
                    high_lock_path=parent.root / 'high.lock', control_lock_path=parent.root / 'low.lock')
        self.factory = Factory
        if os.name != 'posix':
            self.addCleanup(patch.stopall)
            patch('runtime_release.legacy.HighMutex', _WindowsLock).start()
            patch('runtime_release.core.fsync_directory', lambda path: None).start()

    def write_input(self):
        self.input.write_bytes(canonical_bytes(self.payload))
        self.input.chmod(0o600)

    def command(self, *args, expect=0):
        out, err = io.StringIO(), io.StringIO()
        code = main(['--registry-root', str(self.registry), '--environment', 'synthetic', *args],
                    application_factory=self.factory, stdout=out, stderr=err)
        self.assertEqual(code, expect, out.getvalue() + err.getvalue())
        return json.loads(out.getvalue() or err.getvalue())

    def register(self, expect=0):
        return self.command('legacy', 'register', '--input', str(self.input),
                            '--operation-id', self.operation, expect=expect)

    def test_empty_registry_on_off_public_register_and_repeated_confirmation(self):
        for enabled in (True, False):
            with self.subTest(original_db=enabled):
                self.registry = self.root / ('registry-' + str(enabled))
                self.registry.mkdir(mode=0o700)
                self.sample['observation'].update(db_enabled=enabled, admission=enabled,
                                                  worker_state='RUNNING' if enabled else 'STOPPED')
                before = (self.old / '.env').read_bytes()
                self.assertEqual(self.register()['status'], 'REGISTERED')
                store = CurrentConfigStore(self.registry / 'synthetic', environment='synthetic')
                self.assertEqual(store.current().revision, 'legacy-' + self.operation)
                self.assertEqual(store.read_active_selection()['source_commit'], legacy.LEGACY_SOURCE)
                owned = json.loads((self.registry / 'synthetic/owner/current.json').read_bytes())
                self.assertTrue(owned['value'])  # legitimate OFF can retain env=true
                self.assertEqual(owned['producer'], 'initial_import')
                self.assertEqual((self.old / '.env').read_bytes(), before)
                self.assertEqual(self.register()['status'], 'REGISTERED')

    def test_journal_only_interruption_fresh_resume_and_pending_guard(self):
        real_write = legacy.atomic_write
        def interrupted(path, *args, **kwargs):
            if str(path).endswith('.json') and Path(path).parent.name != 'journal':
                raise ReleaseError('TEST_PUBLICATION_INTERRUPTED')
            return real_write(path, *args, **kwargs)
        with patch('runtime_release.legacy.atomic_write', side_effect=interrupted):
            self.register(expect=1)
        env = self.registry / 'synthetic'
        self.assertEqual([path.relative_to(env).as_posix() for path in env.rglob('*') if path.is_file()],
                         ['journal/' + self.operation + '.json'])
        self.assertEqual(self.command('status')['status'], 'REGISTERING')
        with self.assertRaisesRegex(ReleaseError, 'LEGACY_REGISTRATION_PENDING'):
            CurrentConfigStore(env, environment='synthetic').current()
        self.assertEqual(self.command('deploy', 'resume', '--operation-id', self.operation)['status'], 'REGISTERED')

    def test_partial_publish_third_value_and_input_drift_rejected(self):
        real_write = legacy.atomic_write
        def interrupted(path, *args, **kwargs):
            if Path(path).name == 'current.json' and Path(path).parent.name == 'owner':
                raise ReleaseError('TEST_PUBLICATION_INTERRUPTED')
            return real_write(path, *args, **kwargs)
        with patch('runtime_release.legacy.atomic_write', side_effect=interrupted):
            self.register(expect=1)
        destination = self.registry / 'synthetic/legacy-acceptance.json'
        destination.write_bytes(b'{"third":true}\n')
        destination.chmod(0o600)
        result = self.command('deploy', 'resume', '--operation-id', self.operation, expect=1)
        self.assertEqual(result['code'], 'LEGACY_REGISTRATION_EXTERNAL_DRIFT')
        self.payload['task'] = 'changed'
        self.write_input()
        self.assertEqual(self.register(expect=1)['code'], 'LEGACY_REGISTRATION_CONFLICT')

    def test_observation_drift_and_contradiction_rejected(self):
        self.sample['observation']['db_enabled'] = False
        self.assertEqual(self.register(expect=1)['code'], 'LEGACY_CONTROL_UNVERIFIED')
        self.sample['observation'].update(db_enabled=True)
        self.register()
        self.sample['observation'].update(db_enabled=False, admission=False, worker_state='STOPPED')
        self.assertEqual(self.command('deploy', 'resume', '--operation-id', self.operation, expect=1)['code'],
                         'LEGACY_REGISTRATION_EXTERNAL_DRIFT')

    def test_only_actual_two_host_fields_relocate_credentials_and_database_preserved(self):
        source = SourceIdentity(str(self.package), legacy.LEGACY_SOURCE)
        draft = import_actual(self.sample['values'], environment='synthetic', source=source,
                              role_values=self.sample['role_values'])
        revision = ConfigRevision.from_draft('prepared', draft)
        locations = {'app-mysql': {'cid': 'a'*64, 'network_id': 'c'*64, 'network': 'synthetic-app',
                                  'host': '192.0.2.10', 'port': 3306},
                     'gateway-db': {'cid': 'b'*64, 'network_id': 'd'*64, 'network': 'synthetic-gateway',
                                    'host': '192.0.2.20', 'port': 3306}}
        actual = legacy.relocated_values(revision, locations)
        fields = {'FE012_21_HOST_BACKEND_DATABASE_URL', 'FE012_21_HOST_GATEWAY_DATABASE_URL'}
        self.assertEqual({key for key in actual if actual[key] != revision.values[key]}, fields)
        self.assertEqual(actual['FE012_21_HOST_BACKEND_DATABASE_URL'],
                         revision.values['FE012_21_HOST_BACKEND_DATABASE_URL'].replace('127.0.0.1', '192.0.2.10'))
        self.assertEqual(dict(revision.values), draft.values)


class FiniteStageTests(unittest.TestCase):
    """Real journal/stage dispatch; daemon/control state explicitly synthetic.

    These tests do not sign material/configuration/H consumer acceptance.
    """
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.old = FakeActionAdapter(db_enabled=True, env_enabled=True)
        self.new = FakeActionAdapter(db_enabled=False, env_enabled=True)
        self.trace = []
        self.hold = None
        self.bad_gate = False
        self.expired_window = False
        parent = self
        objects = {role: {'id': format(index + 1, '064x')} for index, role in enumerate(legacy.MIGRATION_ROLES)}
        class External:
            def before_action(self):
                if parent.expired_window:
                    raise ReleaseError('LEGACY_WINDOW_INVALID')
            def admit(self, plan):
                parent.trace.append('admitted')
                return {'objects': objects, 'guac_schema_sha256': 'e'*64}
            def validate_stage_worker(self,plan,intent,low):
                low.assert_valid()
                return {'control_off':True}
            def stage_worker(self,plan,intent,low):
                low.assert_valid()
                parent.trace.append('worker-created')
                parent.worker={'object':{'id':'9'*64},'state':'created','never_started':True,
                    'source_commit':plan.source_commit,'version_root':plan.version_root,'revision':plan.target_revision}
                return ActionOutcome('PASS')
            def confirm_worker(self,intent,low):
                low.assert_valid()
                return None if parent.hold=='stage-worker' else parent.worker
            def assert_staged_worker(self,receipt,low):
                low.assert_valid()
                if receipt!=parent.worker:raise ReleaseError('TEST_WORKER_DRIFT')
            def final_worker(self,staged,enabled):
                return {**staged,'state':'running' if enabled else 'created','never_started':not enabled}
            def assert_final_worker(self,receipt,enabled):
                if receipt['state']!=('running' if enabled else 'created'):
                    raise ReleaseError('TEST_WORKER_DRIFT')
            def confirm_control(self, enabled):
                adapter = parent.new if enabled or 'writers-started' in parent.trace else parent.old
                if parent.hold == ('enable' if enabled else 'disable'):
                    return None
                return {'db_enabled': enabled} if adapter.db_enabled is enabled else None
            def stop_writers(self, intent):
                parent.trace.append('writers-stopped')
                return ActionOutcome('PASS')
            def confirm_stopped(self, intent):
                return None if parent.hold == 'stop-writers' else {'objects': intent}
            def recreate_data(self, plan, intent):
                parent.trace.append('data-recreated')
                return ActionOutcome('UNKNOWN' if parent.hold == 'recreate-data' else 'PASS')
            def confirm_data(self, intent):
                return None if parent.hold == 'recreate-data' else {'objects': intent['objects'], 'locations': {}}
            def assert_data(self, receipt):
                parent.trace.append('data-checked')
            def database_gates(self, plan, data, baseline):
                parent.trace.extend(['backend-h', 'gateway-h', 'guac-auth', 'guac-schema'])
                return dict.fromkeys(('backend_h', 'gateway_h', 'guac_auth', 'guac_schema'), not parent.bad_gate)
            def assert_writers_stopped(self, baseline):
                if 'writers-started' in parent.trace:
                    raise ReleaseError('TEST_WRITERS_ALREADY_RUNNING')
            def confirm_writers(self, intent):
                if parent.hold == 'start-writers':
                    return None
                return {'objects': intent}
        self.old.migration_runtime = External()
        self.new.migration_runtime = External()
        original_up = self.old.up
        def up(*args, **kwargs):
            self.trace.append('writers-started')
            return original_up(*args, **kwargs)
        self.old.up = up
        def resolver(plan, context, high):
            high.assert_valid()
            self.trace.append('config-resolved')
            revision=self.engine.revision_store.read_revision(plan.target_revision)
            context['derivation']={'status':'PUBLISHED','prepared_revision':plan.target_revision,
                'target_revision':plan.target_revision,'plan_sha256':sha256(canonical_bytes(plan.as_dict())),
                'revision_fingerprint':revision.fingerprint,
                'locations':{role:{'cid':format(index+1,'064x'),'network_id':'c'*64,
                    'network':'synthetic','host':'127.0.0.1','port':3306} for index,role in enumerate(legacy.HOST_FIELDS)},
                'env_sha256':plan.metadata['target_env_sha256'],'compose_sha256':plan.metadata['target_compose_sha256'],
                'files':{name:{'target_identity':legacy.file_identity(self.root/'target'/name),
                    'target_sha256':sha256((self.root/'target'/name).read_bytes())} for name in ('.env','docker-compose.yml')}}
            self.engine._write_journal(context)
        self.engine = OperationEngine(root=self.root / 'target', environment='synthetic', project='synthetic',
            adapter=self.old, journal_dir=self.root / 'registry/journal',
            high_lock_path=self.root / 'high.lock', control_lock_path=self.root / 'low.lock',
            migration_resolver=resolver, target_adapter_factory=lambda plan: self.new)
        self.plan = OperationPlan('22222222-2222-2222-2222-222222222222', 'deploy', 'synthetic',
            'synthetic', 'prepared', str(self.root / 'target'), 'a'*40, legacy.MIGRATION_ROLES, ('pve',),
            base_revision='legacy', metadata={'profile': 'legacy-migrate',
                'previous_source_commit': legacy.LEGACY_SOURCE, 'previous_version_root': str(self.root / 'old'),
                'target_env_sha256': 'b'*64, 'target_compose_sha256': 'c'*64})
        if os.name != 'posix':
            self.addCleanup(patch.stopall)
            patch('runtime_release.operations.HighMutex', _WindowsLock).start()
            patch('runtime_release.core.fsync_directory', lambda path: None).start()
        self.bind_store()

    def bind_store(self):
        store = CurrentConfigStore(self.engine.journal_dir.parent, environment='synthetic')
        draft = import_actual(actual_values(), environment='synthetic',
            source=SourceIdentity(str(self.root / 'old'), legacy.LEGACY_SOURCE),
            role_values=role_snapshots(actual=True))
        old = ConfigRevision.from_draft('legacy', draft)
        target = ConfigRevision.from_draft('prepared', replace(draft,
            source=SourceIdentity(str(self.root / 'target'), 'a'*40)))
        store.bootstrap(old)
        store._write_immutable_revision(target)
        self.engine.revision_store = self.engine.active_store = store
        target_root=self.root/'target'
        target_root.mkdir(mode=0o700,exist_ok=True)
        (target_root/'.env').write_bytes(actual_env_text().encode());(target_root/'.env').chmod(0o600)
        (target_root/'docker-compose.yml').write_bytes(b'services: {}\n');(target_root/'docker-compose.yml').chmod(0o600)
        self.plan=replace(self.plan,metadata={**self.plan.metadata,
            'target_env_sha256':sha256((target_root/'.env').read_bytes()),
            'target_compose_sha256':sha256((target_root/'docker-compose.yml').read_bytes())})

    def test_gate_order_on_and_off_and_original_intent(self):
        for original_on in (True, False):
            with self.subTest(original_on=original_on):
                self.engine.journal_dir = self.root / str(original_on) / 'journal'
                self.bind_store()
                self.engine.adapter = self.old
                self.trace.clear()
                self.old.db_enabled = self.old.admission = original_on
                self.old.worker_state = 'RUNNING' if original_on else 'STOPPED'
                self.new.db_enabled = self.new.admission = False
                self.new.worker_state = 'STOPPED'
                result = self.engine.apply(self.plan)
                self.assertEqual(result.status, 'COMPLETE', result.detail)
                self.assertEqual(result.admission_before, original_on)
                self.assertLess(self.trace.index('writers-stopped'), self.trace.index('data-recreated'))
                self.assertLess(self.trace.index('config-resolved'), self.trace.index('backend-h'))
                self.assertLess(self.trace.index('guac-schema'), self.trace.index('writers-started'))
                self.assertIs(self.engine.effect_adapter(self.plan), self.new)
                self.assertEqual(self.new.db_enabled, original_on)
                journal = json.loads(Path(result.journal_path).read_bytes())
                self.assertEqual(journal['original_observation']['admission'], original_on)
                self.assertEqual(journal['plan'], self.plan.as_dict())

    def test_unknown_every_external_stage_is_observed_without_replay(self):
        for action in ('disable', 'stop-writers', 'recreate-data', 'stage-worker', 'start-writers', 'enable'):
            with self.subTest(action=action):
                self.setUp()
                self.hold = action
                pending = self.engine.apply(self.plan)
                self.assertEqual(pending.status, 'UNKNOWN')
                before = list(self.trace)
                old_disable_count = self.old.calls.count('disable')
                new_enable_count = self.new.calls.count('enable')
                still = self.engine.resume(self.plan.operation_id)
                self.assertEqual(still.status, 'UNKNOWN')
                self.assertEqual(self.trace.count('writers-stopped'), before.count('writers-stopped'))
                self.assertEqual(self.trace.count('data-recreated'), before.count('data-recreated'))
                self.assertEqual(self.trace.count('writers-started'), before.count('writers-started'))
                self.assertEqual(self.trace.count('worker-created'), before.count('worker-created'))
                self.assertEqual(self.old.calls.count('disable'), old_disable_count)
                self.assertEqual(self.new.calls.count('enable'), new_enable_count)
                self.hold = None
                resumed = self.engine.resume(self.plan.operation_id)
                self.assertEqual(resumed.status, 'COMPLETE', resumed.detail)
                journal = json.loads(Path(resumed.journal_path).read_bytes())
                self.assertEqual(journal['migration_effects'][action]['state'], 'CONFIRMED')

    def test_failed_database_gates_never_start_writer_and_same_uuid_continues(self):
        self.bad_gate = True
        pending = self.engine.apply(self.plan)
        self.assertEqual(pending.status, 'UNKNOWN')
        self.assertNotIn('writers-started', self.trace)
        self.bad_gate = False
        self.assertEqual(self.engine.resume(self.plan.operation_id).status, 'COMPLETE')
        self.assertEqual(self.trace.count('data-recreated'), 1)
        self.assertEqual(self.old.calls.count('disable'), 1)

    def test_unissued_effect_after_intent_interruption_can_continue_same_uuid(self):
        write = self.engine._write_journal
        interrupted = {'once':False}
        def stop_after_intent(context):
            write(context)
            if (not interrupted['once'] and context.get('migration_effects', {}).get('disable', {}).get('state') == 'NOT_ISSUED'):
                interrupted['once']=True
                raise ReleaseError('TEST_INTENT_INTERRUPTED')
        with patch.object(self.engine,'_write_journal',side_effect=stop_after_intent):
            result=self.engine.apply(self.plan)
        self.assertEqual(result.status,'UNKNOWN')
        self.assertNotIn('disable',self.old.calls)
        self.assertEqual(self.engine.resume(self.plan.operation_id).status,'COMPLETE')
        self.assertEqual(self.old.calls.count('disable'),1)

    def test_expired_window_keeps_effect_not_issued_and_maintenance_pending(self):
        self.expired_window=True
        result=self.engine.apply(self.plan)
        self.assertEqual(result.status,'UNKNOWN')
        self.assertNotIn('disable',self.old.calls)
        journal=json.loads(Path(result.journal_path).read_bytes())
        self.assertEqual(journal['migration_effects']['disable']['state'],'NOT_ISSUED')
        self.expired_window=False
        self.assertEqual(self.engine.resume(self.plan.operation_id).status,'COMPLETE')
