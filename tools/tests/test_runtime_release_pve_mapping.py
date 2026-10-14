"""Private mapping producer/consumer tests; all identities are synthetic."""
import copy
import json
import os
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
from runtime_release import config
from runtime_release.core import ReleaseError, canonical_bytes, sha256
from runtime_release.legacy import validate_container
from test_runtime_release_config import SOURCE, values, role_snapshots

MAPPING = {'hostname': 'pve.example.invalid', 'address': '192.0.2.41'}


class PveMappingTests(unittest.TestCase):
    def revision(self, mapping=None):
        snapshot = config.ActualConfigSnapshot('synthetic', SOURCE, values(),
            role_values=role_snapshots(), pve_host_mapping=mapping)
        draft = config.import_actual(snapshot, environment='synthetic', source=SOURCE)
        return config.ConfigRevision.from_draft('r1', draft)

    def test_historical_serialization_and_fingerprint_are_identical(self):
        old = self.revision()
        self.assertNotIn('pve_host_mapping', old.to_mapping())
        body = {'schema_version': config.CONFIG_SCHEMA_VERSION,
            'environment': old.environment, 'source': old.source.to_mapping(),
            'values': dict(sorted(old.values.items())),
            'role_values': {k: v.to_mapping() for k, v in sorted(old.role_values.items())},
            'capability_rules': {k: v.to_mapping() for k, v in sorted(old.capability_rules.items())}}
        self.assertEqual(old.config_digest, sha256(canonical_bytes(body)))
        self.assertEqual(config.ConfigRevision.from_mapping(old.to_mapping()).fingerprint, old.fingerprint)
        mapped = self.revision(MAPPING)
        self.assertNotEqual(old.fingerprint, mapped.fingerprint)
        self.assertEqual(config.ConfigRevision.from_mapping(mapped.to_mapping()), mapped)
        tampered = mapped.to_mapping()
        tampered['pve_host_mapping']['address'] = '192.0.2.42'
        with self.assertRaises(ReleaseError):
            config.ConfigRevision.from_mapping(tampered)

    def test_draft_producer_plan_authorization_and_inheritance(self):
        snapshot = config.ActualConfigSnapshot('synthetic', SOURCE, values(),
            role_values=role_snapshots(), pve_host_mapping=MAPPING)
        draft = config.import_actual(snapshot, environment='synthetic', source=SOURCE)
        target = config.ConfigRevision.from_draft('r2', draft, parent_revision='r1')
        self.assertEqual(target.pve_host_mapping, MAPPING)
        self.assertEqual(draft.to_mapping()['pve_host_mapping'], MAPPING)
        base = self.revision()
        with self.assertRaises(ReleaseError):
            config.create_plan(base, target, allowed_fields=())
        plan = config.create_plan(base, target, allowed_fields=(config.PVE_HOST_MAPPING_FIELD,))
        config.validate_plan(plan, current_revision='r1', current_values=base.values,
            source=SOURCE, role_values=base.role_values, capability_rules=base.capability_rules)
        successor = config.ConfigRevision.from_values('r3', target.environment, target.source,
            target.values, parent_revision=target.revision, role_values=target.role_values,
            capability_rules=target.capability_rules, pve_host_mapping=target.pve_host_mapping)
        self.assertEqual(successor.pve_host_mapping, MAPPING)
        mapped_plan = config.create_plan(target, successor, allowed_fields=())
        with self.assertRaises(ReleaseError):
            config.validate_plan(mapped_plan, current_revision='r2', current_values=target.values,
                source=SOURCE, role_values=target.role_values, capability_rules=target.capability_rules)
        config.validate_plan(mapped_plan, current_revision='r2', current_values=target.values,
            source=SOURCE, role_values=target.role_values, capability_rules=target.capability_rules,
            pve_host_mapping=MAPPING)

    def test_malformed_or_unrelated_mapping_is_rejected(self):
        for mapping in ({}, {'hostname': 'other.invalid', 'address': '192.0.2.41'},
                {**MAPPING, 'address': 'bad'}, {**MAPPING, 'address': '127.0.0.1'},
                {**MAPPING, 'address': '0.0.0.0'}, {**MAPPING, 'extra': 'unsupported'}):
            with self.subTest(mapping=mapping), self.assertRaises(ReleaseError):
                self.revision(mapping)

    def test_public_projection_redacts_private_mapping(self):
        from runtime_release.application import _redact_projection
        self.assertEqual(_redact_projection({'target_pve_host_mapping': MAPPING}),
            {'target_pve_host_mapping': 'REDACTED'})
        self.assertNotIn(MAPPING['address'], repr(self.revision(MAPPING)))

    def test_generated_compose_and_projection_include_exact_three_roles(self):
        text = 'services:\n' + ''.join('  '+role+':\n    image: synthetic\n' for role in config.RUNTIME_ROLE_NAMES)
        generated = config._pve_mapping_compose(text, MAPPING)
        rendered = {'services': {role: {} for role in config.RUNTIME_ROLE_NAMES}}
        # Independent observation of the emitted YAML's exact host entries.
        for role, block in re.findall(r'^  ([\w-]+):\n(.*?)(?=^  [\w-]+:|\Z)', generated, re.M | re.S):
            hosts = re.findall(r'^      ("[^"\n]+"):\s*("[^"\n]+")$', block, re.M)
            if hosts:
                rendered['services'][role]['extra_hosts'] = {json.loads(k): json.loads(v) for k, v in hosts}
        config.validate_pve_host_projection(rendered, MAPPING)
        selected = {role for role, service in rendered['services'].items() if 'extra_hosts' in service}
        self.assertEqual(selected, set(config.PVE_HOST_MAPPING_ROLES))
        self.assertEqual(config._pve_mapping_compose(text, None), text)
        with self.assertRaises(ReleaseError):
            config._pve_mapping_compose(generated, MAPPING)
        for role in config.PVE_HOST_MAPPING_ROLES:
            lost = copy.deepcopy(rendered)
            del lost['services'][role]['extra_hosts']
            with self.assertRaises(ReleaseError):
                config.validate_pve_host_projection(lost, MAPPING)

    def test_native_container_readback_rejects_old_mapping_omission(self):
        service = {'image': 'synthetic', 'command': ['python'],
            'extra_hosts': {MAPPING['hostname']: MAPPING['address']}}
        row = {'Id': 'a'*64, 'Image': 'sha256:'+'b'*64,
            'Config': {'Image': 'synthetic', 'Env': [], 'Cmd': ['python'], 'Entrypoint': None,
                'Labels': {'com.docker.compose.project': 'synthetic', 'com.docker.compose.service': 'api'}},
            'NetworkSettings': {'Networks': {}}, 'Mounts': [],
            'HostConfig': {'ExtraHosts': [MAPPING['hostname']+':'+MAPPING['address']]}}
        image = {'Id': row['Image'], 'Config': {}}
        args = dict(role='api', project='synthetic', service=service,
            rendered={'networks': {}}, image=image, cid=row['Id'])
        validate_container(row, **args)
        for hosts in ([], [MAPPING['hostname']+':192.0.2.42'],
                [MAPPING['hostname']+':'+MAPPING['address']]*2):
            row['HostConfig']['ExtraHosts'] = hosts
            with self.assertRaisesRegex(ReleaseError, 'PVE_HOST_MAPPING_READBACK_INVALID'):
                validate_container(row, **args)


