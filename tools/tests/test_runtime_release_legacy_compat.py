"""GOV-V2-04C accepted structure/oracle; no daemon or business access."""

import copy
import hashlib
from dataclasses import replace
import os
from pathlib import Path
import sys
import json
import subprocess
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
from runtime_release.core import ReleaseError
from runtime_release.legacy import validate_container, verify_legacy_source, load_actual_binding
from runtime_release.config import import_actual, effective_container_commands, RUNTIME_ROLE_NAMES


IMAGE_ID = 'sha256:' + 'a' * 64
CID = 'b' * 64
STATES = ('missing', 'null', 'empty', 'nonempty')
DEFAULTS = {
    'guacamole': (None, ['/opt/guacamole/bin/entrypoint.sh']),
    'frontend': (['/docker-entrypoint.sh'], ['nginx', '-g', 'daemon off;']),
}


def oracle(ep_state, cmd_state, image_ep, image_cmd, ep, cmd):
    # Independent accepted R1 table: empty CMD is merged only when EP is
    # missing/null/empty. Explicit nonempty EP suppresses image CMD.
    if ep_state in ('missing', 'null'):
        return image_ep, cmd if cmd_state == 'nonempty' else image_cmd
    if ep_state == 'empty':
        return [], cmd if cmd_state == 'nonempty' else image_cmd
    if cmd_state in ('missing', 'null'):
        return ep, None
    return ep, [] if cmd_state == 'empty' else cmd


def vector(role, ep_state, cmd_state):
    image_ep, image_cmd = DEFAULTS[role]
    ep = ['/bin/bash', '/run/remote-ops/guacamole-entrypoint.sh'] if role == 'guacamole' else ['/bin/true']
    cmd = ['/bin/true', '--synthetic']
    service = {'image': 'synthetic/' + role, 'environment': {}}
    for field, state, nonempty in [('entrypoint', ep_state, ep), ('command', cmd_state, cmd)]:
        if state != 'missing':
            service[field] = {'null': None, 'empty': [], 'nonempty': nonempty}[state]
    expected_ep, expected_cmd = oracle(ep_state, cmd_state, image_ep, image_cmd, ep, cmd)
    image = {'Id': IMAGE_ID, 'Config': {'Entrypoint': image_ep, 'Cmd': image_cmd, 'Env': [], 'User': ''}}
    row = {
        'Id': CID, 'Image': IMAGE_ID,
        'Config': {'Image': service['image'], 'Env': [], 'Cmd': expected_cmd,
                   'Entrypoint': expected_ep, 'User': '',
                   'Labels': {'com.docker.compose.project': 'synthetic', 'com.docker.compose.service': role}},
        'Mounts': [], 'HostConfig': {'PortBindings': {}}, 'NetworkSettings': {'Networks': {}},
    }
    return row, service, image


class JointCommandOracleTests(unittest.TestCase):
    def test_accepted_32_vectors_reach_real_object_validator(self):
        for role in DEFAULTS:
            for ep_state in STATES:
                for cmd_state in STATES:
                    with self.subTest(role=role, entrypoint=ep_state, command=cmd_state):
                        row, service, image = vector(role, ep_state, cmd_state)
                        validate_container(row, role=role, project='synthetic', service=service,
                                           rendered={'networks': {}, 'volumes': {}, 'secrets': {}},
                                           image=image, cid=CID)

    def test_extra_runtime_argument_and_wrong_image_rejected(self):
        row, service, image = vector('guacamole', 'nonempty', 'nonempty')
        for mutation in ('argument', 'image'):
            changed = copy.deepcopy(row)
            if mutation == 'argument':
                changed['Config']['Cmd'].append('--unapproved')
            else:
                changed['Image'] = 'sha256:' + 'c' * 64
            with self.subTest(mutation=mutation), self.assertRaises(ReleaseError):
                validate_container(changed, role='guacamole', project='synthetic', service=service,
                                   rendered={'networks': {}, 'volumes': {}, 'secrets': {}}, image=image, cid=CID)

    def test_unknown_types_and_empty_effective_vector_rejected(self):
        row, service, image = vector('frontend', 'missing', 'missing')
        cases = [(copy.deepcopy(service), copy.deepcopy(image)) for _ in range(4)]
        cases[0][0]['entrypoint'] = ''
        cases[1][0]['command'] = ['valid', 4]
        cases[2][1]['Config']['Cmd'] = 'not-a-normalized-array'
        cases[3][1]['Config'].update(Entrypoint=None, Cmd=[])
        for index, (bad_service, bad_image) in enumerate(cases):
            with self.subTest(index=index), self.assertRaises(ReleaseError):
                validate_container(row, role='frontend', project='synthetic', service=bad_service,
                                   rendered={'networks': {}, 'volumes': {}, 'secrets': {}}, image=bad_image, cid=CID)


