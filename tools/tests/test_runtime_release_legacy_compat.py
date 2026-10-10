"""GOV-V2-04C accepted structure/oracle; no daemon or business access."""

import copy
import hashlib
from dataclasses import replace
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).parents[1]))
from runtime_release.core import ReleaseError
from runtime_release.legacy import validate_container, verify_legacy_source, load_actual_binding
from runtime_release.config import import_actual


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


@unittest.skipUnless(os.name == 'posix' and os.environ.get('REMOTEOPS_TEST_ISOLATED') == 'GOV-V2-04C'
                     and os.environ.get('REMOTEOPS_TEST_COMPOSE')
                     and Path('/tool-input/legacy-static').is_dir(),
                     'full default compatibility chain requires authorized fixed-commit Linux inputs')
class FullDefaultCompatibilityLinuxTests(unittest.TestCase):
    def test_default_reader_register_acceptance_and_fresh_consumers(self):
        import test_runtime_release_default_actual as default_actual
        fixture = default_actual.FullDefaultReaderLinuxTests()
        fixture._run_full(compatibility_structure=True)


if __name__ == '__main__':
    unittest.main()