class PveConfigObserverTests(unittest.TestCase):
    def setUp(self):
        from runtime_release.application import RuntimeApplication
        from runtime_release.operations import OperationPlan, SubprocessActionAdapter, ActionOutcome
        self.root = Path('/synthetic/current')
        self.plan = OperationPlan('1'*8+'-1111-1111-1111-'+'1'*12, 'config', 'synthetic',
            'synthetic', 'r2', base_revision='r1', version_root=str(self.root), source_commit='a'*40)
        self.revision = SimpleNamespace(pve_host_mapping=MAPPING, source=SOURCE)
        self.app = RuntimeApplication.__new__(RuntimeApplication)
        self.app.environment = 'synthetic'
        self.app.registry_root = Path('/synthetic/registry')
        self.app.store = SimpleNamespace(current=lambda: SimpleNamespace(revision='r1'),
            read_revision=lambda name: self.revision)
        self.app._validate_target_layout = lambda *args: None
        self.adapter = SubprocessActionAdapter(root=self.root, project='synthetic',
            control_script=self.root/'scripts/control', scoped_on_observer=self.app._observe_rc5_on)
        self.adapter.root = self.root
        self.adapter.config_operation_plan = self.plan
        self.enabled = True
        self.db_enabled = True
        self.gate = False
        self.drain = None
        self.status_bad = False
        self.calls = []
        self.service = {'image': 'synthetic', 'command': ['python'],
            'environment': {config.CONTROLLED_CAPABILITY_KEY: 'true'},
            'extra_hosts': {MAPPING['hostname']: MAPPING['address']}}
        self.row = {'Id': 'a'*64, 'Image': 'sha256:'+'b'*64,
            'Config': {'Image': 'synthetic', 'Env': [config.CONTROLLED_CAPABILITY_KEY+'=true'],
                'Cmd': ['python'], 'Entrypoint': None, 'Labels': {
                    'com.docker.compose.project': 'synthetic', 'com.docker.compose.service': 'proxmox-refresh-worker',
                    'org.opencontainers.image.revision': 'a'*40,
                    'com.docker.compose.project.working_dir': str(self.root),
                    'com.docker.compose.project.config_files': str(self.root/'docker-compose.yml')}},
            'NetworkSettings': {'Networks': {}}, 'Mounts': [],
            'HostConfig': {'ExtraHosts': [MAPPING['hostname']+':'+MAPPING['address']]},
            'State': {'Status': 'running', 'Running': True, 'Pid': 20, 'OOMKilled': False}}
        def control(action, **kwargs):
            self.calls.append(action)
            self.assertEqual(action, 'status')
            return ActionOutcome('PASS', 'STATUS_OK', fields={'RESULT': 'PASS',
                'FENCE_STATE': 'wrong' if self.status_bad else 'CONFIRMED_TRUE' if self.db_enabled else 'CONFIRMED_FALSE'})
        self.adapter._control = control

    def observe(self):
        from runtime_release.legacy import MigrationRuntime
        test = self
        def init(external, *args):
            external.reader = SimpleNamespace(run=test.native_run)
        with patch('runtime_release.application._trusted_file', lambda path, **kw: path), \
                patch('runtime_release.application._trusted_directory', lambda path, **kw: path), \
                patch('runtime_release.application.os.path.lexists', lambda path: self.gate), \
                patch('runtime_release.application.read_ordinary', self.read), \
                patch.object(MigrationRuntime, '__init__', init), \
                patch.object(MigrationRuntime, '_service', lambda external, role: {'Id': 'c'*64}), \
                patch.object(MigrationRuntime, '_worker_ids', lambda external: [self.row['Id']]), \
                patch.object(MigrationRuntime, '_row', lambda external, cid: self.row), \
                patch.object(MigrationRuntime, 'rendered', lambda external: {'services': {'proxmox-refresh-worker':
                    {**self.service, 'environment': {config.CONTROLLED_CAPABILITY_KEY: str(self.enabled).lower()}}}, 'networks': {}}), \
                patch.object(MigrationRuntime, '_worker_receipt', lambda external, row, **kw: {}):
            return self.adapter.observe()

    def read(self, path, **kwargs):
        if path.name == 'MANIFEST.json':
            return canonical_bytes([{'image': 'synthetic', 'image_id': self.row['Image']}])
        return (config.CONTROLLED_CAPABILITY_KEY+'='+str(self.enabled).lower()+'\n').encode()

    def native_run(self, args, **kwargs):
        self.calls.append(args)
        if args[:3] == ['docker', 'image', 'inspect']:
            return canonical_bytes([{'Id': self.row['Image'], 'Config': {}}])
        self.assertEqual(args[:3], ['docker', 'exec', 'c'*64])
        self.assertIn('drain_snapshot', args[6])
        self.assertNotIn('attestation', args[6])
        self.assertNotIn('commit()', args[6])
        return self.drain or (b'CONFIRMED_TRUE\tBLOCKED' if self.db_enabled else b'CONFIRMED_FALSE\tCONFIRMED')

    def test_normal_on_and_off_use_read_only_backend_and_keep_stopped_env(self):
        self.assertTrue(self.observe().admission)
        self.db_enabled = False
        self.row['State'].update(Status='exited', Running=False, Pid=0)
        observed = self.observe()
        self.assertFalse(observed.admission)
        self.assertTrue(observed.env_enabled)
        self.assertEqual(observed.worker_state, 'STOPPED')
        self.assertEqual(self.row['Config']['Env'], [config.CONTROLLED_CAPABILITY_KEY+'=true'])

    def test_status_worker_mapping_gate_and_pending_drain_fail_closed(self):
        for change in (lambda: setattr(self, 'status_bad', True),
                lambda: setattr(self, 'gate', True),
                lambda: self.row['HostConfig'].update(ExtraHosts=[]),
                lambda: self.row['Config']['Labels'].update({'org.opencontainers.image.revision': 'b'*40}),
                lambda: setattr(self, 'drain', b'CONFIRMED_TRUE\tUNKNOWN')):
            self.setUp()
            change()
            observed = self.observe()
            self.assertIsNone(observed.admission)
            self.assertTrue(observed.inflight)
        self.setUp()
        self.enabled = False
        self.db_enabled = False
        self.row['State'].update(Status='exited', Running=False, Pid=0)
        self.drain = b'CONFIRMED_FALSE\tPENDING'
        self.assertIsNone(self.observe().admission)