class CommandArgumentCompatibilityTests(unittest.TestCase):
    """Direct C-C01 semantics; no Compose/daemon/SQL/platform execution."""

    def case(self, declared, image_ep=None, image_cmd=None):
        row, service, image = vector('frontend', 'missing', 'missing')
        service.update(copy.deepcopy(declared))
        image['Config'].update(Entrypoint=copy.deepcopy(image_ep), Cmd=copy.deepcopy(image_cmd))
        return row, service, image

    def check_object(self, row, service, image):
        validate_container(row, role='frontend', project='synthetic', service=service,
                           rendered={'networks':{}, 'volumes':{}, 'secrets':{}}, image=image, cid=CID)

    def test_empty_arguments_preserved_after_effective_program(self):
        cases = [
            ({'command':['/bin/true','']}, None, None, None, ['/bin/true','']),
            ({'entrypoint':['/bin/true','']}, None, ['/image-default'], ['/bin/true',''], None),
            ({'entrypoint':['/bin/true'], 'command':['','tail']}, None, None, ['/bin/true'], ['', 'tail']),
            ({'entrypoint':[], 'command':None}, ['/image',''], ['/bin/true','','tail'], [], ['/bin/true','','tail']),
            ({}, ['/bin/true',''], ['', 'tail'], ['/bin/true',''], ['', 'tail']),
            ({'entrypoint':['/bin/true','','tail'], 'command':[]}, None, ['/image-default'], ['/bin/true','','tail'], []),
        ]
        for declared, image_ep, image_cmd, expected_ep, expected_cmd in cases:
            with self.subTest(declared=declared, image_ep=image_ep):
                row, service, image = self.case(declared, image_ep, image_cmd)
                before = copy.deepcopy((service, image))
                self.assertEqual(effective_container_commands(service, image['Config']), (expected_ep, expected_cmd))
                row['Config'].update(Entrypoint=expected_ep, Cmd=expected_cmd)
                self.check_object(row, service, image)
                self.assertEqual((service, image), before)

    def test_missing_extra_or_reordered_empty_arguments_rejected(self):
        for field in ('command', 'entrypoint'):
            row, service, image = self.case({field:['/bin/true','','tail']})
            row['Config'].update(Entrypoint=service.get('entrypoint'), Cmd=service.get('command'))
            self.check_object(row, service, image)
            for changed in (['/bin/true','tail'], ['/bin/true','','','tail'], ['/bin/true','tail','']):
                actual = copy.deepcopy(row)
                actual['Config']['Cmd' if field == 'command' else 'Entrypoint'] = changed
                with self.subTest(field=field, actual=changed), self.assertRaisesRegex(ReleaseError, 'LEGACY_OBJECT_CONFIG_INVALID'):
                    self.check_object(actual, service, image)

    def test_effective_program_slot_must_be_usable(self):
        cases = [({}, None, None), ({'command':['']}, None, None),
                 ({'entrypoint':[], 'command':['','/bin/true']}, None, None),
                 ({'entrypoint':['','arg'], 'command':['/bin/true']}, None, None),
                 ({'command':['/bin/true']}, [''], None)]
        for declared, image_ep, image_cmd in cases:
            row, service, image = self.case(declared, image_ep, image_cmd)
            with self.subTest(declared=declared, image_ep=image_ep), self.assertRaisesRegex(ReleaseError, 'ROLE_COMMAND_EMPTY'):
                self.check_object(row, service, image)

    def modern(self, row, service, image):
        """Real modern consumer/helper; surrounding inherited gates supplied.

        Only fixed normalized facts/process replies are injected. No real
        material, Secret, H, Compose, Docker or business endpoint is accessed.
        """
        from types import SimpleNamespace
        from runtime_release.operations import SubprocessActionAdapter
        rendered = {'services':{role:copy.deepcopy(service) for role in RUNTIME_ROLE_NAMES},
                    'secrets':{}, 'volumes':{}, 'networks':{}}
        selected = {'role':'frontend'}
        def external(argv, **kwargs):
            if argv[1:3] == ['image', 'inspect']:
                value = image['Id'] if '--format' in argv else json.dumps([image])
            elif argv[1] == 'ps':
                selected['role'] = next(arg.split('=',2)[2] for arg in argv if arg.startswith('label=com.docker.compose.service='))
                value = CID
            elif argv[1] == 'inspect':
                value = json.dumps({'id':CID, 'image':row['Image'], 'state':'running', 'health':'none',
                    'project':'synthetic', 'service':selected['role']}) if '--format' in argv else json.dumps([row])
            else:
                role = kwargs['env']['FE012_21_HOST_ROLE']
                value = f'FE012_21_PREFLIGHT=PASS MODE=SERVICE SCOPE=HOST_SCHEMA ROLE={role}\n'
            return SimpleNamespace(returncode=0, stdout=value if kwargs.get('text') else value.encode(), stderr='')
        def read(path, **kwargs):
            return json.dumps([{'image':service['image'], 'image_id':IMAGE_ID}]).encode() if Path(path).name == 'MANIFEST.json' else b'fixture'
        adapter = SubprocessActionAdapter(root=Path.cwd(), project='synthetic', control_script=Path.cwd()/'synthetic-control')
        plan = SimpleNamespace(version_root=str(Path.cwd()), source_commit='a'*40, project='synthetic')
        with (patch('runtime_release.material.verify_release'),
              patch('runtime_release.config.parse_env', return_value={}),
              patch('runtime_release.config.SubprocessComposeRenderer.render_json', return_value=rendered),
              patch('runtime_release.operations.read_ordinary', side_effect=read),
              patch('runtime_release.operations.subprocess.run', side_effect=external)):
            return adapter.validate_deployment(plan, 'after')

    def test_modern_consumer_preserves_and_compares_empty_arguments(self):
        for field in ('command', 'entrypoint'):
            row, service, image = self.case({field:['/bin/true','','tail']})
            row['Config'].update(Entrypoint=service.get('entrypoint'), Cmd=service.get('command'))
            self.assertEqual(self.modern(row, service, image).status, 'PASS')
            for changed in (['/bin/true','tail'], ['/bin/true','','','tail'], ['/bin/true','tail','']):
                actual = copy.deepcopy(row)
                actual['Config']['Cmd' if field == 'command' else 'Entrypoint'] = changed
                with self.subTest(field=field, actual=changed):
                    self.assertEqual(self.modern(actual, service, image).code, 'DEPLOY_OBJECT_CONFIG_UNVERIFIED')
            bad_image = copy.deepcopy(image)
            bad_image['Id'] = 'sha256:'+'c'*64
            self.assertNotEqual(self.modern(row, service, bad_image).status, 'PASS')

    def test_modern_consumer_rejects_unusable_program_and_unknown_type(self):
        for declared in ({'command':['']}, {'entrypoint':['','arg'], 'command':['/bin/true']},
                         {'command':['/bin/true', 4]}):
            row, service, image = self.case(declared)
            row['Config'].update(Entrypoint=service.get('entrypoint'), Cmd=service.get('command'))
            with self.subTest(declared=declared):
                self.assertEqual(self.modern(row, service, image).code, 'DEPLOYMENT_VALIDATION_UNKNOWN')


class PreflightModeImportTests(unittest.TestCase):
    roles = ('api', 'gateway', 'gateway-worker', 'proxmox-refresh-worker', 'revoke-worker', 'sync-worker')

    def draft(self, role, value):
        from test_runtime_release_config import actual_values, role_snapshots, SOURCE
        snapshots = role_snapshots(actual=True)
        snapshots[role] = replace(snapshots[role], environment={**snapshots[role].environment,
                                                              'FE012_21_PREFLIGHT_MODE': value})
        return import_actual(actual_values(), environment='synthetic', source=SOURCE, role_values=snapshots)

    def test_six_service_modes_survive_real_import(self):
        for role in self.roles:
            with self.subTest(role=role):
                draft = self.draft(role, 'SERVICE')
                self.assertEqual(draft.role_values[role].environment['FE012_21_PREFLIGHT_MODE'], 'SERVICE')

    def test_wrong_role_or_mode_rejected(self):
        for role, value in [('frontend', 'SERVICE'), ('api', 'FORWARD_MIGRATION'), ('api', ''), ('api', 'service')]:
            with self.subTest(role=role, value=value), self.assertRaises(ReleaseError):
                self.draft(role, value)


class GeneratedComposeApprovalTests(unittest.TestCase):
    def setUp(self):
        from test_runtime_release_default_actual import ApprovalFixture
        from runtime_release.legacy import LEGACY_SOURCE
        self.fixture = f = ApprovalFixture()
        self.addCleanup(f.temp.cleanup)
        static = {'SOURCE-COMMIT.txt': (LEGACY_SOURCE + '\n').encode(),
                  'deploy/p2-003/scripts/proxmox-refresh-control.sh': b'#!/bin/bash\nexit 0\n',
                  'deploy/p2-003/scripts/proxmox-refresh-env.py': b'# synthetic metadata helper\n',
                  'deploy/p2-003/scripts/runtime-env.sh': b'#!/bin/bash\nexit 0\n',
                  'deploy/p2-003/scripts/fe012-21-contract-preflight.sh': b'#!/bin/bash\nexit 0\n'}
        static.update({f'fixture-static/{index:03}.txt': b'synthetic static\n' for index in range(97)})
        for relative, data in static.items():
            path = f.package / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            path.chmod(0o600)
        manifest = ''.join(hashlib.sha256(data).hexdigest() + '  ' + name + '\n'
                           for name, data in sorted(static.items())).encode()
        (f.package / 'MANIFEST-SHA256.txt').write_bytes(manifest)
        (f.package / 'MANIFEST-SHA256.txt').chmod(0o600)
        self.compose = f.runtime_root / 'docker-compose.yml'
        self.compose.write_bytes(b'services: {}\n')
        self.compose.chmod(0o600)
        f.payload['manifest_sha256'] = hashlib.sha256(manifest).hexdigest()
        original = f._approval
        def approval():
            document = original()
            document['generated_compose'] = {
                'contract': 'GOV-V2-04C-GENERATED-COMPOSE-v1',
                'operation_id': f.payload['operation_id'], 'environment': f.payload['environment'],
                'project': 'synthetic', 'source_commit': LEGACY_SOURCE,
                'version_root': str(f.package), 'manifest_sha256': f.payload['manifest_sha256'],
                'relative_path': 'deploy/p2-003/docker-compose.yml',
                'file': f._descriptor(self.compose, resolve_root=f.runtime_root, private=False),
            }
            return document
        f._approval = approval
        f._write_approval()

    def test_approved_102_static_and_independent_compose_closure(self):
        f = self.fixture
        actual = load_actual_binding(f.payload, f.layout, f.approval_root)
        self.assertIn('generated_compose', actual)
        layout, digest = verify_legacy_source(f.runtime_root, generated_compose=actual['generated_compose'])
        self.assertEqual(digest, f.payload['manifest_sha256'])
        self.assertEqual(layout.root, f.package)
        self.assertEqual(len((f.package/'MANIFEST-SHA256.txt').read_text().splitlines()), 102)
        self.assertNotIn('deploy/p2-003/docker-compose.yml', (f.package/'MANIFEST-SHA256.txt').read_text())

    def test_no_approval_and_other_missing_static_not_exempt(self):
        f = self.fixture
        with self.assertRaises(ReleaseError):
            verify_legacy_source(f.runtime_root)
        actual = load_actual_binding(f.payload, f.layout, f.approval_root)
        path = f.script_root / 'runtime-env.sh'
        path.write_bytes(b'changed static\n')
        with self.assertRaises(ReleaseError):
            verify_legacy_source(f.runtime_root, generated_compose=actual.get('generated_compose'))

    def test_generated_identity_or_bytes_drift_rejected(self):
        f = self.fixture
        actual = load_actual_binding(f.payload, f.layout, f.approval_root)
        self.compose.write_bytes(b'services: {changed: {}}\n')
        with self.assertRaises(ReleaseError):
            verify_legacy_source(f.runtime_root, generated_compose=actual.get('generated_compose'))

    def test_generated_approval_scope_must_match_request_and_static_source(self):
        f = self.fixture
        original = f._approval
        for field, wrong in [('operation_id','22222222-2222-2222-2222-222222222222'),
                             ('environment','unapproved'), ('project','other'),
                             ('source_commit','a'*40), ('version_root',str(f.package.parent)),
                             ('manifest_sha256','f'*64), ('relative_path','other.yml')]:
            def invalid(field=field, wrong=wrong):
                value = original()
                value['generated_compose'][field] = wrong
                return value
            f._approval = invalid
            f._write_approval()
            with self.subTest(field=field), self.assertRaises(ReleaseError):
                load_actual_binding(f.payload, f.layout, f.approval_root)