@unittest.skipUnless(os.name == 'posix' and os.environ.get('REMOTEOPS_TEST_COMPOSE'),
    'requires isolated Linux and real Compose; daemon/DB replies remain synthetic')
class PveMappingPublicChainTests(unittest.TestCase):
    def test_real_producer_compose_plan_apply_and_next_import(self):
        from test_runtime_release_public_chain import PublicProductionChainTests
        fixture = PublicProductionChainTests('test_new_material_public_configuration_and_deployment_commit')
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        snapshot = json.loads(fixture.snapshot.read_bytes())
        snapshot['values']['APP_PROXMOX_API_BASE_URL'] = 'https://'+MAPPING['hostname']+':8006/api2/json'
        rendered = fixture.renderer.render_json((fixture.target/'templates/docker-compose.yml').read_text(),
            snapshot['values'], project_directory=str(fixture.target))
        snapshot['role_values'] = {name: role.to_mapping() for name, role in
            config.synthetic_role_snapshots_from_compose(rendered, snapshot['values']).items()}
        fixture.snapshot.write_bytes(canonical_bytes(snapshot))
        fixture.prepare()
        plan_path = fixture.root / 'initial-plan.json'
        fixture.command('deploy', 'plan', '--target-revision', 'r1', '--services', 'api', '--output', str(plan_path))
        fixture.command('deploy', 'apply', '--plan', str(plan_path))
        snapshot = json.loads(fixture.snapshot.read_bytes())
        hostname = __import__('urllib.parse', fromlist=['urlsplit']).urlsplit(snapshot['values']['APP_PROXMOX_API_BASE_URL']).hostname
        snapshot['pve_host_mapping'] = {'hostname': hostname, 'address': MAPPING['address']}
        fixture.snapshot.write_bytes(canonical_bytes(snapshot))
        fixture.command('config', 'import', '--snapshot', str(fixture.snapshot), '--revision', 'r2')
        mapping_plan = fixture.root / 'mapping-plan.json'
        fixture.command('config', 'plan', '--base-revision', 'r1', '--target-revision', 'r2',
            '--fields', config.PVE_HOST_MAPPING_FIELD, '--output', str(mapping_plan))
        operation = json.loads(mapping_plan.read_bytes())['operation_plan']
        self.assertEqual(set(operation['services']), set(config.PVE_HOST_MAPPING_ROLES))
        self.assertEqual(operation['need_drain'], ['pve'])
        from runtime_release.legacy import MigrationRuntime
        with patch.object(MigrationRuntime, '__init__', lambda *args: None), \
                patch.object(MigrationRuntime, '_service', return_value={}) as native_readback:
            result = fixture.command('config', 'apply', '--plan', str(mapping_plan))
        self.assertEqual({call.args[0] for call in native_readback.call_args_list}, set(config.PVE_HOST_MAPPING_ROLES))
        self.assertEqual(result['status'], 'COMMITTED')
        actual = fixture.renderer.render_json((fixture.target/'docker-compose.yml').read_text(),
            config.parse_env((fixture.target/'.env').read_text()), project_directory=str(fixture.target))
        config.validate_pve_host_projection(actual, snapshot['pve_host_mapping'])
        del snapshot['pve_host_mapping']
        fixture.snapshot.write_bytes(canonical_bytes(snapshot))
        fixture.command('config', 'import', '--snapshot', str(fixture.snapshot), '--revision', 'r3')
        self.assertEqual(fixture.app.store.read_revision('r3').pve_host_mapping,
            fixture.app.store.read_revision('r2').pve_host_mapping)


if __name__ == '__main__':
    unittest.main()