@unittest.skipUnless(os.name == 'posix' and os.environ.get('REMOTEOPS_TEST_ISOLATED') == 'GOV-V2-04C'
                     and os.environ.get('REMOTEOPS_TEST_COMPOSE')
                     and Path('/tool-input/legacy-static').is_dir(),
                     'full default compatibility chain requires authorized fixed-commit Linux inputs')
class FullDefaultCompatibilityLinuxTests(unittest.TestCase):
    def test_default_reader_register_acceptance_and_fresh_consumers(self):
        import test_runtime_release_default_actual as default_actual
        fixture = default_actual.FullDefaultReaderLinuxTests()
        fixture._run_full(compatibility_structure=True, continuation=self._fresh_consumers)

    @staticmethod
    def _fresh_cli(args):
        program = "import sys;sys.path.insert(0," + repr(str(Path(__file__).parents[1])) + ");from runtime_release.cli import main;raise SystemExit(main())"
        return subprocess.run([sys.executable, '-I', '-B', '-c', program, *args],
                              capture_output=True, text=True, timeout=120)

    def _fresh_consumers(self, facts):
        from runtime_release.application import RuntimeApplication
        from runtime_release.legacy import LegacyRegistration, accepted_generated_compose
        from runtime_release.core import read_private_json
        registry = facts['registry'] / 'synthetic'
        record = read_private_json(registry / 'legacy-acceptance.json')
        self.assertIsNotNone(accepted_generated_compose(registry, record))
        result = LegacyRegistration(facts['registry'], 'synthetic').resume(facts['payload']['operation_id'])
        self.assertEqual(result['status'], 'REGISTERED')
        app = RuntimeApplication(facts['registry'], 'synthetic')
        self.assertEqual(app.version_root, facts['runtime_root'])
        self.assertEqual(app.status()['status'], 'OK')
        fresh = self._fresh_cli(['--registry-root', str(facts['registry']),
                                 '--environment', 'synthetic', 'status'])
        self.assertEqual(fresh.returncode, 0, fresh.stdout + fresh.stderr)
        self.assertEqual(json.loads(fresh.stdout)['status'], 'OK')
        generated = facts['runtime_root'] / 'docker-compose.yml'
        original = generated.read_bytes()
        generated.write_bytes(original + b'\n# unapproved drift\n')
        with self.assertRaises(ReleaseError):
            RuntimeApplication(facts['registry'], 'synthetic')

    def test_partial_registration_pending_then_same_uuid_fresh_resume(self):
        import test_runtime_release_default_actual as default_actual
        from runtime_release import legacy
        from runtime_release.application import RuntimeApplication
        from runtime_release.cli import main
        from runtime_release.config import CurrentConfigStore
        def partial(args, out, err, facts):
            original_write = legacy.atomic_write
            def crash_after_acceptance(path, data, **kwargs):
                original_write(path, data, **kwargs)
                if Path(path).name == interruption_target:
                    raise OSError('synthetic process interruption')
            with patch.object(legacy, 'atomic_write', side_effect=crash_after_acceptance):
                self.assertEqual(main(args, stdout=out, stderr=err), 1)
            registry = facts['registry'] / 'synthetic'
            self.assertFalse(CurrentConfigStore(registry, environment='synthetic').pointer_path.exists())
            with self.assertRaisesRegex(ReleaseError, 'LEGACY_REGISTRATION_PENDING'):
                RuntimeApplication(facts['registry'], 'synthetic')
            with self.assertRaisesRegex(ReleaseError, 'LEGACY_REGISTRATION_PENDING'):
                RuntimeApplication(facts['registry'], 'synthetic',
                                   facts['runtime_root'].parent / 'formal-target')
            compose = facts['runtime_root'] / 'docker-compose.yml'
            raw, metadata = compose.read_bytes(), compose.stat()
            compose.write_bytes(raw + b'\n# unapproved partial drift\n')
            changed = self._fresh_cli(args)
            self.assertNotEqual(changed.returncode, 0)
            self.assertIn('LEGACY_GENERATED_COMPOSE_DRIFT', changed.stderr)
            compose.write_bytes(raw)
            os.utime(compose, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
            resumed = self._fresh_cli(args)
            self.assertEqual(resumed.returncode, 0, resumed.stdout + resumed.stderr)
            out.seek(0);out.truncate();out.write(resumed.stdout)
            err.seek(0);err.truncate();err.write(resumed.stderr)
            return resumed.returncode
        for interruption_target in ('active-deployment.json', 'legacy-acceptance.json'):
            with self.subTest(interruption_target=interruption_target):
                default_actual.FullDefaultReaderLinuxTests()._run_full(
                    compatibility_structure=True, registration_runner=partial,
                    continuation=self._fresh_consumers)

    def test_default_register_rejects_unapproved_sources_and_role_drift(self):
        import test_runtime_release_default_actual as default_actual
        for failure in ('missing', 'source_changed', 'stale', 'modewrong', 'source_swapped'):
            with self.subTest(failure=failure):
                default_actual.FullDefaultReaderLinuxTests()._run_full(
                    compatibility_structure=True, failure=failure)

    def test_registered_baseline_real_target_import_prepare_and_migration_admit(self):
        import test_runtime_release_default_actual as default_actual
        default_actual.FullDefaultReaderLinuxTests()._run_full(
            compatibility_structure=True, continuation=self._target_admit)

    def test_original_disable_and_same_uuid_unknown_stop_resume(self):
        import test_runtime_release_default_actual as default_actual
        import test_runtime_release_default_stop_chain as stop_chain
        continuation = stop_chain.DefaultStopChainLinuxTests()
        default_actual.FullDefaultReaderLinuxTests()._run_full(
            compatibility_structure=True,
            continuation=lambda facts: continuation._continue(facts, False))

    def _target_admit(self, facts):
        import uuid
        from types import SimpleNamespace
        import test_runtime_release_material as materials
        from runtime_release.application import RuntimeApplication
        from runtime_release.material import prepare_release
        from runtime_release.config import SubprocessComposeRenderer, validate_rendered_runtime_secrets
        from runtime_release.core import canonical_bytes, sha256
        from runtime_release.legacy import MigrationRuntime, LEGACY_SOURCE
        material = materials.MaterialTests()
        material.setUp(migration_heads=('20261003_0024', '0003_fe01221_event_contract'))
        self.addCleanup(material.doCleanups)
        protocol = json.loads(facts['protocol_path'].read_bytes())
        # Official shared tags represent the same immutable image in both
        # materials. A candidate cannot assign a second ID to that same tag.
        manifest_path = material.native / 'MANIFEST.json'
        manifest = json.loads(manifest_path.read_bytes())
        for item in manifest:
            item.update(build_mode='online' if item['image'].startswith('remote-ops/') else 'official',
                        repo_digest=item['image']+'@sha256:'+'3'*64,
                        baseline_image_id='', baseline_original_revision='', baseline_reference='')
            if item['image'] in protocol['images']:
                item['image_id'] = protocol['images'][item['image']]['Id']
        manifest_path.write_bytes((json.dumps(manifest, indent=2)+'\n').encode())
        (material.native/'MANIFEST.sha256').write_bytes(
            (sha256(manifest_path.read_bytes())+'  MANIFEST.json\n').encode())
        from runtime_release_native_fixture import install_native_receipts
        install_native_receipts(material)
        target = material.root / 'target'
        prepare_release(material.native, output_root=target, source_commit=materials.SOURCE,
                        version='v0.11.0-rc.3', source_root=material.source_root,
                        change_notes='Synthetic compatibility source gate.\n')
        registry = facts['registry'] / 'synthetic'
        record = json.loads((registry / 'legacy-acceptance.json').read_bytes())
        snapshot = facts['root'] / 'actual-snapshot.json'
        snapshot.write_bytes(canonical_bytes({'environment':'synthetic',
            'source':{'version_root':str(facts['package']), 'source_commit':LEGACY_SOURCE,
                      'material_digest':record['manifest_sha256']},
            'values':facts['sample']['values'], 'role_values':facts['sample']['role_values']}))
        snapshot.chmod(0o600)
        renderer = SubprocessComposeRenderer(os.environ['REMOTEOPS_TEST_COMPOSE'])
        app = RuntimeApplication(facts['registry'], 'synthetic', target, renderer=renderer)
        actual_entrypoint = Path(facts['sample']['values']['GUACAMOLE_ENTRYPOINT_HOST_PATH'])
        old_bytes = actual_entrypoint.read_bytes()
        actual_entrypoint.write_bytes(old_bytes + b'\n# wrong actual source\n')
        with self.assertRaisesRegex(ReleaseError, 'LEGACY_GUAC_ENTRYPOINT_DRIFT'):
            app.config_import(snapshot=snapshot, revision='rejected-entrypoint')
        actual_entrypoint.write_bytes(old_bytes)
        app.config_import(snapshot=snapshot, revision='compat-target')
        revision = app.store.read_revision('compat-target')
        for role in PreflightModeImportTests.roles:
            self.assertEqual(revision.role_values[role].environment['FE012_21_PREFLIGHT_MODE'], 'SERVICE')
        self.assertNotEqual(revision.values['GUACAMOLE_ENTRYPOINT_HOST_PATH'],
                            facts['sample']['values']['GUACAMOLE_ENTRYPOINT_HOST_PATH'])
        self.assertEqual(Path(facts['sample']['values']['GUACAMOLE_ENTRYPOINT_HOST_PATH']).read_bytes(),
                         Path(revision.values['GUACAMOLE_ENTRYPOINT_HOST_PATH']).read_bytes())
        app.config_prepare(target_revision='compat-target')
        adapter, project = app._build_adapter()
        operation = str(uuid.uuid4())
        plan = SimpleNamespace(operation_id=operation, environment='synthetic', project=project,
            source_commit=materials.SOURCE, version_root=str(target), metadata={
                'previous_version_root':str(facts['package']), 'previous_source_commit':LEGACY_SOURCE,
                'target_env_sha256':sha256((target/'.env').read_bytes()),
                'target_compose_sha256':sha256((target/'docker-compose.yml').read_bytes())})
        window = {**facts['payload']['window'], 'operation_id':operation,
                  'target_source_commit':plan.source_commit, 'target_version_root':plan.version_root}
        window_path = registry / 'legacy-maintenance-window.json'
        window_path.write_bytes(canonical_bytes(window));window_path.chmod(0o600)
        protocol = json.loads(facts['protocol_path'].read_bytes())
        for item in json.loads((target/'offline-images/MANIFEST.json').read_bytes()):
            if item['image'] in protocol['images']:
                self.assertEqual(protocol['images'][item['image']]['Id'], item['image_id'])
                continue
            protocol['images'][item['image']] = {'Id':item['image_id'], 'Config':{
                'Entrypoint':None, 'Cmd':['synthetic-target'], 'Env':[],
                'Labels':{'org.opencontainers.image.revision':plan.source_commit}}}
        facts['protocol_path'].write_bytes(canonical_bytes(protocol))
        runtime = MigrationRuntime(adapter, plan, registry)
        admitted = runtime.admit(plan)
        self.assertEqual(set(admitted['objects']), set(facts['sample']['objects']))
        self.assertEqual(set(admitted['databases']), {'app-mysql', 'gateway-db'})
        validate_rendered_runtime_secrets(runtime.rendered())
        from runtime_release.operations import SubprocessActionAdapter
        target_adapter = SubprocessActionAdapter(root=target, project=project,
            control_script=target/'scripts/proxmox-refresh-control.sh',
            host_path=(str(facts['host_bin']), '/usr/local/bin', '/usr/bin'))
        checked = target_adapter.validate_deployment(plan, 'before')
        self.assertEqual(checked.status, 'PASS', checked)
        import test_runtime_release_default_actual as default_actual
        from runtime_release.config import parse_env
        rows, images, networks, ids = default_actual.FullDefaultReaderLinuxTests._external_objects(
            runtime.rendered(), target, parse_env((target/'.env').read_text()), target,
            compatibility_structure=True)
        changed_rows = {}
        for row in rows.values():
            row['Id'] = '9' + row['Id'][1:]
            row['Config']['Labels']['org.opencontainers.image.revision'] = plan.source_commit
            changed_rows[row['Id']] = row
        for image in images.values():
            image['Config']['Labels']['org.opencontainers.image.revision'] = plan.source_commit
        protocol.update(rows=changed_rows, images={**protocol['images'], **images}, networks=networks)
        facts['protocol_path'].write_bytes(canonical_bytes(protocol))
        for role in facts['sample']['objects']:
            self.assertIn(runtime._service(role)['Id'], changed_rows)
        after = target_adapter.validate_deployment(plan, 'after')
        self.assertEqual(after.status, 'PASS', after)
        protocol = json.loads(facts['protocol_path'].read_bytes())
        frontend = next(row for row in protocol['rows'].values()
                        if row['Config']['Labels']['com.docker.compose.service'] == 'frontend')
        frontend['Config']['Cmd'].append('--unapproved')
        facts['protocol_path'].write_bytes(canonical_bytes(protocol))
        with self.assertRaisesRegex(ReleaseError, 'LEGACY_OBJECT_CONFIG_INVALID'):
            runtime._service('frontend')
        self.assertEqual(target_adapter.validate_deployment(plan, 'after').code,
                         'DEPLOY_OBJECT_CONFIG_UNVERIFIED')


if __name__ == '__main__':
    unittest.main()
