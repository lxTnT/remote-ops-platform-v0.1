"""One-time legacy registration and finite first-migration protocol.

All targets are pinned before publication. External readers/actions are the
only injectable seams; registry files, locking and recovery are shared by CLI
and production consumers.
"""
from __future__ import annotations

import json
import re
import subprocess
import threading
from dataclasses import dataclass, replace
from urllib.parse import urlsplit, urlunsplit
import ipaddress
import os
import stat
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .core import ReleaseError, atomic_write, canonical_bytes, read_ordinary, read_private_json, sha256
from .config import (ActualConfigSnapshot, ConfigRevision, SourceIdentity, import_actual,
                     parse_env, CONTROLLED_CAPABILITY_KEY, CONFIG_SCHEMA_VERSION, RUNTIME_ROLE_NAMES)
from .layout import resolve_layout
from .locks import HighMutex, DEFAULT_HIGH_LOCK_PATH, DEFAULT_CONTROL_LOCK_PATH

LEGACY_SOURCE = '1ff539a5d7bf2404860ec3a9ddf094932f763e8a'
F2_SOURCE = '514d4e2834d66fc4c72b39226c1e37a15e550832'
F2_VERSION_ROOT = '/opt/remote-ops-platform/v0.11.0-rc.4'
D122_OPERATION_ID = '9f7d939c-91a6-4dcf-b0b3-1f032ca3ca4b'
D122_PLAN_SHA256 = '0ff8813229475ca884565f716e52db69c57c2bcaf8b10e820c2d9ccfeae77b77'
WRITERS = ('frontend', 'api', 'sync-worker', 'revoke-worker', 'gateway',
           'gateway-worker', 'guacamole')
DATA_ROLES = ('app-mysql', 'gateway-db', 'guac-db', 'guacd')
MIGRATION_ROLES = (*DATA_ROLES, *WRITERS, 'proxmox-refresh-worker')

# D-122 is a deliberately narrow continuation of one immutable partial
# operation.  It is not a second migration protocol and must never be used to
# turn an arbitrary pending journal into a new target.
SUPERSESSION_CONTRACT = 'GOV-V2-04K-SUPERSESSION-v1'
RC5_STOP_ADOPTION_INPUTS = {
    'call_sha256':'49ce59993dfab7b826f5b2da958766a69fab301b8ce5b74c73c814a62f5ef866',
    'controller_root':'/var/lib/remote-ops-gov-v2-04k-controllers/3a09fd50af54af1883f94de24131eca349a955f7/source',
    'closure_sha256':'2c41bf893b2fe17a3163a6bf173e6b9c4d3aba746e2f48d3ec83f8e0072d9b25',
}
SUPERSESSION_PHASES = (
    'PREPARED', 'TARGET_BOUND', 'WRITERS_STOPPED', 'WRITERS_REPLACED', 'WORKER_STAGED', 'SERVICES_SWITCHED',
    'TARGET_VERIFIED', 'ACTIVE_SELECTED', 'COMPLETE',
)
D122_STARTUP_FAILURE_ROLES = ('api', 'sync-worker', 'gateway')

# Frozen D-119 adoption authority. Normal future stops collect their own proof.
GUAC_ADOPTION_CASE = {
    'operation_id':'9f7d939c-91a6-4dcf-b0b3-1f032ca3ca4b',
    'plan_sha256':'0ff8813229475ca884565f716e52db69c57c2bcaf8b10e820c2d9ccfeae77b77',
    'target_source_commit':'514d4e2834d66fc4c72b39226c1e37a15e550832',
    'target_version_root':'/opt/remote-ops-platform/v0.11.0-rc.4',
    'raw_sha256':'0d8034143098bd600744cd8ca3c8ddd511a2d67362c3095d5df4dabb3c96173c',
    'bundle_sha256':'cc9abffd636157b93f7fb14a56941a7d02cd382cb86c680e26dff826fa9d3e20',
    'index_sha256':'4e38aeb16555e59a2a72cf4c87da83d37d5dd94ad81a21008ce1722d09324e9e',
}


def fail(code: str) -> None:
    raise ReleaseError(code)


def operation_uuid(value: str) -> str:
    try:
        if str(uuid.UUID(value)) != value:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        fail('OPERATION_ID_INVALID')
    return value


def registration_journals(root: Path):
    directory = root / 'journal'
    if directory.exists():
        from .application import _trusted_directory
        _trusted_directory(directory)
        for path in sorted(directory.glob('*.json')):
            value = read_private_json(path)
            if value.get('kind') == 'legacy-register':
                yield path, value


def assert_registration_ready(root: Path) -> None:
    for _, journal in registration_journals(root):
        if journal.get('status') != 'COMMITTED':
            fail('LEGACY_REGISTRATION_PENDING')


GENERATED_COMPOSE_RELATIVE = 'deploy/p2-003/docker-compose.yml'


@dataclass(frozen=True)
class GeneratedComposeBinding:
    """Produced only after private approval or committed journal validation."""
    record: Mapping[str, Any]

    def to_mapping(self):
        return dict(self.record)


def _verify_generated_compose(binding, layout, manifest_digest):
    from .application import _trusted_file
    if not isinstance(binding, GeneratedComposeBinding):
        fail('LEGACY_GENERATED_COMPOSE_APPROVAL_REQUIRED')
    value = binding.record
    if (value.get('contract') != 'GOV-V2-04C-GENERATED-COMPOSE-v1'
            or value.get('relative_path') != GENERATED_COMPOSE_RELATIVE
            or value.get('source_commit') != LEGACY_SOURCE
            or value.get('version_root') != str(layout.root)
            or value.get('manifest_sha256') != manifest_digest):
        fail('LEGACY_GENERATED_COMPOSE_BINDING_INVALID')
    descriptor = value.get('file')
    expected = layout.root / GENERATED_COMPOSE_RELATIVE
    if (not isinstance(descriptor, Mapping) or descriptor.get('path') != str(expected)
            or descriptor.get('resolve_root') != str(layout.runtime_root)):
        fail('LEGACY_GENERATED_COMPOSE_BINDING_INVALID')
    raw = read_ordinary(_trusted_file(expected))
    if sha256(raw) != descriptor.get('sha256') or file_identity(expected) != descriptor.get('identity'):
        fail('LEGACY_GENERATED_COMPOSE_DRIFT')
    project = parse_env(read_ordinary(layout.runtime_root / '.env', private=True).decode('utf-8'),
                        schema=None, allow_unknown=True).get('COMPOSE_PROJECT_NAME')
    if project != value.get('project'):
        fail('LEGACY_GENERATED_COMPOSE_BINDING_INVALID')


def verify_legacy_source(runtime: Path, *, generated_compose=None):
    from .application import _trusted_directory, _trusted_file
    layout = resolve_layout(runtime, allow_legacy=True, expected_source=LEGACY_SOURCE)
    _trusted_directory(layout.root)
    _trusted_directory(layout.runtime_root)
    raw = read_ordinary(_trusted_file(layout.root / 'MANIFEST-SHA256.txt'))
    declared = {}
    for line in raw.decode('ascii').splitlines():
        match = re.fullmatch(r'([0-9a-f]{64})  ([^/].*)', line)
        if match is None or match[2] in declared:
            fail('LEGACY_MANIFEST_INVALID')
        relative = match[2]
        path = Path(relative)
        if (path.is_absolute() or '\\' in relative or path.as_posix() != relative
                or any(part in {'', '.', '..'} for part in path.parts)):
            fail('LEGACY_MANIFEST_PATH_INVALID')
        declared[relative] = match[1]
    required = {'SOURCE-COMMIT.txt', 'deploy/p2-003/docker-compose.yml',
                'deploy/p2-003/scripts/proxmox-refresh-control.sh',
                'deploy/p2-003/scripts/proxmox-refresh-env.py',
                'deploy/p2-003/scripts/runtime-env.sh'}
    missing = required - declared.keys()
    if missing == {GENERATED_COMPOSE_RELATIVE}:
        _verify_generated_compose(generated_compose, layout, sha256(raw))
    elif missing:
        fail('LEGACY_MANIFEST_INVALID')
    for relative, digest in declared.items():
        if sha256(read_ordinary(_trusted_file(layout.root / relative))) != digest:
            fail('LEGACY_MANIFEST_HASH_MISMATCH')
    return layout, sha256(raw)


def accepted_generated_compose(registry, record):
    """An unpublished acceptance record never grants a generated-file exception."""
    value = record.get('generated_compose')
    if value is None:
        return None
    assert_registration_ready(registry)
    operation = operation_uuid(record.get('operation_id'))
    journal = read_private_json(registry / 'journal' / (operation + '.json'))
    if (journal.get('kind') != 'legacy-register' or journal.get('status') != 'COMMITTED'
            or journal.get('operation_id') != operation
            or journal.get('targets', {}).get('legacy-acceptance.json') != record):
        fail('LEGACY_SOURCE_UNACCEPTED')
    return GeneratedComposeBinding(value)


def validate_window(value: Mapping[str, Any], *, environment: str, operation_id: str,
                    project: str, root: str) -> None:
    try:
        opens = datetime.fromisoformat(value['opens_at'].replace('Z', '+00:00'))
        expires = datetime.fromisoformat(value['expires_at'].replace('Z', '+00:00'))
        valid = (value['status'] == 'APPROVED' and value['contract'] == 'GOV04'
                 and value['exclusive'] is True and value['environment'] == environment
                 and value['operation_id'] == operation_id and value['project'] == project
                 and value['source_commit'] == LEGACY_SOURCE and value['version_root'] == root
                 and opens.tzinfo is not None and expires.tzinfo is not None
                 and opens <= datetime.now(timezone.utc) < expires)
    except (KeyError, AttributeError, TypeError, ValueError):
        valid = False
    if not valid:
        fail('LEGACY_WINDOW_INVALID')


def observation_value(observed) -> dict[str, Any]:
    value = dict(observed) if isinstance(observed, Mapping) else dict(observed.__dict__)
    if (type(value.get('env_enabled')) is not bool or type(value.get('db_enabled')) is not bool
            or value.get('admission') is not value['db_enabled'] or value.get('inflight') is not False
            or value.get('protection', False) is not False
            or (value['db_enabled'] and (value['env_enabled'] is not True
                or value.get('worker_state') not in {'RUNNING', 'ENABLED'}))
            or (not value['db_enabled'] and value.get('worker_state') not in {'STOPPED', 'NONE'})):
        fail('LEGACY_CONTROL_UNVERIFIED')
    return {key: value[key] for key in ('env_enabled', 'db_enabled', 'admission', 'inflight', 'worker_state')}


def registration_sample_projection(sample):
    """Compare current facts while retaining raw health history in the journal."""
    projected = dict(sample)
    if 'runtime_observations' not in sample:
        return projected  # Older injected collectors retain their strict comparison.
    observations = sample['runtime_observations']
    if not isinstance(observations, Mapping):
        fail('LEGACY_REGISTRATION_EXTERNAL_DRIFT')
    if set(observations) != set(RUNTIME_ROLE_NAMES):
        worker = sample.get('objects', {})
        worker = worker.get('proxmox-refresh-worker') if isinstance(worker, Mapping) else None
        control = sample.get('observation')
        if (set(observations) != set(RUNTIME_ROLE_NAMES) - {'proxmox-refresh-worker'}
                or not isinstance(worker, Mapping) or worker.get('absent') is not True
                or 'id' not in worker or worker['id'] is not None
                or not isinstance(control, Mapping) or control.get('worker_state') != 'NONE'
                or control.get('db_enabled') is not False or control.get('admission') is not False):
            fail('LEGACY_REGISTRATION_EXTERNAL_DRIFT')
    projected['runtime_observations'] = {}
    for role, observation in observations.items():
        if (not isinstance(observation, Mapping)
                or not isinstance(observation.get('state'), Mapping)
                or not isinstance(observation.get('networks'), Mapping)):
            fail('LEGACY_REGISTRATION_EXTERNAL_DRIFT')
        state = dict(observation['state'])
        if 'Health' in state:
            health = state['Health']
            if (not isinstance(health, Mapping) or not isinstance(health.get('Status'), str)
                    or type(health.get('FailingStreak')) is not int or health['FailingStreak'] < 0):
                fail('LEGACY_REGISTRATION_EXTERNAL_DRIFT')
            state['Health'] = {key: value for key, value in health.items() if key != 'Log'}
        projected['runtime_observations'][role] = {**observation, 'state': state}
    return projected


class LegacyRegistration:
    def __init__(self, registry_root: Path, environment: str, *, collector=None,
                 high_lock_path=DEFAULT_HIGH_LOCK_PATH, control_lock_path=DEFAULT_CONTROL_LOCK_PATH):
        from .application import _trusted_directory
        base = _trusted_directory(Path(registry_root))
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,62}', environment):
            fail('ENVIRONMENT_INVALID')
        self.root = base / environment
        self.environment = environment
        self.collector = collector
        self.high_lock_path = high_lock_path
        self.control_lock_path = control_lock_path
        if self.root.exists():
            _trusted_directory(self.root)
            if os.name == 'posix' and stat.S_IMODE(self.root.lstat().st_mode) != 0o700:
                fail('REGISTRY_ENVIRONMENT_INVALID')

    def register(self, input_path: Path, operation_id: str):
        operation_uuid(operation_id)
        from .application import _trusted_file, _trusted_directory
        input_raw = read_ordinary(_trusted_file(input_path), private=True)
        payload = json.loads(input_raw)
        with HighMutex(self.high_lock_path) as high:
            high.assert_valid()
            self.root.mkdir(mode=0o700, exist_ok=True)
            _trusted_directory(self.root)
            path = self.root / 'journal' / (operation_id + '.json')
            if path.exists():
                journal = read_private_json(path)
                if journal.get('kind') != 'legacy-register' or journal.get('input_sha256') != sha256(input_raw):
                    fail('LEGACY_REGISTRATION_CONFLICT')
                return self._resume(journal, high)
            self._assert_empty()
            journal = self._targets(payload, input_raw, input_path, operation_id, high)
            high.assert_valid()
            path.parent.mkdir(mode=0o700, exist_ok=True)
            atomic_write(path, canonical_bytes(journal), replace=False)
            return self._resume(journal, high)

    def resume(self, operation_id: str):
        operation_uuid(operation_id)
        with HighMutex(self.high_lock_path) as high:
            high.assert_valid()
            journal = read_private_json(self.root / 'journal' / (operation_id + '.json'))
            if journal.get('kind') != 'legacy-register' or journal.get('operation_id') != operation_id:
                fail('LEGACY_REGISTRATION_CONFLICT')
            return self._resume(journal, high)

    def _assert_empty(self):
        for _, value in registration_journals(self.root):
            fail('LEGACY_REGISTRATION_CONFLICT' if value.get('status') == 'COMMITTED' else 'OPERATION_PENDING')
        permitted = {'host-runtime.json', 'journal'}
        if any(path.name not in permitted for path in self.root.iterdir()):
            fail('LEGACY_REGISTRY_NOT_EMPTY')
        directory = self.root / 'journal'
        if directory.exists() and any(directory.iterdir()):
            fail('OPERATION_PENDING')

    def _sample(self, payload, layout, high):
        collector = self.collector
        if collector is None:
            collector = LegacyRuntimeReader(payload, layout,
                approval_root=self.root.parent/'actual-approvals'/self.environment)
        if getattr(collector, 'child_acquires_control_lock', False):
            high.assert_valid()
            sample = collector.sample(payload, layout)
        else:
            with high.control(self.control_lock_path):
                high.assert_valid()
                sample = collector.sample(payload, layout)
        sample = dict(sample)
        sample['observation'] = observation_value(sample['observation'])
        if (set(sample['role_values']) != set(RUNTIME_ROLE_NAMES)
                or not re.fullmatch(r'[0-9a-f]{64}', sample.get('guac_schema_sha256', ''))):
            fail('LEGACY_SNAPSHOT_UNVERIFIED')
        validate_secret_file_bindings(sample.get('secret_file_bindings'))
        return sample

    def _targets(self, payload, input_raw, input_path, operation_id, high):
        if (payload.get('operation_id') != operation_id or payload.get('environment') != self.environment
                or payload.get('source_commit') != LEGACY_SOURCE or payload.get('task') != 'GOV-V2-04A'):
            fail('LEGACY_INPUT_IDENTITY_INVALID')
        root = Path(payload['version_root'])
        runtime = root / 'deploy/p2-003' if root.name != 'p2-003' else root
        preliminary = resolve_layout(runtime, allow_legacy=True, expected_source=LEGACY_SOURCE)
        actual = (load_actual_binding(payload, preliminary, self.root.parent/'actual-approvals'/self.environment)
                  if self.collector is None or GENERATED_COMPOSE_RELATIVE not in
                  read_ordinary(preliminary.root/'MANIFEST-SHA256.txt').decode('ascii') else None)
        generated = actual.get('generated_compose') if actual else None
        layout, digest = verify_legacy_source(runtime, generated_compose=generated)
        if payload.get('manifest_sha256') != digest:
            fail('LEGACY_MANIFEST_HASH_MISMATCH')
        env_raw = read_ordinary(layout.runtime_root / '.env', private=True)
        values = parse_env(env_raw.decode('utf-8'))
        project = values['COMPOSE_PROJECT_NAME']
        validate_window(payload['window'], environment=self.environment, operation_id=operation_id,
                        project=project, root=str(layout.root))
        sample = self._sample(payload, layout, high)
        if (sample['observation']['env_enabled'] is not (values[CONTROLLED_CAPABILITY_KEY] == 'true')
                or sample['values'].get(CONTROLLED_CAPABILITY_KEY)!=values[CONTROLLED_CAPABILITY_KEY]
                or sample['values'].get('COMPOSE_PROJECT_NAME')!=project
                or sample.get('control_env_sha256',sha256(env_raw))!=sha256(env_raw)):
            fail('LEGACY_SNAPSHOT_UNVERIFIED')
        source = SourceIdentity(str(layout.root), LEGACY_SOURCE, digest)
        revision = ConfigRevision.from_draft('legacy-' + operation_id,
            import_actual(ActualConfigSnapshot(self.environment, source, sample['values'],
                          sample['role_values']), environment=self.environment, source=source))
        owned = {'key': CONTROLLED_CAPABILITY_KEY, 'value': values[CONTROLLED_CAPABILITY_KEY] == 'true',
                 'raw_hex': env_raw.hex(), 'raw_sha256': sha256(env_raw),
                 'version_root': str(layout.root), 'source_commit': LEGACY_SOURCE,
                 'config_revision': revision.revision, 'trusted': True, 'completed': True,
                 'producer': 'initial_import', 'accepted': True, 'owner_uid': 0, 'operation_id': operation_id}
        targets = {
            'config/revisions/' + revision.revision + '.json': revision.to_mapping(),
            'legacy-acceptance.json': {'status': 'ACCEPTED', 'source_commit': LEGACY_SOURCE,
                'version_root': str(layout.root), 'manifest_sha256': digest, 'operation_id': operation_id,
                'guac_schema_sha256': sample['guac_schema_sha256'], 'sample': sample,
                **({'generated_compose': generated.to_mapping()} if generated else {})},
            'owner/owned-' + operation_id + '.json': owned, 'owner/current.json': owned,
            'active-deployment.json': {'environment_ref': self.environment, 'project': project,
                'version_root': str(layout.root), 'source_commit': LEGACY_SOURCE,
                'config_revision_at_selection': revision.revision, 'operation_id': operation_id},
            'config/current.json': {'schema_version': CONFIG_SCHEMA_VERSION, 'environment': self.environment,
                                    'revision': revision.revision, 'config_digest': revision.config_digest}}
        if 'host_runtime' in payload:
            from .application import _trusted_file, _trusted_directory
            descriptor = payload['host_runtime']
            _trusted_file(Path(descriptor['python']))
            if not isinstance(descriptor.get('path'), list) or not descriptor['path']:
                fail('HOST_RUNTIME_DESCRIPTOR_INVALID')
            for directory in descriptor['path']:
                _trusted_directory(Path(directory))
            targets['host-runtime.json'] = descriptor
        # Actual store paths are part of the existing contract.
        from .config import CurrentConfigStore
        store = CurrentConfigStore(self.root, environment=self.environment)
        targets[str(store.pointer_path.relative_to(self.root))] = targets.pop('config/current.json')
        targets[str(store.active_selection_path.relative_to(self.root))] = targets.pop('active-deployment.json')
        revision_target = targets.pop('config/revisions/' + revision.revision + '.json')
        targets[str((store.revisions / (revision.revision + '.json')).relative_to(self.root))] = revision_target
        return {'kind': 'legacy-register', 'operation_id': operation_id, 'environment': self.environment,
                'project': project, 'status': 'REGISTERING', 'phase': 'REGISTERING',
                'input_path': str(input_path), 'input_sha256': sha256(input_raw), 'input_identity': file_identity(input_path),
                'version_root': str(layout.root), 'manifest_sha256': digest,
                'env_sha256': sha256(env_raw), 'env_identity': file_identity(layout.runtime_root / '.env'),
                'sample': sample, 'targets': targets, 'pointer_target': str(store.pointer_path.relative_to(self.root)),
                **({'generated_compose': generated.to_mapping()} if generated else {})}

    def _resume(self, journal, high):
        from .application import _trusted_directory
        if journal.get('environment') != self.environment:
            fail('LEGACY_REGISTRATION_CONFLICT')
        path = Path(journal['input_path'])
        raw = read_ordinary(path, private=True)
        if sha256(raw) != journal['input_sha256'] or file_identity(path) != journal['input_identity']:
            fail('LEGACY_REGISTRATION_INPUT_DRIFT')
        payload = json.loads(raw)
        preliminary = resolve_layout(Path(journal['version_root']) / 'deploy/p2-003', allow_legacy=True,
                                     expected_source=LEGACY_SOURCE)
        actual = (load_actual_binding(payload, preliminary, self.root.parent/'actual-approvals'/self.environment)
                  if journal.get('generated_compose') else None)
        generated = actual.get('generated_compose') if actual else None
        if (generated.to_mapping() if generated else None) != journal.get('generated_compose'):
            fail('LEGACY_GENERATED_COMPOSE_DRIFT')
        layout, digest = verify_legacy_source(preliminary.runtime_root, generated_compose=generated)
        validate_window(payload['window'], environment=self.environment, operation_id=journal['operation_id'],
                        project=journal['project'], root=journal['version_root'])
        env = layout.runtime_root / '.env'
        accepted_bindings=validate_secret_file_bindings(journal.get('sample',{}).get('secret_file_bindings'))
        fresh_sample=self._sample(payload,layout,high)
        if (fresh_sample['secret_file_bindings']!=accepted_bindings
                or digest != journal['manifest_sha256'] or sha256(read_ordinary(env, private=True)) != journal['env_sha256']
                or file_identity(env) != journal['env_identity']
                or registration_sample_projection(fresh_sample) != registration_sample_projection(journal['sample'])):
            fail('LEGACY_REGISTRATION_EXTERNAL_DRIFT')
        pointer = journal['pointer_target']
        targets = journal['targets']
        for relative in (*sorted(key for key in targets if key != pointer), pointer):
            high.assert_valid()
            destination = self.root / relative
            if not destination.is_relative_to(self.root) or '..' in destination.parts:
                fail('LEGACY_REGISTRATION_TARGET_INVALID')
            data = canonical_bytes(targets[relative])
            destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            _trusted_directory(destination.parent)
            if destination.exists():
                if read_ordinary(destination, private=True) != data:
                    fail('LEGACY_REGISTRATION_EXTERNAL_DRIFT')
                recorded = journal.get('published_identities', {}).get(relative)
                if recorded is not None and file_identity(destination) != recorded:
                    fail('LEGACY_REGISTRATION_EXTERNAL_DRIFT')
            elif journal['status'] == 'COMMITTED':
                fail('LEGACY_REGISTRATION_EXTERNAL_DRIFT')
            else:
                atomic_write(destination, data, replace=False)
            if journal['status'] != 'COMMITTED':
                journal.setdefault('published_identities', {})[relative] = file_identity(destination)
                high.assert_valid()
                atomic_write(self.root / 'journal' / (journal['operation_id'] + '.json'), canonical_bytes(journal))
        if journal['status'] == 'COMMITTED':
            return {'status': 'REGISTERED', 'phase': 'REGISTERED', 'operation_id': journal['operation_id']}
        journal['status'] = 'COMMITTED'
        journal['phase'] = 'REGISTERED'
        high.assert_valid()
        atomic_write(self.root / 'journal' / (journal['operation_id'] + '.json'), canonical_bytes(journal))
        return {'status': 'REGISTERED', 'phase': 'REGISTERED', 'operation_id': journal['operation_id']}


def file_identity(path: Path) -> dict[str, int]:
    info = path.lstat()
    return {key: getattr(info, 'st_' + key) for key in ('dev', 'ino', 'nlink', 'size', 'mtime_ns', 'uid', 'gid', 'mode')}

def validate_secret_file_bindings(value):
    """Require a typed stable private receipt; fresh sample proves its full set."""
    from .core import validate_file_identity
    from .config import SECRET_BINDINGS
    definitions={binding.compose_name:binding for binding in SECRET_BINDINGS}
    if (not isinstance(value,Mapping) or set(value)!={'version','roles','bindings'}
            or type(value['version']) is not int or value['version']!=1
            or not isinstance(value['roles'],Mapping) or set(value['roles'])!=set(RUNTIME_ROLE_NAMES)
            or any(not isinstance(source,str) or not source for source in value['roles'].values())
            or not isinstance(value['bindings'],list) or not value['bindings']):
        fail('LEGACY_SECRET_BINDINGS_INVALID')
    seen=set()
    fields={'source','role','logical','source_key','target','approved_path','source_path','relation','approved_identity','source_identity'}
    for row in value['bindings']:
        if not isinstance(row,Mapping) or set(row)!=fields:fail('LEGACY_SECRET_BINDINGS_INVALID')
        if any(not isinstance(row[field],str) or not row[field] for field in fields-{'approved_identity','source_identity'}):
            fail('LEGACY_SECRET_BINDINGS_INVALID')
        role=row['role'];logical=row['logical'];binding=definitions.get(logical)
        if (binding is None or role not in value['roles'] or role not in binding.allowed_roles
                or row['source']!=value['roles'][role] or row['source_key']!=binding.source_key
                or row['target']!=(binding.target or '/run/secrets/'+logical)
                or row['relation'] not in {'SAME_FILE','TRUSTED_COPY_EQUAL'}):
            fail('LEGACY_SECRET_BINDINGS_INVALID')
        key=(role,row['target'])
        if key in seen:fail('LEGACY_SECRET_BINDINGS_INVALID')
        seen.add(key)
        for field in ('approved_path','source_path'):
            if not isinstance(row[field],str) or not Path(row[field]).is_absolute():fail('LEGACY_SECRET_BINDINGS_INVALID')
        for field in ('approved_identity','source_identity'):validate_file_identity(row[field])
        if row['relation']=='SAME_FILE' and row['approved_identity']!=row['source_identity']:fail('LEGACY_SECRET_BINDINGS_INVALID')
    return value

def read_secret_file_bindings(actual,renders):
    """Read selected approved uses while retaining original lexical mounts.

    The caller supplies load_actual_binding's verified approval context.
    Aliases are metadata only. Independent copies must both be trusted and
    each content FD is bound before reading; no content or digest is retained.
    """
    from .application import _trusted_file
    from .core import file_identity as fd_identity
    from .config import SECRET_BINDINGS,_iter_secret_specs,read_runtime_secret
    definitions={binding.compose_name:binding for binding in SECRET_BINDINGS}
    roles=actual['roles'];sources=actual['sources'];rows=[]
    if (not isinstance(roles,Mapping) or not isinstance(sources,Mapping)
            or set(roles)!=set(RUNTIME_ROLE_NAMES) or set(renders)!=set(sources)
            or any(not isinstance(item,Mapping) or not isinstance(item.get('source'),str) for item in roles.values())
            or {item['source'] for item in roles.values()}!=set(sources)):
        fail('LEGACY_SECRET_BINDINGS_INVALID')
    def metadata(path,logical,role,target):
        _trusted_file(path,code='RUNTIME_SECRET_FILE_INVALID');info=path.lstat()
        if logical=='proxmox_ca_bundle.crt':
            if role not in {'api','proxmox-refresh-worker','revoke-worker'} or target!='/run/secrets/proxmox_ca_bundle.crt':fail('RUNTIME_CA_CONTEXT_INVALID')
            if info.st_mode&(0o022|0o111) or not info.st_mode&0o400:fail('RUNTIME_CA_PERMISSIONS_INVALID')
        elif os.name=='posix' and stat.S_IMODE(info.st_mode)!=0o600:fail('UNSAFE_PRIVATE_MODE')
        return fd_identity(info)
    for role in sorted(roles):
        source_name=roles[role]['source']
        if source_name not in renders:fail('LEGACY_SECRET_BINDINGS_INVALID')
        render=renders[source_name];service=render.get('services',{}).get(role)
        if not isinstance(service,Mapping):fail('LEGACY_SECRET_BINDINGS_INVALID')
        seen_names=set();seen_targets=set()
        specs=service.get('secrets',[])
        if not isinstance(specs,list) or any(not isinstance(item,str) and (
                not isinstance(item,Mapping) or not isinstance(item.get('source'),str)
                or ('target' in item and not isinstance(item['target'],str))) for item in specs):
            fail('LEGACY_SECRET_USE_INVALID')
        for logical,target in _iter_secret_specs(specs):
            binding=definitions.get(logical)
            if binding is None or role not in binding.allowed_roles:fail('LEGACY_SECRET_USE_INVALID')
            target=target or logical
            if not target.startswith('/'):target='/run/secrets/'+target
            if target!=(binding.target or '/run/secrets/'+logical) or logical in seen_names or target in seen_targets:fail('LEGACY_SECRET_USE_INVALID')
            seen_names.add(logical);seen_targets.add(target)
            definition=render.get('secrets',{}).get(logical)
            value=actual['values'].get(binding.source_key)
            if (not isinstance(definition,Mapping) or not isinstance(definition.get('file'),str)
                    or not isinstance(value,str) or not value):fail('LEGACY_SECRET_BINDINGS_INVALID')
            approved=Path(value);old=Path(definition['file'])
            if not approved.is_absolute() or not old.is_absolute():fail('LEGACY_SECRET_BINDINGS_INVALID')
            approved_identity=metadata(approved,logical,role,target)
            try:canonical=old.resolve(strict=True);old_identity=fd_identity(old.stat())
            except (OSError,RuntimeError):fail('LEGACY_SECRET_SOURCE_INVALID')
            same=canonical==approved.resolve(strict=True) and old_identity==approved_identity
            if same:
                relation='SAME_FILE'
                read_runtime_secret(approved,logical_name=logical,role=role,target=target,expected_identity=approved_identity)
                if old.resolve(strict=True)!=canonical or fd_identity(old.stat())!=old_identity or fd_identity(approved.lstat())!=approved_identity:fail('LEGACY_SECRET_SOURCE_DRIFT')
            else:
                relation='TRUSTED_COPY_EQUAL'
                source_identity=metadata(old,logical,role,target)
                first=read_runtime_secret(approved,logical_name=logical,role=role,target=target,expected_identity=approved_identity)
                second=read_runtime_secret(old,logical_name=logical,role=role,target=target,expected_identity=source_identity)
                equal=first==second;del first,second
                if not equal:fail('LEGACY_SECRET_COPY_DIFFERS')
                if fd_identity(approved.lstat())!=approved_identity or fd_identity(old.lstat())!=source_identity:fail('LEGACY_SECRET_SOURCE_DRIFT')
                old_identity=source_identity
            rows.append({'source':source_name,'role':role,'logical':logical,'source_key':binding.source_key,'target':target,'approved_path':value,'source_path':definition['file'],'relation':relation,'approved_identity':approved_identity,'source_identity':old_identity})
    return validate_secret_file_bindings({'version':1,'roles':{role:roles[role]['source'] for role in sorted(roles)},'bindings':rows})


@dataclass(frozen=True)
class _CommittedRegistrationApproval:
    """Migration-only source proof; revalidated, never an expiry bypass flag."""
    registry: Path
    plan: Any

    def validate(self, payload, layout, approval_root):
        from .application import _trusted_directory, _trusted_file
        try:
            root=_trusted_directory(self.registry)
            if (self.plan.kind != 'deploy' or self.plan.metadata.get('profile') != 'legacy-migrate'
                    or root.name != self.plan.environment
                    or Path(approval_root) != root.parent/'actual-approvals'/self.plan.environment):
                fail('LEGACY_COMMITTED_REGISTRATION_INVALID')
            assert_registration_ready(root)
            window_path=_trusted_file(root/'legacy-maintenance-window.json')
            window=read_private_json(window_path)
            validate_window(window,environment=self.plan.environment,operation_id=self.plan.operation_id,
                project=self.plan.project,root=self.plan.metadata['previous_version_root'])
            if (window.get('target_source_commit') != self.plan.source_commit
                    or window.get('target_version_root') != self.plan.version_root
                    or self.plan.metadata.get('previous_source_commit') != LEGACY_SOURCE):
                fail('LEGACY_WINDOW_INVALID')
            acceptance_path=_trusted_file(root/'legacy-acceptance.json')
            accepted=read_private_json(acceptance_path)
            operation=operation_uuid(accepted['operation_id'])
            _trusted_directory(root/'journal')
            journal_path=_trusted_file(root/'journal'/(operation+'.json'))
            journal=read_private_json(journal_path)
            if (journal.get('kind') != 'legacy-register' or journal.get('status') != 'COMMITTED'
                    or journal.get('phase') != 'REGISTERED' or journal.get('operation_id') != operation
                    or journal.get('environment') != self.plan.environment or journal.get('project') != self.plan.project
                    or journal.get('version_root') != str(layout.root)
                    or str(layout.root) != self.plan.metadata['previous_version_root']
                    or accepted.get('status') != 'ACCEPTED' or accepted.get('source_commit') != LEGACY_SOURCE
                    or accepted.get('version_root') != str(layout.root)
                    or accepted.get('manifest_sha256') != journal.get('manifest_sha256')
                    or accepted.get('sample') != journal.get('sample')
                    or journal.get('targets',{}).get('legacy-acceptance.json') != accepted):
                fail('LEGACY_COMMITTED_REGISTRATION_INVALID')
            expected={'legacy-acceptance.json','revisions/legacy-'+operation+'.json',
                'owner/owned-'+operation+'.json','owner/current.json','active-deployment.json',
                'current-config.json','host-runtime.json'}
            if set(journal['targets']) != expected or set(journal['published_identities']) != expected:
                fail('LEGACY_COMMITTED_REGISTRATION_INVALID')
            for relative,target in journal['targets'].items():
                path=_trusted_file(root/relative)
                if (read_ordinary(path,private=True) != canonical_bytes(target)
                        or file_identity(path) != journal['published_identities'][relative]):
                    fail('LEGACY_COMMITTED_REGISTRATION_DRIFT')
            revision=journal['targets']['revisions/legacy-'+operation+'.json']
            if (revision.get('revision') != 'legacy-'+operation or revision.get('environment') != self.plan.environment
                    or revision.get('source',{}).get('source_commit') != LEGACY_SOURCE
                    or revision.get('source',{}).get('version_root') != str(layout.root)
                    or revision.get('source',{}).get('material_digest') != journal['manifest_sha256']
                    or revision.get('role_values') != accepted['sample']['role_values']):
                fail('LEGACY_COMMITTED_REGISTRATION_INVALID')
            input_path=_trusted_file(Path(journal['input_path']))
            raw=read_ordinary(input_path,private=True)
            if sha256(raw) != journal['input_sha256'] or file_identity(input_path) != journal['input_identity']:
                fail('LEGACY_REGISTRATION_INPUT_DRIFT')
            if (json.loads(raw) != payload or payload.get('operation_id') != operation
                    or payload.get('environment') != self.plan.environment or payload.get('task') != 'GOV-V2-04A'
                    or payload.get('source_commit') != LEGACY_SOURCE or payload.get('version_root') != str(layout.root)
                    or payload.get('manifest_sha256') != journal['manifest_sha256']
                    or payload.get('window',{}).get('project') != self.plan.project
                    or set(accepted['sample']['objects']) != set(RUNTIME_ROLE_NAMES)
                    or any(accepted['sample']['objects'][role].get('id') != payload['container_ids'][role]
                        for role in RUNTIME_ROLE_NAMES)):
                fail('LEGACY_COMMITTED_REGISTRATION_INVALID')
            old_window=payload['window']
            if (old_window.get('status') != 'APPROVED' or old_window.get('contract') != 'GOV04'
                    or old_window.get('exclusive') is not True or old_window.get('operation_id') != operation
                    or old_window.get('environment') != self.plan.environment
                    or old_window.get('project') != self.plan.project or old_window.get('source_commit') != LEGACY_SOURCE
                    or old_window.get('version_root') != str(layout.root)
                    or journal.get('generated_compose') != accepted.get('generated_compose')):
                fail('LEGACY_COMMITTED_REGISTRATION_INVALID')
            return {'registration_operation_id':operation,'migration_operation_id':self.plan.operation_id,
                'registration_journal_sha256':sha256(read_ordinary(journal_path,private=True)),
                'registration_input_sha256':sha256(raw),'original_actual_binding':accepted['sample']['actual_binding'],
                'maintenance_window_sha256':sha256(read_ordinary(window_path,private=True)),
                'maintenance_expires_at':window['expires_at'],'current_checked_at':datetime.now(timezone.utc).isoformat()}
        except (KeyError,ValueError,TypeError,AttributeError,OSError):
            fail('LEGACY_COMMITTED_REGISTRATION_INVALID')


def load_actual_binding(payload,layout,approval_root,*,_registration=None):
    """PM-provisioned private approval, bound sources, never standard fallback."""
    from .application import _trusted_directory,_trusted_file
    historical=None
    if _registration is not None:
        if not isinstance(_registration,_CommittedRegistrationApproval):
            fail('LEGACY_COMMITTED_REGISTRATION_INVALID')
        historical=_registration.validate(payload,layout,approval_root)
    selector=payload.get('actual_binding')
    if not isinstance(selector,Mapping) or approval_root is None:
        fail('LEGACY_ACTUAL_APPROVAL_REQUIRED')
    identifier=operation_uuid(selector.get('approval_id'))
    directory=_trusted_directory(Path(approval_root))
    path=_trusted_file(directory/(identifier+'.json'))
    raw=read_ordinary(path,private=True)
    if sha256(raw)!=selector.get('approval_sha256'):fail('LEGACY_ACTUAL_APPROVAL_DRIFT')
    approval=read_private_json(path)
    request={key:value for key,value in payload.items() if key!='actual_binding'}
    try:
        sampled=datetime.fromisoformat(approval['sampled_at'].replace('Z','+00:00'))
        expires=datetime.fromisoformat(approval['expires_at'].replace('Z','+00:00'))
        opens=datetime.fromisoformat(payload['window']['opens_at'].replace('Z','+00:00'))
        window_end=datetime.fromisoformat(payload['window']['expires_at'].replace('Z','+00:00'))
        valid=(approval['contract']=='GOV-V2-04A-ACTUAL-v1' and approval['status']=='APPROVED'
            and approval['approved_by']=='PM' and bool(approval['pm_task_ref']) and bool(approval['decision_ref'])
            and approval['operation_id']==payload['operation_id'] and approval['environment']==payload['environment']
            and approval['source_commit']==LEGACY_SOURCE and approval['version_root']==str(layout.root)
            and approval['request_sha256']==sha256(canonical_bytes(request))
            and sampled.tzinfo is not None and expires.tzinfo is not None
            and opens<=sampled<expires<=window_end and sampled<=datetime.now(timezone.utc)
            and (historical is not None or datetime.now(timezone.utc)<expires))
    except (KeyError,ValueError,TypeError,AttributeError):valid=False
    if not valid:fail('LEGACY_ACTUAL_APPROVAL_INVALID')
    def read_binding(binding,private):
        root=_trusted_directory(Path(binding['resolve_root']))
        file=_trusted_file(Path(binding['path']))
        data=read_ordinary(file,private=private)
        if sha256(data)!=binding.get('sha256') or file_identity(file)!=binding.get('identity'):
            fail('LEGACY_ACTUAL_SOURCE_DRIFT')
        return data,str(root)
    values_raw,values_root=read_binding(approval['values'],True)
    value_document=read_private_json(Path(approval['values']['path']))
    if canonical_bytes(value_document)!=values_raw:fail('LEGACY_ACTUAL_SOURCE_INVALID')
    values=dict(value_document['values'])
    from .config import SECRET_BINDINGS,MATERIAL_ROLE_PATH_FIELDS
    for name in {binding.source_key for binding in SECRET_BINDINGS}|MATERIAL_ROLE_PATH_FIELDS:
        value=values.get(name)
        if isinstance(value,str) and value and not os.path.isabs(value):
            values[name]=os.path.normpath(os.path.join(values_root,value))
    roles=approval['roles'];sources={}
    if set(roles)!=set(RUNTIME_ROLE_NAMES):fail('LEGACY_ACTUAL_ROLE_BINDING_INVALID')
    for role,binding in roles.items():
        if binding.get('cid')!=payload['container_ids'][role]:fail('LEGACY_ACTUAL_ROLE_BINDING_INVALID')
    if set(approval['sources'])!={binding['source'] for binding in roles.values()}:
        fail('LEGACY_ACTUAL_ROLE_BINDING_INVALID')
    for name,binding in approval['sources'].items():
        env_raw,root=read_binding(binding['env'],True)
        compose_raw,compose_root=read_binding(binding['compose'],False)
        if root!=compose_root:fail('LEGACY_ACTUAL_SOURCE_INVALID')
        source_values=parse_env(env_raw.decode('utf-8'))
        if source_values['COMPOSE_PROJECT_NAME']!=values['COMPOSE_PROJECT_NAME']:
            fail('LEGACY_ACTUAL_ROLE_BINDING_INVALID')
        sources[name]={'values':source_values,'compose_text':compose_raw.decode('utf-8'),'resolve_root':root,
                       'compose_path':binding['compose']['path']}
    generated = approval.get('generated_compose')
    proof = None
    if generated is not None:
        if (not isinstance(generated, Mapping)
                or generated.get('operation_id') != payload['operation_id']
                or generated.get('environment') != payload['environment']
                or generated.get('project') != payload['window']['project']
                or generated.get('project') != values['COMPOSE_PROJECT_NAME']
                or generated.get('manifest_sha256') != payload.get('manifest_sha256')):
            fail('LEGACY_GENERATED_COMPOSE_BINDING_INVALID')
        proof = GeneratedComposeBinding(dict(generated))
        _verify_generated_compose(proof, layout,
                                  sha256(read_ordinary(_trusted_file(layout.root/'MANIFEST-SHA256.txt'))))
    result={'values':values,'roles':roles,'sources':sources,'generated_compose':proof,
            'receipt':{'approval_id':identifier,'approval_sha256':sha256(raw),
                'source_bindings_sha256':sha256(canonical_bytes(approval['sources'])),
                'values_sha256':sha256(values_raw),'sampled_at':approval['sampled_at']}}
    if historical is not None:
        if result['receipt'] != historical['original_actual_binding']:
            fail('LEGACY_COMMITTED_REGISTRATION_INVALID')
        result['migration_authorization']=historical
    return result


class LegacyRuntimeReader:
    """Read-only external snapshot reader; no registry or legacy mutation."""
    child_acquires_control_lock = True
    def __init__(self, payload, layout, *, approval_root=None, _registration=None):
        self.payload, self.layout = payload, layout
        self.approval_root=approval_root
        self._registration=_registration
        from .application import _trusted_directory, _trusted_file
        descriptor = payload['host_runtime']
        if (not isinstance(descriptor.get('path'), list) or not descriptor['path']
                or not isinstance(descriptor.get('python'), str)):
            fail('HOST_RUNTIME_DESCRIPTOR_INVALID')
        _trusted_file(Path(descriptor['python']))
        for directory in descriptor['path']:
            _trusted_directory(Path(directory))
        self.host_path = descriptor['path']
        self.env = {'PATH': __import__('os').pathsep.join(self.host_path), 'HOME': '/root', 'LANG': 'C.UTF-8'}

    def run(self, argv, *, timeout=30, env=None):
        try:
            result = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True,
                                    env=self.env if env is None else env, timeout=timeout, check=False)
        except (OSError, subprocess.TimeoutExpired):
            fail('LEGACY_EXTERNAL_READ_UNKNOWN')
        if result.returncode != 0:
            fail('LEGACY_EXTERNAL_READ_UNKNOWN')
        return result.stdout

    def sample(self, payload, layout):
        from .operations import LegacySubprocessActionAdapter
        from .config import SubprocessComposeRenderer, synthetic_role_snapshots_from_compose
        actual=load_actual_binding(payload,layout,self.approval_root,_registration=self._registration)
        verify_legacy_source(layout.runtime_root, generated_compose=actual.get('generated_compose'))
        control_raw=read_ordinary(layout.runtime_root / '.env', private=True)
        values = parse_env(control_raw.decode('utf-8'))
        project = values['COMPOSE_PROJECT_NAME']
        adapter = LegacySubprocessActionAdapter(root=layout.runtime_root, project=project,
            control_script=layout.script_root / 'proxmox-refresh-control.sh', host_path=self.host_path,
            admission_reader=lambda fields: {'CONFIRMED_TRUE': True, 'CONFIRMED_FALSE': False}.get(
                fields.get('FENCE_STATE')) if fields.get('RESULT') == 'PASS' and fields.get('CODE') == 'STATUS_OK' else None)
        observed = adapter.observe()
        actual_values=dict(actual['values'])
        if (actual_values.get(CONTROLLED_CAPABILITY_KEY,values[CONTROLLED_CAPABILITY_KEY])!=values[CONTROLLED_CAPABILITY_KEY]
                or actual_values.get('COMPOSE_PROJECT_NAME')!=project):fail('LEGACY_ACTUAL_CONTROL_CONFLICT')
        actual_values[CONTROLLED_CAPABILITY_KEY]=values[CONTROLLED_CAPABILITY_KEY]
        renders={};roles={}
        for name,source in actual['sources'].items():
            rendered=SubprocessComposeRenderer(command_path=self.host_path).render_json(
                source['compose_text'],source['values'],project_directory=source['resolve_root'])
            selected=tuple(role for role,binding in actual['roles'].items() if binding['source']==name)
            snapshots=synthetic_role_snapshots_from_compose(rendered,actual_values,required_roles=selected)
            roles.update(snapshots);renders[name]=rendered
        ids = payload.get('container_ids', {})
        if set(ids) != set(RUNTIME_ROLE_NAMES):
            fail('LEGACY_OBJECT_IDENTITY_INVALID')
        objects = {};observations={};command_facts={}
        for role in RUNTIME_ROLE_NAMES:
            role_binding=actual['roles'][role]
            rendered=renders[role_binding['source']]
            cid = ids[role]
            queried=self.run(['docker','ps','-aq','--no-trunc','--filter',
                'label=com.docker.compose.project='+project,'--filter','label=com.docker.compose.service='+role]).decode('ascii').splitlines()
            if cid is None:
                if queried:fail('LEGACY_OBJECT_IDENTITY_INVALID')
            elif queried!=[cid]:fail('LEGACY_OBJECT_IDENTITY_INVALID')
            if (role == 'proxmox-refresh-worker' and cid is None
                    and observed.worker_state == 'NONE' and observed.db_enabled is False
                    and observed.admission is False):
                absent = self.run(['docker','ps','-aq','--no-trunc','--filter',
                    'label=com.docker.compose.project='+project,'--filter',
                    'label=com.docker.compose.service='+role])
                if absent.strip():
                    fail('LEGACY_OBJECT_IDENTITY_INVALID')
                objects[role] = {'id':None,'project':project,'service':role,'absent':True}
                continue
            if not isinstance(cid, str) or not re.fullmatch(r'[0-9a-f]{64}', cid):
                fail('LEGACY_OBJECT_IDENTITY_INVALID')
            rows = json.loads(self.run(['docker', 'inspect', cid]))
            if len(rows) != 1:
                fail('LEGACY_OBJECT_IDENTITY_INVALID')
            row = bind_physical_networks(self,rows[0])
            source=actual['sources'][role_binding['source']]
            labels=row.get('Config',{}).get('Labels') or {}
            if (labels.get('com.docker.compose.project.working_dir')!=source['resolve_root']
                    or labels.get('com.docker.compose.project.config_files')!=source['compose_path']):
                fail('LEGACY_ACTUAL_CREATION_SOURCE_DRIFT')
            service = rendered['services'][role]
            image = json.loads(self.run(['docker', 'image', 'inspect', service['image']]))[0]
            validate_container(row, role=role, project=project, service=service,
                               rendered=rendered, image=image, cid=cid)
            from .config import effective_container_commands
            effective_ep, effective_cmd = effective_container_commands(service, image.get('Config') or {})
            command_facts[role] = {
                'image_id': image['Id'], 'entrypoint_present': 'entrypoint' in service,
                'command_present': 'command' in service,
                'declared_entrypoint': service.get('entrypoint'), 'declared_command': service.get('command'),
                'effective_entrypoint': effective_ep, 'effective_command': effective_cmd,
                'platform_contract': 'compose-2.40.3-daemon-29.1.3',
            }
            if role in {'api', 'sync-worker', 'revoke-worker', 'proxmox-refresh-worker',
                        'gateway', 'gateway-worker', 'frontend'}:
                if (image.get('Config', {}).get('Labels') or {}).get('org.opencontainers.image.revision') != LEGACY_SOURCE:
                    fail('LEGACY_OBJECT_SOURCE_INVALID')
            if role == 'proxmox-refresh-worker':
                expected_running = observed.db_enabled
            else:
                expected_running = True
            state=row['State']
            if (state.get('Paused',False) is not False or state.get('Restarting',False) is not False
                    or (expected_running and (state.get('Status')!='running' or state.get('Running') is not True
                        or type(state.get('Pid')) is not int or state['Pid']<=0
                        or (service.get('healthcheck') and state.get('Health',{}).get('Status')!='healthy')))
                    or (not expected_running and not stopped_state(row))):
                fail('LEGACY_OBJECT_STATE_INVALID')
            objects[role] = container_identity(row)
            observations[role]=runtime_observation(row)
        guac = guac_fingerprint(self, ids['guac-db'], actual_values)
        from .application import _trusted_file
        secret_file_bindings=read_secret_file_bindings(actual,renders)
        # The original gates must be resolved before initial acceptance. Their
        # source must be part of this fixed legacy manifest, never a nearby H.
        h = layout.script_root / 'fe012-21-contract-preflight.sh'
        relative = h.relative_to(layout.root).as_posix()
        required_line = sha256(read_ordinary(_trusted_file(h))) + '  ' + relative
        if required_line not in read_ordinary(layout.root/'MANIFEST-SHA256.txt').decode('ascii').splitlines():
            fail('LEGACY_MANIFEST_INVALID')
        for role in ('backend','gateway'):
            from .operations import legacy_script_argv
            gate = self.run(legacy_script_argv(h,'SERVICE','--host-preflight',
                expected_sha256=required_line.split('  ', 1)[0],
                expected_bash_sha256=adapter._legacy_bash_digest), timeout=90, env=adapter._h_env(role))
            if ('FE012_21_PREFLIGHT=PASS MODE=SERVICE SCOPE=HOST_SCHEMA ROLE='+role).encode() not in gate.splitlines():
                fail('LEGACY_ORIGINAL_GATE_UNVERIFIED')
        if read_ordinary(layout.runtime_root/'.env',private=True)!=control_raw:
            fail('LEGACY_CONTROL_ENV_DRIFT')
        result={'values': actual_values, 'role_values': {name: value.to_mapping() for name, value in roles.items()
                if name in RUNTIME_ROLE_NAMES}, 'observation': observation_value(observed),
                'objects': objects, 'guac_schema_sha256': guac,'actual_binding':actual['receipt'],
                'runtime_observations':observations,'command_facts':command_facts,
                'control_env_sha256':sha256(control_raw),'secret_file_bindings':secret_file_bindings}
        if 'migration_authorization' in actual:result['migration_authorization']=actual['migration_authorization']
        return result


def container_identity(row):
    return {'id': row['Id'], 'image_id': row['Image'],
            'project': row['Config']['Labels']['com.docker.compose.project'],
            'service': row['Config']['Labels']['com.docker.compose.service'],
            'mounts': sorted(({'type': item['Type'], 'source': item.get('Name') if item['Type'] == 'volume' else item['Source'],
                              'target': item['Destination'], 'rw': item['RW']} for item in row['Mounts']),
                             key=lambda item: item['target']),
            'source_commit':(row['Config'].get('Labels') or {}).get('org.opencontainers.image.revision'),
            'config_sha256':sha256(canonical_bytes({key:row['Config'].get(key) for key in
                ('Image','Env','Cmd','Entrypoint','User','Labels')})),
            'ports_sha256':sha256(canonical_bytes(row.get('HostConfig',{}).get('PortBindings') or {})),
            'networks': {name: {'id': row.get('_physical_networks',{}).get(name,value.get('NetworkID',''))}
                         for name, value in sorted(row['NetworkSettings']['Networks'].items())}}


def runtime_observation(row):
    return {'state':dict(row['State']),'networks':{
        name:{key:value.get(key) for key in ('IPAddress','GlobalIPv6Address','Gateway','IPv6Gateway','EndpointID')}
        for name,value in row['NetworkSettings']['Networks'].items()}}


def bind_physical_networks(reader,row):
    physical={}
    for name in row['NetworkSettings']['Networks']:
        values=json.loads(reader.run(['docker','network','inspect',name]))
        if (not isinstance(values,list) or len(values)!=1 or values[0].get('Name')!=name
                or not re.fullmatch(r'[0-9a-f]{64}',values[0].get('Id',''))):
            fail('LEGACY_PHYSICAL_RESOURCE_INVALID')
        observed=row['NetworkSettings']['Networks'][name].get('NetworkID')
        if observed and observed!=values[0]['Id']:fail('LEGACY_PHYSICAL_RESOURCE_INVALID')
        physical[name]=values[0]['Id']
    row['_physical_networks']=physical
    return row


def stopped_state(row):
    state=row['State']
    return (state.get('Status') in {'created','exited'} and state.get('Running') is False
            and type(state.get('Pid')) is int and state['Pid']==0
            and state.get('Paused',False) is False and state.get('Restarting',False) is False)


def validate_container(row, *, role, project, service, rendered, image, cid):
    from .config import decode_compose_serialized_value, effective_container_commands
    config = row.get('Config', {})
    labels = config.get('Labels') or {}
    if (row.get('Id') != cid or row.get('Image') != image.get('Id')
            or labels.get('com.docker.compose.project') != project
            or labels.get('com.docker.compose.service') != role
            or config.get('Image') != service['image']):
        fail('LEGACY_OBJECT_IDENTITY_INVALID')
    image_config = image.get('Config') or {}
    expected_env = dict(item.split('=', 1) for item in image_config.get('Env') or [])
    expected_env.update({name: decode_compose_serialized_value(str(value)) for name, value in service.get('environment', {}).items()})
    env_rows = config.get('Env') or []
    actual_env = dict(item.split('=', 1) for item in env_rows)
    if len(actual_env) != len(env_rows) or actual_env != expected_env:
        fail('LEGACY_OBJECT_CONFIG_INVALID')
    expected_entrypoint, expected_command = effective_container_commands(service, image_config)
    if (config.get('Cmd') != expected_command
            or config.get('Entrypoint') != expected_entrypoint
            or (config.get('User') or '') != (service.get('user', image_config.get('User')) or '')):
        fail('LEGACY_OBJECT_CONFIG_INVALID')
    networks = {rendered['networks'][name]['name'] for name in service.get('networks', {})}
    if set(row['NetworkSettings']['Networks']) != networks:
        fail('LEGACY_OBJECT_CONFIG_INVALID')
    expected_mounts = {}
    for item in service.get('volumes', []):
        name = rendered['volumes'][item['source']]['name'] if item['type'] == 'volume' else item['source']
        expected_mounts[item['target']] = (item['type'], name, not item.get('read_only', False))
    for item in service.get('secrets', []):
        name = item['source'] if isinstance(item, Mapping) else item
        target = item.get('target', name) if isinstance(item, Mapping) else name
        if not target.startswith('/'):
            target = '/run/secrets/' + target
        expected_mounts[target] = ('bind', rendered['secrets'][name]['file'], False)
    actual_mounts = {item['Destination']: (item['Type'], item.get('Name') if item['Type'] == 'volume' else item['Source'], item['RW'])
                     for item in row['Mounts']}
    if actual_mounts != expected_mounts:
        fail('LEGACY_OBJECT_CONFIG_INVALID')
    expected_hosts = service.get('extra_hosts') or {}
    if isinstance(expected_hosts, list):
        expected_hosts = dict(entry.split('=', 1) if '=' in entry else entry.split(':', 1)
                              for entry in expected_hosts)
    actual_hosts = row.get('HostConfig', {}).get('ExtraHosts') or []
    if (not isinstance(expected_hosts, Mapping) or not isinstance(actual_hosts, list)
            or any(not isinstance(entry, str) or ':' not in entry for entry in actual_hosts)
            or len(actual_hosts) != len(expected_hosts)
            or dict(entry.split(':', 1) for entry in actual_hosts) != expected_hosts):
        fail('PVE_HOST_MAPPING_READBACK_INVALID')
    expected_ports = {}
    for item in service.get('ports', []):
        key = str(item['target']) + '/' + item.get('protocol', 'tcp')
        expected_ports.setdefault(key, []).append({'HostIp': item.get('host_ip', ''), 'HostPort': str(item['published'])})
    actual_ports = row.get('HostConfig', {}).get('PortBindings') or {}
    if actual_ports != expected_ports:
        fail('LEGACY_OBJECT_CONFIG_INVALID')


def guac_fingerprint(reader, cid: str, values: Mapping[str, str]) -> str:
    if not re.fullmatch(r'[0-9a-f]{64}', cid):
        fail('LEGACY_OBJECT_IDENTITY_INVALID')
    # Original mysql client, read-only schema projection. Secret expansion is
    # entirely inside the controlled container; it never enters argv/output.
    query = ("SELECT TABLE_NAME,COLUMN_NAME,ORDINAL_POSITION,COLUMN_TYPE,IS_NULLABLE,COALESCE(COLUMN_DEFAULT,'<NULL>'),EXTRA "
             "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() ORDER BY TABLE_NAME,ORDINAL_POSITION;"
             "SELECT TABLE_NAME,INDEX_NAME,NON_UNIQUE,SEQ_IN_INDEX,COLUMN_NAME,COALESCE(SUB_PART,0),INDEX_TYPE "
             "FROM information_schema.STATISTICS WHERE TABLE_SCHEMA=DATABASE() ORDER BY TABLE_NAME,INDEX_NAME,SEQ_IN_INDEX;"
             "SELECT VERSION();")
    raw = reader.run(['docker', 'exec', cid, 'sh', '-c',
        'export MYSQL_PWD="$(cat /run/secrets/guac_db_password)"; exec mysql --protocol=TCP --host=127.0.0.1 --batch --skip-column-names "$@"',
        'remoteops-guac-read', '--user=' + values['GUACAMOLE_MYSQL_USER'],
        '--database=' + values['GUACAMOLE_MYSQL_DATABASE'], '--execute=' + query], timeout=60)
    if not raw or b'guacamole_' not in raw:
        fail('LEGACY_GUAC_SCHEMA_UNVERIFIED')
    return sha256(raw)


HOST_FIELDS = {'app-mysql': 'FE012_21_HOST_BACKEND_DATABASE_URL', 'gateway-db': 'FE012_21_HOST_GATEWAY_DATABASE_URL'}


def relocated_values(revision: ConfigRevision, locations: Mapping[str, Any]):
    values = dict(revision.values)
    if set(locations) != set(HOST_FIELDS):
        fail('LEGACY_LOCATION_INVALID')
    for role, field in HOST_FIELDS.items():
        location = locations[role]
        if (not re.fullmatch(r'[0-9a-f]{64}', location.get('cid', ''))
                or not re.fullmatch(r'[0-9a-f]{64}', location.get('network_id', ''))
                or not location.get('network') or location.get('port') != 3306):
            fail('LEGACY_LOCATION_INVALID')
        try:
            host = str(ipaddress.ip_address(location['host']))
            old = urlsplit(values[field])
            if old.port != 3306 or not old.hostname or not old.scheme or not old.path:
                raise ValueError
        except (KeyError, ValueError, TypeError):
            fail('LEGACY_LOCATION_INVALID')
        credentials = old.netloc.rsplit('@', 1)[0] + '@' if '@' in old.netloc else ''
        netloc = credentials + ('[' + host + ']' if ':' in host else host) + ':3306'
        values[field] = urlunsplit((old.scheme, netloc, old.path, old.query, old.fragment))
    return values


def effective_plan(context: Mapping[str, Any], store):
    from .operations import OperationPlan
    plan = OperationPlan.from_value(context['plan'])
    receipt = context.get('derivation')
    if receipt is None:
        return plan
    if (plan.metadata.get('profile') != 'legacy-migrate' or store is None
            or receipt.get('plan_sha256') != sha256(canonical_bytes(plan.as_dict()))
            or receipt.get('prepared_revision') != plan.target_revision):
        fail('LEGACY_EFFECTIVE_TARGET_INVALID')
    prepared = store.read_revision(plan.target_revision)
    target = store.read_revision(receipt['target_revision'])
    expected_values = relocated_values(prepared, receipt['locations'])
    if (target.source != prepared.source or target.environment != prepared.environment
            or dict(target.values) != expected_values or target.role_values != prepared.role_values
            or target.capability_rules != prepared.capability_rules
            or target.fingerprint != receipt.get('revision_fingerprint')
            or (target.revision != prepared.revision and target.parent_revision != prepared.revision)):
        fail('LEGACY_EFFECTIVE_TARGET_INVALID')
    return replace(plan, target_revision=target.revision,
                   metadata={**plan.metadata, 'target_env_sha256': receipt['env_sha256'],
                             'target_compose_sha256': receipt['compose_sha256']})


def resolve_config(app, plan, context, high):
    from .application import _trusted_directory
    from .config import CapabilityObservation, build_compose_render
    from .core import fsync_directory
    if (plan.metadata.get('profile') != 'legacy-migrate' or context.get('migration_phase') != 'DATA_READY'
            or app.engine._held_high is not high):
        fail('LEGACY_CONFIG_PHASE_INVALID')
    high.assert_valid()
    root = _trusted_directory(Path(plan.version_root))
    prepared = app.store.read_revision(plan.target_revision)
    receipt = context.get('derivation')
    stage = app.registry_root / 'journal' / plan.operation_id / 'legacy-files'
    if receipt is None:
        before_env = read_ordinary(root / '.env', private=True)
        before_compose = read_ordinary(root / 'docker-compose.yml', private=True)
        if (sha256(before_env) != plan.metadata['target_env_sha256']
                or sha256(before_compose) != plan.metadata['target_compose_sha256']):
            fail('LEGACY_PREPARED_FILES_DRIFT')
        locations = context['data_receipt']['locations']
        values = relocated_values(prepared, locations)
        target = prepared if values == dict(prepared.values) else ConfigRevision.from_values(
            'legacy-location-' + plan.operation_id, prepared.environment, prepared.source, values,
            parent_revision=prepared.revision, role_values=prepared.role_values,
            capability_rules=prepared.capability_rules, pve_host_mapping=prepared.pve_host_mapping)
        enabled = parse_env(before_env.decode('utf-8'))[CONTROLLED_CAPABILITY_KEY] == 'true'
        class PreparedCapability:
            def resolve(self, **request):
                return CapabilityObservation(CONTROLLED_CAPABILITY_KEY, enabled, 'inherit_active', True,
                    request['source_commit'], request['config_revision'])
        app._ensure_renderer()
        rendered = build_compose_render(read_ordinary(root / 'templates/docker-compose.yml').decode('utf-8'),
            target, renderer=app.renderer, capability_resolver=PreparedCapability())
        env_data = rendered.env_text.encode('utf-8')
        compose_data = rendered.compose_text.encode('utf-8')
        # Unchanged locations reuse the exact preparation bytes and revision.
        if target.revision == prepared.revision:
            env_data, compose_data = before_env, before_compose
        app.store.revisions.mkdir(mode=0o700, parents=True, exist_ok=True)
        _trusted_directory(app.store.revisions)
        app.store._write_immutable_revision(target)
        stage.mkdir(mode=0o700, parents=True, exist_ok=True)
        _trusted_directory(stage)
        files = {}
        for name, data, before in (('.env', env_data, before_env),
                                    ('docker-compose.yml', compose_data, before_compose)):
            staged = stage / name
            if staged.exists():
                if read_ordinary(staged, private=True) != data:
                    fail('LEGACY_DERIVATION_STAGE_DRIFT')
            else:
                atomic_write(staged, data, replace=False)
            candidate = stage / (name + '.publish')
            if candidate.exists():
                if read_ordinary(candidate, private=True) != data:
                    fail('LEGACY_DERIVATION_STAGE_DRIFT')
            else:
                atomic_write(candidate, data, replace=False)
            files[name] = {'before_sha256': sha256(before), 'before_identity': file_identity(root / name),
                           'target_sha256': sha256(data), 'target_identity': file_identity(candidate) if before != data else file_identity(root / name)}
        receipt = {'operation_id': plan.operation_id, 'plan_sha256': sha256(canonical_bytes(plan.as_dict())),
                   'prepared_revision': prepared.revision, 'target_revision': target.revision,
                   'revision_fingerprint': target.fingerprint, 'locations': locations,
                   'env_sha256': sha256(env_data), 'compose_sha256': sha256(compose_data),
                   'files': files, 'status': 'STAGED'}
        context['derivation'] = receipt
        app.engine._write_journal(context)
    effective_plan(context, app.store)
    for name, expected in receipt['files'].items():
        high.assert_valid()
        destination = root / name
        staged = stage / name
        data = read_ordinary(staged, private=True)
        if sha256(data) != expected['target_sha256']:
            fail('LEGACY_DERIVATION_STAGE_DRIFT')
        raw = read_ordinary(destination, private=True)
        identity = file_identity(destination)
        if identity == expected['target_identity'] and sha256(raw) == expected['target_sha256']:
            continue
        if identity != expected['before_identity'] or sha256(raw) != expected['before_sha256']:
            fail('LEGACY_DERIVATION_EXTERNAL_DRIFT')
        if expected['before_sha256'] == expected['target_sha256']:
            # No byte change: retain the original inode, not a cosmetic rewrite.
            continue
        candidate = stage / (name + '.publish')
        if file_identity(candidate) != expected['target_identity'] or read_ordinary(candidate, private=True) != data:
            fail('LEGACY_DERIVATION_STAGE_DRIFT')
        high.assert_valid()
        if file_identity(destination) != expected['before_identity']:
            fail('LEGACY_DERIVATION_EXTERNAL_DRIFT')
        os.replace(candidate, destination)
        fsync_directory(destination.parent)
        if file_identity(destination) != expected['target_identity'] or read_ordinary(destination, private=True) != data:
            fail('LEGACY_DERIVATION_EXTERNAL_DRIFT')
    receipt['status'] = 'PUBLISHED'
    app.engine._write_journal(context)
    return effective_plan(context, app.store)


def assert_migration_files(context, plan, *, before_control=False):
    receipt = context.get('derivation')
    if receipt is None or receipt.get('status') != 'PUBLISHED':
        fail('LEGACY_EFFECTIVE_TARGET_INVALID')
    for name, expected in receipt['files'].items():
        path = Path(plan.version_root) / name
        if sha256(read_ordinary(path, private=True)) != expected['target_sha256']:
            fail('LEGACY_DERIVATION_EXTERNAL_DRIFT')
        identity = expected['target_identity']
        enable = context.get('migration_effects', {}).get('enable', {})
        if name == '.env' and enable.get('state') == 'CONFIRMED':
            identity = enable.get('receipt', {}).get('env_identity', identity)
        # An issued UNKNOWN original enable may have atomically persisted the
        # same true bytes. Its same-object control readback pins that inode;
        # no mutation is replayed to obtain the proof.
        if name == '.env' and not before_control and enable.get('state') in {'ISSUED', 'UNKNOWN'}:
            continue
        if file_identity(path) != identity:
            fail('LEGACY_DERIVATION_EXTERNAL_DRIFT')


class FirstMigration:
    """Fixed stages. Each external mutation has a durable intent and readback.

    An issued/UNKNOWN effect is observed on resume; it is never sent again.
    Confirmed effects advance the same UUID into its unissued next step.
    """
    def __init__(self, engine):
        self.engine = engine

    def _external(self, plan):
        adapter = self.engine.adapter
        external=getattr(adapter, 'migration_runtime', None) or MigrationRuntime(adapter, plan, self.engine.journal_dir.parent)
        external.operation_context=self._context
        external.operation_high=self.engine._held_high
        return external

    def _stage(self, context, phase):
        context.update(migration_phase=phase, phase=phase, status='IN_PROGRESS', detail='')
        self.engine._write_journal(context)

    def _effect(self, context, high, name, intent, action, confirm, before_action=None):
        effects = context.setdefault('migration_effects', {})
        effect = effects.get(name)
        if effect is None:
            effect = {'state': 'NOT_ISSUED', 'intent': intent}
            effects[name] = effect
            self.engine._write_journal(context)
        elif effect['intent'] != intent:
            fail('LEGACY_EFFECT_IDENTITY_CHANGED')
        if effect['state'] in {'CONFIRMED','CONDITIONAL_CONFIRMED'}:
            return effect['receipt']
        if effect['state'] == 'NOT_ISSUED':
            if before_action is not None:
                high.assert_valid()
                precondition=before_action()
                if isinstance(precondition,Mapping):
                    effect['precondition_receipt']=dict(precondition)
                    self.engine._write_journal(context)
            effect['state'] = 'ISSUED'
            effect['issued_at']=datetime.now(timezone.utc).isoformat()
            self.engine._write_journal(context)
            high.assert_valid()
            try:
                outcome = action()
                effect['returned'] = {'status': getattr(outcome, 'status', 'UNKNOWN'),
                                      'code': getattr(outcome, 'code', '')}
            except Exception:
                effect['returned'] = {'status': 'UNKNOWN', 'code': 'LEGACY_EXTERNAL_ACTION_UNKNOWN'}
            effect['returned_at']=datetime.now(timezone.utc).isoformat()
            self.engine._write_journal(context)
        high.assert_valid()
        receipt = confirm(effect['intent'])
        if receipt is None:
            effect['state'] = 'UNKNOWN'
            self.engine._write_journal(context)
            if name=='stop-writers':
                directory=self.engine.journal_dir/context['operation_id']
                directory.mkdir(mode=0o700,exist_ok=True)
                snapshot=directory/'UNKNOWN-stop-writers.json'
                if not snapshot.exists():atomic_write(snapshot,canonical_bytes({**context,'status':'UNKNOWN',
                    'phase':'UNKNOWN','detail':'LEGACY_EXTERNAL_EFFECT_UNKNOWN'}),replace=False)
            fail('LEGACY_EXTERNAL_EFFECT_UNKNOWN')
        conditional=any(isinstance(value,Mapping) and value.get('conditional_accepted') is True for value in receipt.values())
        effect.update(state='CONDITIONAL_CONFIRMED' if conditional else 'CONFIRMED', receipt=receipt)
        self.engine._write_journal(context)
        return receipt

    def run(self, context, high):
        engine = self.engine
        self._context=context
        try:
            plan = engine._context_plan(context)
            from .operations import OperationPlan
            original = OperationPlan.from_value(context['plan'])
            engine._validate_plan(original)
            if engine.migration_validator is not None:
                engine.migration_validator(plan)
            if (original.services != MIGRATION_ROLES or original.need_drain != ('pve',)
                    or original.final_state != 'preserve' or original.metadata.get('previous_source_commit') != LEGACY_SOURCE):
                fail('LEGACY_MIGRATION_PLAN_INVALID')
            if context.get('status') == 'COMPLETE':
                engine._bind_target(context)
                if engine.effect_verifier is not None and engine.effect_verifier(plan).status != 'PASS':
                    fail('EFFECT_READBACK_UNKNOWN')
                return
            external = self._external(plan)
            phase = context.get('migration_phase', 'PREPARED')
            if phase in {'CONFIG_RESOLVED','DATABASE_GATES_PASS','WORKER_STAGED','SERVICES_SWITCHED','TARGET_VERIFIED',
                         'ACTIVE_SELECTED','FEATURES_RESTORED'}:
                assert_migration_files(context, plan, before_control=phase in {
                    'CONFIG_RESOLVED','DATABASE_GATES_PASS','WORKER_STAGED','SERVICES_SWITCHED','TARGET_VERIFIED'})
            if phase == 'PREPARED':
                receipt = external.admit(original)
                observed = observation_value(engine.adapter.observe())
                context.update(original_observation=observed, admission_before=observed['admission'],
                               migration_baseline=receipt)
                self._stage(context, 'ADMITTED')
                phase = 'ADMITTED'
            if phase == 'ADMITTED':
                self._effect(context, high, 'disable', context['original_observation'],
                    lambda: engine._control_call('disable', high, engine._journal_path(plan.operation_id)),
                    lambda intent: external.confirm_control(False), getattr(external, 'before_action', None))
                self._stage(context, 'OLD_DRAINED')
                phase = 'OLD_DRAINED'
            if phase == 'OLD_DRAINED':
                intent = {role: context['migration_baseline']['objects'][role] for role in WRITERS}
                def stop():
                    with high.control(engine.control_lock_path):
                        return external.stop_writers(intent)
                self._effect(context, high, 'stop-writers', intent, stop, external.confirm_stopped,
                             getattr(external, 'before_action', None))
                self._stage(context, 'WRITERS_STOPPED')
                phase = 'WRITERS_STOPPED'
            if phase == 'WRITERS_STOPPED':
                external.assert_writers_stopped(context['migration_baseline'])
                intent = {'objects': {role: context['migration_baseline']['objects'][role] for role in DATA_ROLES},
                          'version_root': plan.version_root, 'source_commit': plan.source_commit,
                          'env_sha256': plan.metadata['target_env_sha256'],
                          'compose_sha256': plan.metadata['target_compose_sha256']}
                def recreate():
                    with high.control(engine.control_lock_path):
                        return external.recreate_data(plan, intent)
                data = self._effect(context, high, 'recreate-data', intent, recreate, external.confirm_data,
                                    getattr(external, 'before_action', None))
                baseline_databases = context['migration_baseline'].get('databases')
                if baseline_databases is not None and data.get('databases') != baseline_databases:
                    fail('LEGACY_DATABASE_IDENTITY_CHANGED')
                context['data_receipt'] = data
                self._stage(context, 'DATA_READY')
                phase = 'DATA_READY'
            if phase == 'DATA_READY':
                if engine.migration_resolver is None:
                    fail('LEGACY_CONFIG_RESOLVER_UNAVAILABLE')
                external.assert_data(context['data_receipt'])
                engine.migration_resolver(original, context, high)
                plan = engine._context_plan(context)
                external = self._external(plan)
                self._stage(context, 'CONFIG_RESOLVED')
                phase = 'CONFIG_RESOLVED'
            if phase == 'CONFIG_RESOLVED':
                external.assert_data(context['data_receipt'])
                receipt = external.database_gates(plan, context['data_receipt'], context['migration_baseline'])
                if not all(receipt.get(key) is True for key in ('backend_h', 'gateway_h', 'guac_auth', 'guac_schema')):
                    fail('LEGACY_DATABASE_GATES_FAILED')
                external.assert_data(context['data_receipt'])
                external.assert_writers_stopped(context['migration_baseline'])
                context['database_gate_receipt'] = receipt
                self._stage(context, 'DATABASE_GATES_PASS')
                phase = 'DATABASE_GATES_PASS'
            if phase == 'DATABASE_GATES_PASS':
                external.assert_data(context['data_receipt'])
                external.assert_writers_stopped(context['migration_baseline'])
                intent = {'previous':context['migration_baseline']['objects']['proxmox-refresh-worker'],
                    'version_root':plan.version_root,'source_commit':plan.source_commit,'project':plan.project,
                    'revision':plan.target_revision,'env_sha256':plan.metadata['target_env_sha256'],
                    'compose_sha256':plan.metadata['target_compose_sha256'],
                    'data_receipt':context['data_receipt'],'control_lock_path':str(engine.control_lock_path)}
                def stage_worker():
                    with high.control(engine.control_lock_path) as low:
                        return external.stage_worker(plan,intent,low)
                def confirm_worker(saved):
                    with high.control(engine.control_lock_path) as low:
                        return external.confirm_worker(saved,low)
                def worker_precondition():
                    with high.control(engine.control_lock_path) as low:
                        return external.validate_stage_worker(plan,intent,low)
                staged = self._effect(context,high,'stage-worker',intent,stage_worker,confirm_worker,
                                      worker_precondition)
                context['worker_staged_receipt']=staged
                self._stage(context,'WORKER_STAGED')
                phase='WORKER_STAGED'
            if phase == 'WORKER_STAGED':
                external.assert_data(context['data_receipt'])
                with high.control(engine.control_lock_path) as low:
                    external.assert_staged_worker(context['worker_staged_receipt'],low)
                if context.get('migration_effects', {}).get('start-writers', {}).get('state') in {None, 'NOT_ISSUED'}:
                    external.assert_writers_stopped(context['migration_baseline'])
                intent = {'roles': list(WRITERS), 'version_root': plan.version_root,
                          'source_commit': plan.source_commit, 'revision': plan.target_revision,
                          'env_sha256': plan.metadata['target_env_sha256'],
                          'compose_sha256': plan.metadata['target_compose_sha256']}
                def start():
                    with high.control(engine.control_lock_path):
                        return engine.adapter.up(WRITERS, root=Path(plan.version_root), project=plan.project)
                self._effect(context, high, 'start-writers', intent, start, external.confirm_writers,
                             getattr(external, 'before_action', None))
                self._stage(context, 'SERVICES_SWITCHED')
                phase = 'SERVICES_SWITCHED'
            if phase in {'SERVICES_SWITCHED', 'TARGET_VERIFIED', 'ACTIVE_SELECTED', 'FEATURES_RESTORED'}:
                engine._bind_target(context)
                plan = engine._context_plan(context)
                external = self._external(plan)
            if phase == 'SERVICES_SWITCHED':
                validation = engine.adapter.validate_deployment(plan, 'after')
                if validation.status != 'PASS' or not all(validation.fields.get(key) is True for key in
                        ('source_verified', 'images_verified', 'schema_verified', 'dependencies_verified', 'healthy')):
                    fail('LEGACY_TARGET_UNVERIFIED')
                external.assert_data(context['data_receipt'])
                with high.control(engine.control_lock_path) as low:
                    external.assert_staged_worker(context['worker_staged_receipt'],low)
                context['activation_receipt'] = dict(validation.fields)
                self._stage(context, 'TARGET_VERIFIED')
                phase = 'TARGET_VERIFIED'
            if phase == 'TARGET_VERIFIED':
                if not context['admission_before']:
                    if external.confirm_control(False) is None:
                        fail('CONTROL_OFF_STATE_CHANGED')
                    context['external_effects_confirmed'] = True
                    context['worker_final_receipt']=external.final_worker(context['worker_staged_receipt'],False)
                    engine._write_journal(context)
                    if not engine._complete_effects(context, plan):
                        return
                engine._publish_active(context, allow_retry=True)
                if not context.get('active_published'):
                    return
                self._stage(context, 'ACTIVE_SELECTED')
                phase = 'ACTIVE_SELECTED'
            if phase == 'ACTIVE_SELECTED':
                if context['admission_before']:
                    self._effect(context, high, 'enable', {'root': plan.version_root, 'source': plan.source_commit,
                        'revision': plan.target_revision},
                        lambda: engine._control_call('enable', high, engine._journal_path(plan.operation_id)),
                        lambda intent: external.confirm_control(True), getattr(external, 'before_action', None))
                elif external.confirm_control(False) is None:
                    fail('CONTROL_OFF_STATE_CHANGED')
                context['external_effects_confirmed'] = True
                context['worker_final_receipt']=external.final_worker(context['worker_staged_receipt'],
                                                                      context['admission_before'])
                self._stage(context, 'FEATURES_RESTORED')
                phase = 'FEATURES_RESTORED'
            if phase == 'FEATURES_RESTORED':
                external.assert_final_worker(context['worker_final_receipt'],context['admission_before'])
                if engine._complete_effects(context, plan):
                    engine._publish_revision(context, allow_retry=True)
        except (ReleaseError, OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
            engine._unknown(context, exc.code if isinstance(exc, ReleaseError) else 'LEGACY_MIGRATION_UNKNOWN')


class SupersessionMigration:
    """Continue one known partial migration on a separately bound target.

    The original operation is intentionally not resumed or rewritten.  This
    runner has its own journal and effect names.  Every new external action is
    issued at most once; an ISSUED/UNKNOWN effect can only be confirmed on a
    later invocation.  The class is deliberately finite and only accepts the
    state and evidence validated by ``RuntimeApplication.supersede``.
    """

    def __init__(self, engine, approval: Mapping[str, Any], old_context: Mapping[str, Any], maintenance=None):
        self.engine = engine
        self.approval = dict(approval)
        self.old_context = dict(old_context)
        self.context: dict[str, Any] | None = None
        self.maintenance = maintenance

    def _stage(self, context: dict[str, Any], phase: str) -> None:
        if phase not in SUPERSESSION_PHASES:
            fail('SUPERSESSION_PHASE_INVALID')
        context.update(supersession_phase=phase, phase=phase, status='IN_PROGRESS', detail='')
        self.engine._write_journal(context)

    def _seal_completion(self, context, high):
        from .application import _trusted_directory, _trusted_file
        from .core import file_identity as identity
        high.assert_valid()
        root = self.engine.journal_dir.parent
        directory = root / 'journal' / context['operation_id'] / 'completion'
        directory.mkdir(mode=0o700,parents=True,exist_ok=True)
        _trusted_directory(directory)
        paths = {'active':root/'active-deployment.json', 'current':root/'current-config.json',
                 'owner':root/'owner/current.json', 'env':Path(context['plan']['version_root'])/'.env',
                 'compose':Path(context['plan']['version_root'])/'docker-compose.yml'}
        refs = {}
        for name, path in paths.items():
            high.assert_valid()
            raw = read_ordinary(_trusted_file(path),private=True)
            snapshot = directory / (name+'.snapshot')
            if snapshot.exists():
                if read_ordinary(_trusted_file(snapshot),private=True) != raw:
                    fail('SUPERSESSION_COMPLETION_PUBLICATION_DRIFT')
            else:
                atomic_write(snapshot,raw,replace=False)
            refs[name] = {'path':str(snapshot), 'sha256':sha256(raw),
                          'identity':identity(snapshot.lstat())}
        context['completion_publication'] = refs
        context.update(status='COMPLETE', phase='COMPLETE', supersession_phase='COMPLETE',detail='')
        self.engine._write_journal(context)

    @staticmethod
    def _outcome(value):
        from .operations import _outcome
        return _outcome(value)

    def _effect(self, context, high, name, intent, action, confirm, before_action=None):
        effects = context.setdefault('supersession_effects', {})
        existing = effects.get(name)
        if existing is None:
            existing = {'state': 'NOT_ISSUED', 'intent': dict(intent)}
            effects[name] = existing
            self.engine._write_journal(context)
        elif existing.get('intent') != intent:
            fail('SUPERSESSION_EFFECT_IDENTITY_CHANGED')
        state = existing.get('state')
        if state == 'CONFIRMED':
            return existing.get('receipt')
        if state == 'FAILED':
            fail(existing.get('code') or 'SUPERSESSION_EFFECT_FAILED')
        if state == 'NOT_ISSUED':
            if before_action is not None:
                high.assert_valid()
                before_action()
            high.assert_valid()
            if not self._maintenance_window(self.engine._context_plan(context)):
                fail('LEGACY_WINDOW_INVALID')
            selected = getattr(self, 'maintenance', None)
            existing['maintenance_authority'] = (dict(selected['reference']) if selected else {
                'kind':'INLINE', 'approval_sha256':context.get('approval_sha256'),
                'approval_identity':context.get('approval_identity')})
            existing['state'] = 'ISSUED'
            existing['issued_at'] = datetime.now(timezone.utc).isoformat()
            self.engine._write_journal(context)
            high.assert_valid()
            try:
                outcome = self._outcome(action())
                existing['returned'] = {
                    'status': outcome.status, 'code': outcome.code,
                    'fields': dict(outcome.fields),
                }
            except Exception:
                existing['returned'] = {
                    'status': 'UNKNOWN', 'code': 'SUPERSESSION_EXTERNAL_ACTION_UNKNOWN',
                    'fields': {},
                }
            existing['returned_at'] = datetime.now(timezone.utc).isoformat()
            self.engine._write_journal(context)
        high.assert_valid()
        try:
            receipt = confirm(existing['intent'])
        except Exception:
            receipt = None
        if receipt is None:
            existing['state'] = 'UNKNOWN'
            self.engine._write_journal(context)
            fail('SUPERSESSION_EXTERNAL_EFFECT_UNKNOWN')
        existing['state'] = 'CONFIRMED'
        existing['receipt'] = receipt
        self.engine._write_journal(context)
        return receipt

    def _external(self, plan):
        adapter = self.engine.adapter
        external = getattr(adapter, 'migration_runtime', None) or MigrationRuntime(
            adapter, plan, self.engine.journal_dir.parent
        )
        external.operation_context = self.context
        external.operation_high = self.engine._held_high
        external.maintenance_window_validator = self._maintenance_window
        external.supersession_approval = self.approval
        current = self.approval.get('current', {})
        retained = self.approval.get('retained_data', {})
        views = {}
        if isinstance(retained, Mapping) and isinstance(retained.get('objects'), Mapping):
            views.update(retained['objects'])
        if isinstance(current, Mapping) and self.context.get('supersession_phase') in {'PREPARED', 'TARGET_BOUND', 'WRITERS_STOPPED'}:
            if isinstance(current.get('writers'), Mapping):
                views.update(current['writers'])
        external.current_views = views
        return external

    def _maintenance_window(self, plan) -> bool:
        selected = getattr(self, 'maintenance', None)
        value = selected['window'] if selected else self.approval.get('maintenance_window')
        if not isinstance(value, Mapping):
            value = self.approval.get('maintenance')
        if not isinstance(value, Mapping):
            return False
        try:
            opens = datetime.fromisoformat(str(value['opens_at']).replace('Z', '+00:00'))
            expires = datetime.fromisoformat(str(value['expires_at']).replace('Z', '+00:00'))
        except (KeyError, TypeError, ValueError):
            return False
        target = self.approval.get('target')
        old_plan = self.old_context.get('plan', {})
        if plan is None:
            expected = {'environment':old_plan.get('environment'), 'project':old_plan.get('project'),
                'operation_id':self.approval.get('supersession_id'),
                'source_commit':target.get('source_commit') if isinstance(target, Mapping) else None,
                'version_root':target.get('version_root') if isinstance(target, Mapping) else None}
        else:
            expected = {key:getattr(plan,key,None) for key in
                ('environment','project','operation_id','source_commit','version_root')}
        return (
            value.get('status') == 'APPROVED'
            and value.get('contract') == 'GOV04'
            and value.get('exclusive') is True
            and value.get('environment') == self.approval.get('environment') == expected['environment']
            and value.get('project') == self.approval.get('project') == expected['project']
            and value.get('operation_id') == self.approval.get('supersession_id') == expected['operation_id']
            and isinstance(target, Mapping)
            and value.get('target_source_commit') == target.get('source_commit') == expected['source_commit']
            and value.get('target_version_root') == target.get('version_root') == expected['version_root']
            and opens.tzinfo is not None and expires.tzinfo is not None
            and opens <= datetime.now(timezone.utc) < expires
        )

    def _startup_boundary(self, external) -> None:
        boundary = self.approval.get('startup_boundary')
        if not isinstance(boundary, Mapping):
            fail('SUPERSESSION_STARTUP_BOUNDARY_MISSING')
        conditions = boundary.get('current_conditions', boundary.get('conditions'))
        if not isinstance(conditions, Mapping):
            fail('SUPERSESSION_CURRENT_CONDITIONS_MISSING')
        required = {
            'active_business': False,
            'unfinished_transactions': 0,
            'sync_running': 0,
            'revoke_inflight': 0,
            'undelivered_outbox': 0,
            'pve_off': True,
        }
        for key, expected in required.items():
            if conditions.get(key) is not expected:
                fail('SUPERSESSION_CURRENT_CONDITIONS_INVALID')
        failures = boundary.get('roles')
        if not isinstance(failures, Mapping) or set(failures) != set(D122_STARTUP_FAILURE_ROLES):
            fail('SUPERSESSION_STARTUP_FAILURE_SET_INVALID')
        current_writers = self.approval.get('current', {}).get('writers', {})
        for role in D122_STARTUP_FAILURE_ROLES:
            item = failures.get(role)
            old = current_writers.get(role) if isinstance(current_writers, Mapping) else None
            if not isinstance(item, Mapping) or not isinstance(old, Mapping):
                fail('SUPERSESSION_STARTUP_FAILURE_INVALID')
            if (
                item.get('code') != 'LAYOUT_PARENT_INVALID'
                or item.get('before_service') is not True
                or item.get('old_image_id') != old.get('image_id')
                or item.get('old_source_commit') != old.get('source_commit')
                or item.get('before_state') != (self.approval.get('current', {}).get('writer_states', {}).get(role))
                or not re.fullmatch(r'[0-9a-f]{64}', str(item.get('script_sha256', '')))
                or not re.fullmatch(r'[0-9a-f]{64}', str(item.get('log_sha256', '')))
                or not isinstance(item.get('log_identity'), Mapping)
            ):
                fail('SUPERSESSION_STARTUP_FAILURE_INVALID')
        # The live reader proves the bounded stopped state and exact current
        # object identities when a production adapter is in use.  Synthetic
        # adapters may provide the same check through the approval facts.
        current_objects = boundary.get('current_objects')
        if not isinstance(current_objects, Mapping):
            fail('SUPERSESSION_CURRENT_OBJECTS_MISSING')
        for role in D122_STARTUP_FAILURE_ROLES:
            expected = current_objects.get(role)
            if not isinstance(expected, Mapping):
                fail('SUPERSESSION_CURRENT_OBJECT_INVALID')
            try:
                row = external._service(role)
                if container_identity(row) != expected:
                    fail('SUPERSESSION_CURRENT_OBJECT_INVALID')
            except (ReleaseError, OSError, ValueError, TypeError, KeyError):
                fail('SUPERSESSION_CURRENT_OBJECT_INVALID')

    def _retained_data(self, external, context) -> None:
        data = context.get('data_receipt')
        retained = self.approval.get('retained_data')
        if not isinstance(data, Mapping) or not isinstance(retained, Mapping):
            fail('SUPERSESSION_DATA_RECEIPT_MISSING')
        if retained.get('receipt_sha256') != sha256(canonical_bytes(data)):
            fail('SUPERSESSION_DATA_RECEIPT_INVALID')
        if retained.get('objects') != data.get('objects'):
            fail('SUPERSESSION_DATA_OBJECT_BINDING_INVALID')
        dependencies = retained.get('dependencies')
        if not isinstance(dependencies, Mapping) or set(dependencies) != set(DATA_ROLES):
            fail('SUPERSESSION_DATA_DEPENDENCY_SET_INVALID')
        for role in DATA_ROLES:
            dependency = dependencies.get(role)
            actual = data.get('objects', {}).get(role)
            if not isinstance(dependency, Mapping) or not isinstance(actual, Mapping):
                fail('SUPERSESSION_DATA_DEPENDENCY_INVALID')
            for key in ('image_id', 'config_sha256', 'mounts', 'networks'):
                if dependency.get(key) != actual.get(key):
                    fail('SUPERSESSION_DATA_DEPENDENCY_INVALID')
            if dependency.get('source_commit') != actual.get('source_commit'):
                fail('SUPERSESSION_DATA_DEPENDENCY_INVALID')
        external.assert_data(data)
        external.validate_retained_data_compatibility(retained, data)

    def _replace_writers(self, context, high, external, plan):
        current = self.approval.get('current')
        if not isinstance(current, Mapping):
            fail('SUPERSESSION_CURRENT_OBJECTS_MISSING')
        intent = {
            'objects': current.get('writers'),
            'states': context['writers_stopped_receipt']['states'],
            'stop_receipt_sha256': sha256(canonical_bytes(context['writers_stopped_receipt'])),
            'startup_failure_roles': list(D122_STARTUP_FAILURE_ROLES),
            'version_root': plan.version_root,
            'source_commit': plan.source_commit,
            'revision': plan.target_revision,
            'env_sha256': plan.metadata['target_env_sha256'],
            'compose_sha256': plan.metadata['target_compose_sha256'],
        }
        def before():
            external.assert_partial_writers_stopped(context['writers_stopped_receipt'])
        def action():
            with high.control(self.engine.control_lock_path):
                return external.replace_partial_writers(plan, intent)
        def confirm(_intent):
            fresh = self._external(plan)
            retained = self.approval.get('retained_data', {})
            fresh.current_views = dict(retained.get('objects', {})) if isinstance(retained, Mapping) else {}
            return fresh.confirm_replaced_writers(_intent)
        receipt = self._effect(
            context, high, 'supersession-replace-writers', intent,
            action, confirm, before,
        )
        context['writers_replaced_receipt'] = receipt

    def _stop_writers(self, context, high, external, plan):
        current = self.approval.get('current')
        if not isinstance(current, Mapping):
            fail('SUPERSESSION_CURRENT_OBJECTS_MISSING')
        intent = {
            'objects': current.get('writers'),
            'states': current.get('writer_states'),
            'version_root': plan.version_root,
            'source_commit': plan.source_commit,
        }
        def before():
            self._startup_boundary(external)
            external.validate_partial_writers(intent)
            external.validate_startup_failure_evidence(self.approval['startup_boundary'], require_stopped=False)
            if external.supersession_current_conditions() is None:
                fail('SUPERSESSION_CURRENT_CONDITIONS_INVALID')
        def action():
            with high.control(self.engine.control_lock_path):
                return external.stop_partial_writers(intent)
        def confirm(_intent):
            effect = context.get('supersession_effects', {}).get('supersession-stop-current-writers', {})
            return external.confirm_partial_writers_stopped(_intent, effect)
        receipt = self._effect(
            context, high, 'supersession-stop-current-writers', intent,
            action, confirm, before,
        )
        context['writers_stopped_receipt'] = receipt
        context['startup_failure_receipt'] = external.validate_startup_failure_evidence(
            self.approval['startup_boundary']
        )
        self.engine._write_journal(context)

    def _stage_worker(self, context, high, external, plan):
        current = self.approval.get('current', {})
        previous = current.get('worker') if isinstance(current, Mapping) else None
        if previous is None:
            previous = context.get('worker_staged_receipt', {}).get('object')
        if not isinstance(previous, Mapping):
            fail('SUPERSESSION_WORKER_OBJECT_MISSING')
        intent = {
            'previous': previous,
            'version_root': plan.version_root,
            'source_commit': plan.source_commit,
            'project': plan.project,
            'revision': plan.target_revision,
            'env_sha256': plan.metadata['target_env_sha256'],
            'compose_sha256': plan.metadata['target_compose_sha256'],
            'data_receipt': context['data_receipt'],
            'control_lock_path': str(self.engine.control_lock_path),
        }
        def before():
            with high.control(self.engine.control_lock_path) as low:
                external.validate_stage_worker(plan, intent, low)
        def action():
            with high.control(self.engine.control_lock_path) as low:
                return external.stage_worker(plan, intent, low)
        def confirm(_intent):
            with high.control(self.engine.control_lock_path) as low:
                return external.confirm_worker(_intent, low)
        receipt = self._effect(context, high, 'supersession-stage-worker', intent,
                               action, confirm, before)
        context['worker_staged_receipt'] = receipt

    def _start_writers(self, context, high, external, plan):
        intent = {
            'roles': list(WRITERS), 'version_root': plan.version_root,
            'source_commit': plan.source_commit, 'revision': plan.target_revision,
            'env_sha256': plan.metadata['target_env_sha256'],
            'compose_sha256': plan.metadata['target_compose_sha256'],
        }
        def before():
            external.assert_replaced_writers(context['writers_replaced_receipt'])
        def action():
            with high.control(self.engine.control_lock_path):
                return self.engine.adapter.up(WRITERS, root=Path(plan.version_root), project=plan.project)
        self._effect(context, high, 'supersession-start-writers', intent, action,
                     external.confirm_writers, before)

    def run(self, context: dict[str, Any], high) -> None:
        self.context = context
        engine = self.engine
        try:
            plan = engine._context_plan(context)
            engine._bind_target(context)
            phase = context.get('supersession_phase', 'PREPARED')
            if phase == 'PREPARED':
                external = self._external(plan)
                self._retained_data(external, context)
                self._startup_boundary(external)
                self._stage(context, 'TARGET_BOUND')
                phase = 'TARGET_BOUND'
            external = self._external(plan)
            if phase == 'TARGET_BOUND':
                self._retained_data(external, context)
                self._stop_writers(context, high, external, plan)
                self._stage(context, 'WRITERS_STOPPED')
                phase = 'WRITERS_STOPPED'
            if phase == 'WRITERS_STOPPED':
                self._retained_data(external, context)
                self._replace_writers(context, high, external, plan)
                self._stage(context, 'WRITERS_REPLACED')
                external = self._external(plan)
                phase = 'WRITERS_REPLACED'
            if phase == 'WRITERS_REPLACED':
                self._retained_data(external, context)
                external.assert_replaced_writers(context['writers_replaced_receipt'])
                gates = external.database_gates(
                    plan, context['data_receipt'],
                    self.old_context.get('migration_baseline', {}),
                )
                if not all(gates.get(key) is True for key in
                           ('backend_h', 'gateway_h', 'guac_auth', 'guac_schema')):
                    fail('SUPERSESSION_DATABASE_GATES_FAILED')
                context['database_gate_receipt'] = gates
                self._stage_worker(context, high, external, plan)
                self._stage(context, 'WORKER_STAGED')
                phase = 'WORKER_STAGED'
            if phase == 'WORKER_STAGED':
                self._retained_data(external, context)
                with high.control(engine.control_lock_path) as low:
                    external.assert_staged_worker(context['worker_staged_receipt'], low)
                self._start_writers(context, high, external, plan)
                self._stage(context, 'SERVICES_SWITCHED')
                phase = 'SERVICES_SWITCHED'
            if phase == 'SERVICES_SWITCHED':
                engine._bind_target(context)
                plan = engine._context_plan(context)
                external = self._external(plan)
                validation = self._outcome(engine.adapter.validate_deployment(plan, 'after'))
                context['target_validation'] = {'status':validation.status, 'code':validation.code,
                                                'fields':dict(validation.fields)}
                engine._write_journal(context)
                if validation.status != 'PASS' or not all(
                    validation.fields.get(key) is True for key in
                    ('source_verified', 'images_verified', 'schema_verified', 'dependencies_verified', 'healthy')
                ):
                    fail(validation.code or 'SUPERSESSION_TARGET_UNVERIFIED')
                self._retained_data(external, context)
                with high.control(engine.control_lock_path) as low:
                    external.assert_staged_worker(context['worker_staged_receipt'], low)
                context['activation_receipt'] = dict(validation.fields)
                self._stage(context, 'TARGET_VERIFIED')
                phase = 'TARGET_VERIFIED'
            if phase == 'TARGET_VERIFIED':
                admission_before = context.get('admission_before')
                if type(admission_before) is not bool:
                    fail('SUPERSESSION_ADMISSION_INVALID')
                if admission_before:
                    intent = {'version_root': plan.version_root, 'source_commit': plan.source_commit,
                              'revision': plan.target_revision}
                    self._effect(
                        context, high, 'supersession-enable', intent,
                        lambda: engine._control_call('enable', high, engine._journal_path(plan.operation_id)),
                        lambda _intent: external.confirm_control(True),
                        external.before_action,
                    )
                elif external.confirm_control(False) is None:
                    fail('SUPERSESSION_CONTROL_OFF_STATE_CHANGED')
                context['external_effects_confirmed'] = True
                context['worker_final_receipt'] = external.final_worker(
                    context['worker_staged_receipt'], admission_before
                )
                engine._write_journal(context)
                if not engine._complete_effects(context, plan):
                    return
                engine._publish_active(context, allow_retry=True)
                if not context.get('active_published'):
                    return
                self._stage(context, 'ACTIVE_SELECTED')
                phase = 'ACTIVE_SELECTED'
            if phase == 'ACTIVE_SELECTED':
                external = self._external(plan)
                external.assert_final_worker(context['worker_final_receipt'], context['admission_before'])
                if engine._complete_effects(context, plan):
                    engine._publish_revision(context, allow_retry=True)
                    if context.get('revision_published'):
                        self._seal_completion(context, high)
        except (ReleaseError, OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
            code = exc.code if isinstance(exc, ReleaseError) else 'SUPERSESSION_UNKNOWN'
            context['status'] = 'UNKNOWN' if code.endswith('UNKNOWN') or 'EXTERNAL' in code else 'FAILED'
            context['phase'] = 'UNKNOWN' if context['status'] == 'UNKNOWN' else 'FAILED'
            context['detail'] = code
            engine._write_journal(context)


class MigrationRuntime:
    """Concrete Docker and original H/mysql consumers for the finite stages."""
    def __init__(self, adapter, plan, registry):
        self.adapter, self.plan, self.registry = adapter, plan, registry
        # D-122 supplies a separately approved target maintenance window while
        # the immutable legacy window remains bound to the original operation.
        # The default path below is unchanged for ordinary migrations.
        self.maintenance_window_validator = None
        self.current_views = {}
        self.reader = LegacyRuntimeReader.__new__(LegacyRuntimeReader)
        self.reader.env = adapter._env()
        self.root = Path(plan.version_root)
        self.values = parse_env(read_ordinary(self.root / '.env', private=True).decode('utf-8'))
        self._rendered = None

    def rendered(self):
        if self._rendered is None:
            from .config import SubprocessComposeRenderer
            self._rendered = SubprocessComposeRenderer(command_path=self.adapter.host_path).render_json(
                read_ordinary(self.root / 'docker-compose.yml', private=True).decode('utf-8'),
                self.values, project_directory=str(self.root))
        return self._rendered

    def before_action(self):
        validator = getattr(self, 'maintenance_window_validator', None)
        if callable(validator):
            if validator(self.plan) is not True:
                fail('LEGACY_WINDOW_INVALID')
            return
        plan = self.plan
        window = read_private_json(self.registry / 'legacy-maintenance-window.json')
        validate_window(window, environment=plan.environment, operation_id=plan.operation_id,
                        project=plan.project, root=plan.metadata['previous_version_root'])
        if window.get('target_source_commit') != plan.source_commit or window.get('target_version_root') != plan.version_root:
            fail('LEGACY_WINDOW_INVALID')

    def admit(self, plan):
        from .material import verify_release
        verify_release(self.root, expected_source=plan.source_commit)
        if (sha256(read_ordinary(self.root / '.env', private=True)) != plan.metadata['target_env_sha256']
                or sha256(read_ordinary(self.root / 'docker-compose.yml', private=True)) != plan.metadata['target_compose_sha256']):
            fail('DEPLOY_PLAN_STALE')
        assert_registration_ready(self.registry)
        record = read_private_json(self.registry / 'legacy-acceptance.json')
        if record.get('status') != 'ACCEPTED' or record.get('source_commit') != LEGACY_SOURCE:
            fail('LEGACY_SOURCE_UNACCEPTED')
        window = read_private_json(self.registry / 'legacy-maintenance-window.json')
        validate_window(window, environment=plan.environment, operation_id=plan.operation_id,
                        project=plan.project, root=plan.metadata['previous_version_root'])
        if window.get('target_source_commit') != plan.source_commit or window.get('target_version_root') != plan.version_root:
            fail('LEGACY_WINDOW_INVALID')
        registration = read_private_json(self.registry / 'journal' / (record['operation_id'] + '.json'))
        payload = read_private_json(Path(registration['input_path']))
        layout, digest = verify_legacy_source(Path(record['version_root']) / 'deploy/p2-003',
                                            generated_compose=accepted_generated_compose(self.registry, record))
        if digest != record['manifest_sha256']:
            fail('LEGACY_MANIFEST_HASH_MISMATCH')
        sample = LegacyRuntimeReader(payload, layout,
            approval_root=self.registry.parent/'actual-approvals'/plan.environment,
            _registration=_CommittedRegistrationApproval(self.registry,plan)).sample(payload, layout)
        accepted_bindings=validate_secret_file_bindings(record.get('sample',{}).get('secret_file_bindings'))
        if (validate_secret_file_bindings(sample.get('secret_file_bindings'))!=accepted_bindings
                or sample['guac_schema_sha256'] != record['guac_schema_sha256']
                or sample['objects'] != record['sample']['objects']
                or sample['role_values'] != record['sample']['role_values']):
            fail('LEGACY_BASELINE_CHANGED')
        # Configured target roles, physical existing resources and loaded image
        # identity are checked now. H is deliberately deferred until data ready.
        rendered = self.rendered()
        for name, volume in rendered.get('volumes', {}).items():
            result = json.loads(self.reader.run(['docker', 'volume', 'inspect', volume['name']]))
            if len(result) != 1 or result[0]['Name'] != volume['name']:
                fail('LEGACY_PHYSICAL_RESOURCE_INVALID')
        for network in rendered.get('networks', {}).values():
            result = json.loads(self.reader.run(['docker', 'network', 'inspect', network['name']]))
            if len(result) != 1 or result[0]['Name'] != network['name']:
                fail('LEGACY_PHYSICAL_RESOURCE_INVALID')
        from .config import validate_rendered_runtime_secrets
        validate_rendered_runtime_secrets(rendered)
        manifest = json.loads(read_ordinary(self.root / 'offline-images/MANIFEST.json'))
        for item in manifest:
            image = json.loads(self.reader.run(['docker', 'image', 'inspect', item['image']]))[0]
            if image['Id'] != item['image_id']:
                fail('LEGACY_TARGET_IMAGE_INVALID')
        # DB existence is proven by read-only original clients, with no schema
        # initializer, migration job or privilege mutation.
        sample['databases'] = {role: self._database_identity(role, sample['objects'][role]['id'])
                               for role in ('app-mysql', 'gateway-db')}
        return sample

    def _row(self, cid):
        if not re.fullmatch(r'[0-9a-f]{64}', cid):
            fail('LEGACY_OBJECT_IDENTITY_INVALID')
        rows = json.loads(self.reader.run(['docker', 'inspect', cid]))
        if len(rows) != 1 or rows[0].get('Id') != cid:
            fail('LEGACY_OBJECT_IDENTITY_INVALID')
        return bind_physical_networks(self.reader,rows[0])

    def _service(self, role):
        views = getattr(self, 'current_views', {})
        current = views.get(role) if isinstance(views, Mapping) else None
        if isinstance(current, Mapping):
            ids = self.reader.run(['docker', 'ps', '-aq', '--no-trunc', '--filter',
                'label=com.docker.compose.project=' + self.plan.project, '--filter',
                'label=com.docker.compose.service=' + role]).decode('ascii').splitlines()
            if ids != [current.get('id')]:
                fail('SUPERSESSION_CURRENT_OBJECT_INVALID')
            row = self._row(current.get('id'))
            if container_identity(row) != current:
                fail('SUPERSESSION_CURRENT_OBJECT_INVALID')
            return row
        raw = self.reader.run(['docker', 'ps', '-aq', '--no-trunc', '--filter',
            'label=com.docker.compose.project=' + self.plan.project, '--filter',
            'label=com.docker.compose.service=' + role]).decode('ascii').splitlines()
        if len(raw) != 1 or not re.fullmatch(r'[0-9a-f]{64}', raw[0]):
            fail('LEGACY_OBJECT_IDENTITY_INVALID')
        row = self._row(raw[0])
        service = self.rendered()['services'][role]
        image = json.loads(self.reader.run(['docker', 'image', 'inspect', service['image']]))[0]
        expected={item['image']:item['image_id'] for item in
                  json.loads(read_ordinary(self.root/'offline-images/MANIFEST.json'))}
        if image['Id']!=expected.get(service['image']):
            fail('LEGACY_TARGET_IMAGE_INVALID')
        validate_container(row, role=role, project=self.plan.project, service=service,
                           rendered=self.rendered(), image=image, cid=raw[0])
        labels = row['Config']['Labels']
        if (labels.get('com.docker.compose.project.working_dir') != str(self.root)
                or labels.get('com.docker.compose.project.config_files') != str(self.root / 'docker-compose.yml')):
            fail('LEGACY_CREATION_SOURCE_INVALID')
        return row

    def confirm_control(self, enabled):
        try:
            observed = observation_value(self.adapter.observe())
        except ReleaseError:
            return None
        if observed['db_enabled'] is not enabled or observed['admission'] is not enabled:
            return None
        observed.update(env_identity=file_identity(self.root / '.env'),
                        env_sha256=sha256(read_ordinary(self.root / '.env', private=True)))
        return observed

    def config_worker_snapshot(self, low):
        """Bind the drained object before publishing an OFF configuration."""
        self._require_low(low)
        ids = self._worker_ids()
        if len(ids) != 1:
            fail('CONFIG_WORKER_STAGE_IDENTITY_INVALID')
        row = self._row(ids[0])
        if not stopped_state(row):
            fail('CONFIG_WORKER_NOT_STOPPED')
        service = dict(self.rendered()['services']['proxmox-refresh-worker'])
        value = dict(entry.split('=', 1) for entry in row['Config']['Env']).get(CONTROLLED_CAPABILITY_KEY)
        if value not in {'true', 'false'}:
            fail('CONFIG_WORKER_STAGE_IDENTITY_INVALID')
        service['environment'] = {**service.get('environment', {}), CONTROLLED_CAPABILITY_KEY: value}
        image = json.loads(self.reader.run(['docker', 'image', 'inspect', service['image']]))[0]
        expected = {item['image']: item['image_id'] for item in json.loads(read_ordinary(self.root/'offline-images/MANIFEST.json'))}
        labels = row['Config']['Labels']
        if (image['Id'] != expected.get(service['image'])
                or labels.get('org.opencontainers.image.revision') != self.plan.source_commit
                or labels.get('com.docker.compose.project.working_dir') != str(self.root)
                or labels.get('com.docker.compose.project.config_files') != str(self.root/'docker-compose.yml')
                or row['State'].get('OOMKilled') is not False):
            fail('CONFIG_WORKER_STAGE_IDENTITY_INVALID')
        validate_container(row, role='proxmox-refresh-worker', project=self.plan.project,
            service=service, rendered=self.rendered(), image=image, cid=ids[0])
        result = {'object': container_identity(row),
                  'extra_hosts': row.get('HostConfig', {}).get('ExtraHosts') or []}
        low.assert_valid()
        return result

    def stage_config_worker(self, intent, low):
        """Replace just the bound OFF worker, without starting it."""
        self._require_low(low)
        from .owner import ActionOutcome
        if (self.plan.kind != 'config' or 'proxmox-refresh-worker' not in self.plan.services
                or (self.plan.metadata.get('base_pve_host_mapping') is None
                    and self.plan.metadata.get('target_pve_host_mapping') is None)):
            fail('CONFIG_WORKER_STAGE_SCOPE_INVALID')
        previous = intent['object']
        if self._worker_ids() != [previous['id']]:
            fail('CONFIG_WORKER_STAGE_IDENTITY_INVALID')
        row = self._row(previous['id'])
        if (container_identity(row) != previous or not stopped_state(row)
                or (row.get('HostConfig', {}).get('ExtraHosts') or []) != intent['extra_hosts']):
            fail('CONFIG_WORKER_STAGE_IDENTITY_INVALID')
        gate = Path('/var/lib/remote-ops/proxmox-refresh-control/inflight.json')
        from .application import _trusted_directory
        for parent in (gate.parent.parent, gate.parent):
            _trusted_directory(parent)
        if os.path.lexists(gate):
            fail('CONFIG_WORKER_STAGE_INFLIGHT')
        api = self._service('api')
        # The original bounded drain function rolls back its read transaction.
        # No native mutation proof or control operation is fabricated.
        code = ('from app.cli import _control_session_factory\n'
                'from app.proxmox.control import drain_snapshot\n'
                'import sys\nengine,sessions=_control_session_factory()\n'
                'try:\n with sessions() as s:\n'
                '  print("\\t".join(drain_snapshot(s,worker_container_id=sys.argv[1],worker_env_state="STOPPED")))\n'
                'finally:\n engine.dispose()\n')
        raw = self.reader.run(['docker', 'exec', api['Id'], '/usr/local/bin/remote-ops-runtime-env',
            'python', '-c', code, previous['id']], timeout=30)
        if raw.strip() != b'CONFIRMED_FALSE\tCONFIRMED' or os.path.lexists(gate):
            fail('CONFIG_WORKER_STAGE_DRAIN_UNKNOWN')
        low.assert_valid()
        self.reader.run(['docker', 'compose', '--project-name', self.plan.project,
            '--project-directory', str(self.root), '--env-file', str(self.root/'.env'),
            '-f', str(self.root/'docker-compose.yml'), 'up', '--no-start', '--force-recreate',
            '--no-deps', '--no-build', '--pull', 'never', 'proxmox-refresh-worker'], timeout=120)
        low.assert_valid()
        current = self._service('proxmox-refresh-worker')
        receipt = self._worker_receipt(current, created=True)
        if (receipt['object']['mounts'] != previous['mounts']
                or receipt['object']['networks'] != previous['networks']):
            fail('CONFIG_WORKER_STAGE_BINDINGS_CHANGED')
        if current['Id'] == previous['id'] or self.reader.run([
                'docker', 'ps', '-aq', '--no-trunc', '--filter', 'id='+previous['id']]).strip():
            fail('CONFIG_WORKER_STAGE_IDENTITY_INVALID')
        return ActionOutcome('PASS', 'CONFIG_WORKER_STAGED_STOPPED', fields={'worker_receipt': receipt})

    def stop_writers(self, intent):
        from .owner import ActionOutcome
        for role, identity in intent.items():
            row = self._row(identity['id'])
            if container_identity(row) != identity:
                fail('LEGACY_EFFECT_IDENTITY_CHANGED')
        self.reader.run(['docker', 'stop', '--time', '60', *[intent[role]['id'] for role in WRITERS]], timeout=480)
        return ActionOutcome('PASS', 'LEGACY_WRITERS_STOPPED')

    def confirm_stopped(self, intent):
        receipts = {}
        unknown = False
        for role, identity in intent.items():
            try:
                row = self._row(identity['id'])
                if container_identity(row) != identity or not stopped_state(row):
                    unknown = True
                    continue
                exit_code = row['State'].get('ExitCode')
                if exit_code != 0:
                    if role == 'guacamole' and exit_code == 143:
                        terminated = self._guacamole_sigterm_receipt(identity, row, intent)
                        if terminated is None:
                            unknown = True
                            continue
                        receipts[role] = terminated
                        continue
                    conditional=self._conditional_stop_receipt(role,identity,row,intent)
                    if conditional is None:
                        unknown = True
                        continue
                    receipts[role]=conditional
                    continue
                receipts[role] = {'id': identity['id'], 'exit_code': exit_code, 'normal_exit': True}
            except (ReleaseError, ValueError, KeyError, TypeError):
                unknown = True
        return None if unknown else receipts

    def _guacamole_events(self, cid, issued, returned):
        """One exact Docker events read; cap the pipe before parsing or storage."""
        limit = 256 * 1024
        process = subprocess.Popen(['docker','events','--since',issued,'--until',returned,
            '--filter','type=container','--filter','container='+cid,'--format','{{json .}}'],
            env=self.reader.env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
        output = []
        def read():
            try:
                output.append(process.stdout.read(limit + 1))
                if len(output[0]) > limit:process.kill()
            except (OSError,ValueError):output.append(None)
        reader = threading.Thread(target=read,daemon=True)
        reader.start()
        try:
            code = process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
            code = -1
        finally:
            reader.join(timeout=5)
            if not reader.is_alive():process.stdout.close()
        if reader.is_alive() or code != 0 or len(output) != 1 or output[0] is None or len(output[0]) > limit:
            return None
        return output[0]

    def _guacamole_sigterm_receipt(self, identity, row, intent):
        """Expected SIGTERM is distinct from exit0 and DEF-014 forced stops."""
        def nanos(value):
            match=re.fullmatch(r'(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?(Z|[+-]\d\d:\d\d)',value)
            if match is None:raise ValueError
            stamp=datetime.fromisoformat(match[1]+match[3].replace('Z','+00:00'))
            return int(stamp.timestamp())*10**9+int((match[2] or '').ljust(9,'0'))
        try:
            context=self.operation_context
            effect=context['migration_effects']['stop-writers']
            state=row['State']
            if (context['operation_id'] != self.plan.operation_id or effect['intent'] != intent
                    or effect['state'] not in {'ISSUED','UNKNOWN'}
                    or effect['returned'] != {'status':'PASS','code':'LEGACY_WRITERS_STOPPED'}
                    or state['Status'] != 'exited' or state['OOMKilled'] is not False
                    or identity['service'] != 'guacamole'):
                return None
            issued=nanos(effect['issued_at']);returned=nanos(effect['returned_at']);finished=nanos(state['FinishedAt'])
            now=datetime.now(timezone.utc)
            if not issued <= finished <= returned <= nanos(now.isoformat()):return None
            self.before_action()
            binding=self._guac_proof_binding(identity,row,intent)
            raw,origin,adoption,persisted=self._guac_proof_bytes(binding)
            if raw is None or len(raw)>256*1024:return None
            lines=raw.splitlines()
            if not 1 <= len(lines) <= 128:return None
            events=[json.loads(line) for line in lines]
            kills=[];dies=[];stops=[]
            for event in events:
                if (not isinstance(event,Mapping) or event.get('Type') != 'container'
                        or event.get('Actor',{}).get('ID') != identity['id']
                        or ('id' in event and event['id'] != identity['id'])
                        or type(event.get('timeNano')) is not int or type(event.get('time')) is not int
                        or event['time'] != event['timeNano']//10**9
                        or not issued <= event['timeNano'] <= returned):return None
                action=event.get('Action');attributes=event['Actor']['Attributes']
                if action == 'kill':
                    if attributes.get('signal') != '15':return None
                    kills.append(event)
                elif action == 'die':
                    if attributes.get('exitCode') != '143':return None
                    dies.append(event)
                elif action == 'stop':stops.append(event)
                else:return None
            if len(kills) != 1 or len(dies) != 1 or len(stops) > 1:return None
            signal_time=kills[0]['timeNano'];die_time=dies[0]['timeNano']
            if not signal_time <= finished <= die_time <= returned:return None
            fresh=self._row(identity['id'])
            if (container_identity(fresh) != identity or not stopped_state(fresh)
                    or fresh['State'].get('Status') != 'exited' or fresh['State'].get('ExitCode') != 143
                    or fresh['State'].get('OOMKilled') is not False
                    or nanos(fresh['State']['FinishedAt']) != finished):return None
            if not persisted:
                self._publish_guac_proof(binding,raw,origin,adoption)
            return {'id':identity['id'],'exit_code':143,'signal':15,'type':'SIGTERM_EXIT_CONFIRMED',
                'termination':'SIGTERM_EXIT_CONFIRMED','normal_exit':False,'expected_sigterm':True,
                'issued_at':effect['issued_at'],'returned_at':effect['returned_at'],
                'finished_at':state['FinishedAt'],'signal_time_ns':signal_time,'die_time_ns':die_time,
                'events_sha256':sha256(raw),'events_raw':raw.decode('utf-8'),
                'events_source':origin,'persistent_proof':str(self._guac_proof_paths()[1])}
        except (ReleaseError,AttributeError,KeyError,TypeError,ValueError,OSError,subprocess.SubprocessError):
            return None

    def _guac_proof_paths(self):
        operation_uuid(self.plan.operation_id)
        directory=self.registry/'journal'/self.plan.operation_id/'stop-proofs'
        return directory/'guacamole.events.raw',directory/'guacamole.json'

    def _guac_proof_binding(self, identity, row, intent):
        """Bind history to the real parent journal, never to a caller boolean."""
        from .application import _trusted_directory,_trusted_file
        from .locks import HeldLock
        context=self.operation_context;high=self.operation_high
        if (os.name=='posix' and not isinstance(high,HeldLock)
                or high.kind!='high' or not high.active
                or str(high.path)!=context['high_lock_path']):
            fail('GUAC_STOP_PROOF_PARENT_INVALID')
        high.assert_valid()
        _trusted_directory(self.registry)
        path=_trusted_file(self.registry/'journal'/(self.plan.operation_id+'.json'))
        journal=read_private_json(path)
        effect=context['migration_effects']['stop-writers']
        if (journal['operation_id']!=context['operation_id'] or journal['plan']!=context['plan']
                or journal['migration_effects']['stop-writers']!=effect):
            fail('GUAC_STOP_PROOF_JOURNAL_DRIFT')
        return {'operation_id':self.plan.operation_id,'plan_sha256':sha256(canonical_bytes(context['plan'])),
            'target_source_commit':self.plan.source_commit,'target_version_root':self.plan.version_root,
            'stop_intent_sha256':sha256(canonical_bytes(intent)),'native_return':effect['returned'],
            'issued_at':effect['issued_at'],'returned_at':effect['returned_at'],
            'old_object':identity,'finished_at':row['State']['FinishedAt']}

    @staticmethod
    def _guac_file_ref(path):
        from .core import file_identity as fd_identity
        raw=read_ordinary(path,private=True)
        return {'path':str(path),'sha256':sha256(raw),'bytes':len(raw),
                'identity':fd_identity(path.lstat())}

    @staticmethod
    def _guac_read_ref(ref, *, legacy_identity=False, private=True):
        from .application import _trusted_file
        from .core import file_identity as fd_identity
        path=_trusted_file(Path(ref['path']))
        if legacy_identity:
            if file_identity(path)!=ref['identity']:fail('GUAC_STOP_PROOF_FILE_DRIFT')
            raw=read_ordinary(path,private=private)
            if file_identity(path)!=ref['identity']:fail('GUAC_STOP_PROOF_FILE_DRIFT')
        else:
            raw=read_ordinary(path,private=private,expected_identity=ref['identity'])
            if fd_identity(path.lstat())!=ref['identity']:fail('GUAC_STOP_PROOF_FILE_DRIFT')
        if sha256(raw)!=ref['sha256'] or 'bytes' in ref and len(raw)!=ref['bytes']:
            fail('GUAC_STOP_PROOF_FILE_DRIFT')
        return raw

    def _guac_proof_bytes(self,binding):
        from .application import _trusted_file
        raw_path,metadata_path=self._guac_proof_paths()
        if os.path.lexists(metadata_path):
            record=read_private_json(_trusted_file(metadata_path))
            if (record['schema_version']!=1 or record['binding']!=binding
                    or record['raw']['path']!=str(raw_path)
                    or record['events_source'] not in {'COLLECTED_DOCKER_EVENTS','ADOPTED_SAVED_DOCKER_EVENTS'}):
                fail('GUAC_STOP_PROOF_BINDING_INVALID')
            collected=datetime.fromisoformat(record['collected_at'])
            if not datetime.fromisoformat(binding['returned_at'])<=collected<=datetime.now(timezone.utc):
                fail('GUAC_STOP_PROOF_TIME_INVALID')
            raw=self._guac_read_ref(record['raw'])
            if record['events_source']=='ADOPTED_SAVED_DOCKER_EVENTS':
                self._guac_read_ref(record['adoption'])
                adopted,_=self._adopt_guac_events(binding)
                if adopted!=raw:fail('GUAC_STOP_PROOF_ADOPTION_DRIFT')
            elif record['adoption'] is not None:fail('GUAC_STOP_PROOF_BINDING_INVALID')
            return raw,record['events_source'],record['adoption'],True
        if os.path.lexists(raw_path):fail('GUAC_STOP_PROOF_PARTIAL')
        adoption_path=self.registry/'journal'/self.plan.operation_id/'saved-guac-event-adoption.json'
        if os.path.lexists(adoption_path):
            raw,ref=self._adopt_guac_events(binding)
            return raw,'ADOPTED_SAVED_DOCKER_EVENTS',ref,False
        raw=self._guacamole_events(binding['old_object']['id'],binding['issued_at'],binding['returned_at'])
        return raw,'COLLECTED_DOCKER_EVENTS',None,False

    def _publish_guac_proof(self,binding,raw,origin,adoption):
        from .application import _trusted_directory
        raw_path,metadata_path=self._guac_proof_paths()
        self.operation_high.assert_valid()
        parent=raw_path.parent
        _trusted_directory(parent.parent.parent)
        for directory in (parent.parent,parent):
            directory.mkdir(mode=0o700,exist_ok=True)
            _trusted_directory(directory)
            if os.name=='posix' and stat.S_IMODE(directory.stat().st_mode)!=0o700:
                fail('GUAC_STOP_PROOF_DIRECTORY_INVALID')
        atomic_write(raw_path,raw,replace=False)
        record={'schema_version':1,'binding':binding,'events_source':origin,
            'raw':self._guac_file_ref(raw_path),'adoption':adoption,
            'collector_module_sha256':sha256(read_ordinary(Path(__file__))),
            'collected_at':datetime.now(timezone.utc).isoformat()}
        self.operation_high.assert_valid()
        atomic_write(metadata_path,canonical_bytes(record),replace=False)

    def _adopt_guac_events(self,binding):
        """One D-119 recovery case; an operator path is never sufficient."""
        from .application import _trusted_file
        case=GUAC_ADOPTION_CASE
        if any(binding[key]!=case[key] for key in ('operation_id','plan_sha256','target_source_commit','target_version_root')):
            fail('GUAC_STOP_ADOPTION_CASE_INVALID')
        path=_trusted_file(self.registry/'journal'/self.plan.operation_id/'saved-guac-event-adoption.json')
        record=read_private_json(path)
        if (record['schema_version']!=1 or record['type']!='GOV04_GUAC_SAVED_EVENT_ADOPTION'
                or record['approved_by']!='PM' or not record['decision_ref']
                or record['binding']!=binding):fail('GUAC_STOP_ADOPTION_INVALID')
        controller=record['controller']
        if not re.fullmatch('[0-9a-f]{40}',controller['source_commit']):fail('GUAC_STOP_CONTROLLER_INVALID')
        root=Path(controller['root'])
        expected={'tools/remoteops.py',*('tools/runtime_release/'+name+'.py' for name in
            ('__init__','core','layout','material','config','locks','owner','operations','application','legacy','cli'))}
        if (set(controller['files'])!=expected
                or root/'tools/runtime_release/legacy.py'!=Path(__file__).resolve()):
            fail('GUAC_STOP_CONTROLLER_INVALID')
        for name,ref in controller['files'].items():
            if Path(ref['path'])!=root/name:fail('GUAC_STOP_CONTROLLER_INVALID')
            self._guac_read_ref(ref,private=False)
        bundle_raw=self._guac_read_ref(record['bundle'],legacy_identity=True)
        index_raw=self._guac_read_ref(record['index'],legacy_identity=True)
        if (sha256(bundle_raw)!=case['bundle_sha256'] or sha256(index_raw)!=case['index_sha256']):
            fail('GUAC_STOP_ADOPTION_INDEX_INVALID')
        bundle=json.loads(bundle_raw);index=json.loads(index_raw)
        if index['operation_id']!=binding['operation_id']:fail('GUAC_STOP_ADOPTION_INDEX_INVALID')
        parent=Path(record['bundle']['path']).parent
        if (Path(record['bundle']['path']).name!='DEF014-PM-CONDITIONAL-EVIDENCE-BUNDLE.private.json'
                or Path(record['index']['path'])!=parent/'COMPANY-PARTIAL-EVIDENCE-INDEX.private.json'):
            fail('GUAC_STOP_ADOPTION_INDEX_INVALID')
        decision_raw=self._guac_read_ref(record['pm_decision'])
        decision=json.loads(decision_raw)
        expected_decision={'schema_version':1,'contract':'D-119','status':'APPROVED','approved_by':'PM',
            'operation_id':binding['operation_id'],'binding':binding,
            'controller_source_commit':controller['source_commit'],
            'controller_closure_sha256':sha256(canonical_bytes({name:ref['sha256']
                for name,ref in controller['files'].items()})),
            'raw_sha256':case['raw_sha256'],'bundle_sha256':case['bundle_sha256'],
            'index_sha256':case['index_sha256']}
        if (Path(record['pm_decision']['path'])!=parent/'PM-D119-ADOPTION-DECISION.json'
                or record['decision_ref']!='GOV-V2-04K-D119/sha256:'+sha256(decision_raw)
                or any(decision.get(key)!=value for key,value in expected_decision.items())):
            fail('GUAC_STOP_ADOPTION_PM_DECISION_INVALID')
        refs={'raw':bundle['raw_events']['guacamole'],'journal':bundle['journal'],
              'unknown':bundle['first_UNKNOWN'],'bundle':record['bundle']}
        values={}
        for name,ref in refs.items():
            file=Path(ref['path'])
            if file.parent!=parent:fail('GUAC_STOP_ADOPTION_INDEX_INVALID')
            saved=index['files'][file.name]
            payload=self._guac_read_ref(ref,legacy_identity=True)
            current=file.lstat()
            if (saved['sha256']!=ref['sha256'] or saved['bytes']!=len(payload)
                    or any(getattr(current,'st_'+key)!=value for key,value in saved['identity'].items())):
                fail('GUAC_STOP_ADOPTION_INDEX_INVALID')
            values[name]=payload
        if sha256(values['raw'])!=case['raw_sha256']:fail('GUAC_STOP_ADOPTION_RAW_INVALID')
        journal=json.loads(values['journal']);unknown=json.loads(values['unknown'])
        for previous in (journal,unknown):
            effect=previous['migration_effects']['stop-writers']
            if (previous['operation_id']!=binding['operation_id']
                    or sha256(canonical_bytes(previous['plan']))!=binding['plan_sha256']
                    or sha256(canonical_bytes(effect['intent']))!=binding['stop_intent_sha256']
                    or effect['intent']['guacamole']!=binding['old_object']
                    or effect['returned']!=binding['native_return']
                    or effect['issued_at']!=binding['issued_at'] or effect['returned_at']!=binding['returned_at']):
                fail('GUAC_STOP_ADOPTION_JOURNAL_INVALID')
        saved=bundle['all_seven_actual_stopped']['guacamole']
        if (saved['finished_at']!=binding['finished_at'] or saved['exit_code']!=143
                or saved['oom_killed'] is not False):fail('GUAC_STOP_ADOPTION_STATE_INVALID')
        return values['raw'],self._guac_file_ref(path)

    def _conditional_stop_receipt(self,role,identity,row,intent):
        if role not in {'gateway-worker','revoke-worker','sync-worker'}:return None
        state=row['State']
        if (not stopped_state(row) or state.get('Status')!='exited' or state.get('ExitCode')!=137
                or state.get('OOMKilled') is not False):return None
        context=getattr(self,'operation_context',None)
        if not isinstance(context,Mapping):return None
        effect=context.get('migration_effects',{}).get('stop-writers',{})
        path=self.registry/'conditional-stop-approvals'/self.plan.operation_id/(role+'.json')
        if not path.exists():return None
        from .application import _trusted_directory,_trusted_file
        _trusted_directory(path.parent);_trusted_file(path)
        receipt=read_private_json(path)
        required={'maintenance_active':True,'idle_before':True,'queues_idle_before':True,'sync_idle_before':True,
            'pve_off':True,'native_stop_finished':True,'transactions_finished':True,'sync_running_zero':True,
            'revoke_inflight_zero':True,'undelivered_outbox_zero':True,'schema_head_unchanged':True,
            'unknown_stop_exec':False,'active_business':False}
        try:
            requested=datetime.fromisoformat(receipt['request_at'].replace('Z','+00:00'))
            finished=datetime.fromisoformat(receipt['finished_at'].replace('Z','+00:00'))
            issued=datetime.fromisoformat(effect['issued_at'].replace('Z','+00:00'))
            expires=datetime.fromisoformat(receipt['expires_at'].replace('Z','+00:00'))
            valid=(receipt['contract']=='DEF-014' and receipt['type']=='IDLE_WORKER_FORCED_STOP_CONFIRMED'
                and receipt['approved_by']=='PM' and bool(receipt['pm_task_ref']) and bool(receipt['decision_ref'])
                and receipt['operation_id']==self.plan.operation_id and receipt['effect']=='stop-writers'
                and receipt['role']==role and receipt['cid']==identity['id']
                and receipt['source_commit']==identity['source_commit']
                and receipt['stop_intent_sha256']==sha256(canonical_bytes(intent))
                and receipt['native_argv']==['docker','stop','--time','60',*[intent[name]['id'] for name in WRITERS]]
                and receipt['pid1_command']==row['Config']['Cmd'] and receipt['facts']==required
                and all(type(receipt['facts'][key]) is bool for key in required)
                and receipt['exit_code']==137 and receipt['oom_killed'] is False
                and requested.tzinfo is not None and finished.tzinfo is not None
                and issued<=requested<=finished<=datetime.now(timezone.utc)<expires)
        except (KeyError,TypeError,ValueError,AttributeError):valid=False
        if not valid:return None
        required_evidence={'events','pid1','transactions','queues','schema','maintenance','current_conditions'}
        bindings=receipt.get('evidence',{})
        if set(bindings)!=required_evidence:return None
        evidence={}
        for name,binding in bindings.items():
            file=_trusted_file(Path(binding['path']))
            raw=read_ordinary(file,private=True)
            if sha256(raw)!=binding.get('sha256') or file_identity(file)!=binding.get('identity'):return None
            evidence[name]=read_private_json(file)
        events=evidence['events']
        try:
            sig15=datetime.fromisoformat(events['sig15_at'].replace('Z','+00:00'))
            sig9=datetime.fromisoformat(events['sig9_at'].replace('Z','+00:00'))
            valid=(events['cid']==identity['id'] and events['signals']==[15,9] and events['grace_seconds']==60
                and requested<=sig15<sig9<=finished and 60<=(sig9-sig15).total_seconds()<=65
                and evidence['pid1']['cid']==identity['id'] and evidence['pid1']['command']==row['Config']['Cmd']
                and evidence['pid1']['pid']==1 and evidence['pid1']['observed_before_stop'] is True
                and evidence['transactions']['unfinished_application_transactions']==0
                and evidence['transactions']['measurement']=='APPLICATION_TRANSACTION_BOUNDARY'
                and evidence['queues']['sync_running']==0 and evidence['queues']['revoke_inflight']==0
                and evidence['queues']['undelivered_outbox']==0 and evidence['schema']['unchanged'] is True
                and evidence['maintenance']['active'] is True and evidence['maintenance']['pve_off'] is True
                and evidence['current_conditions']['operation_id']==self.plan.operation_id
                and evidence['current_conditions']['active_business'] is False
                and evidence['current_conditions']['unknown_stop_exec'] is False
                and evidence['current_conditions']['unfinished_application_transactions']==0
                and evidence['current_conditions']['sync_running']==0
                and evidence['current_conditions']['revoke_inflight']==0
                and evidence['current_conditions']['undelivered_outbox']==0)
        except (KeyError,ValueError,TypeError,AttributeError):valid=False
        if not valid:return None
        rechecked=self._conditional_current_conditions(context)
        if rechecked is None:return None
        return {'id':identity['id'],'exit_code':137,'normal_exit':False,'graceful':False,
            'conditional_accepted':True,'type':'IDLE_WORKER_FORCED_STOP_CONFIRMED','defect_status':'OPEN',
            'pm_receipt_sha256':sha256(read_ordinary(path,private=True)),'current_recheck':rechecked}

    def _conditional_current_conditions(self,context):
        # An approval cannot extend the migration's exclusive maintenance window.
        self.before_action()
        objects=context['migration_baseline']['objects']
        gate=Path('/var/lib/remote-ops/proxmox-refresh-control/inflight.json')
        if gate.exists() or gate.is_symlink():return None
        # Producer success differs by queue; byte/null-safe equality rejects
        # NULL and noncanonical case/padding under MySQL collations.
        queries={
            'app-mysql':("SELECT COUNT(*) FROM information_schema.innodb_trx;"
                "SELECT COUNT(*) FROM sync_runs WHERE status='RUNNING';"
                "SELECT COUNT(*) FROM guacamole_revoke_outbox WHERE status='IN_FLIGHT';"
                "SELECT COUNT(*) FROM guacamole_revoke_outbox WHERE NOT (CAST(status AS BINARY) <=> CAST('SUCCEEDED' AS BINARY));"
                "SELECT COUNT(*) FROM file_transfer_outbox WHERE NOT (CAST(status AS BINARY) <=> CAST('DELIVERED' AS BINARY));"
                "SELECT COUNT(*) FROM remote_sessions WHERE disconnected_at IS NULL;"
                "SELECT enabled,time_block,IF(pending_instance_id IS NULL,0,1) FROM proxmox_refresh_control WHERE id=1;"
                "SELECT version_num FROM alembic_version;"),
            'gateway-db':("SELECT COUNT(*) FROM information_schema.innodb_trx;"
                "SELECT COUNT(*) FROM gateway_event_outbox WHERE NOT (CAST(status AS BINARY) <=> CAST('DELIVERED' AS BINARY));"
                "SELECT version_num FROM alembic_version;")}
        hashes={}
        for role,query in queries.items():
            cid=objects[role]['id'];row=self._row(cid)
            if container_identity(row)!=objects[role]:return None
            prefix='APP' if role=='app-mysql' else 'GATEWAY'
            secret_file_name='app_db_root_password' if role=='app-mysql' else 'gateway_db_root_password'
            raw=self.reader.run(['docker','exec',cid,'sh','-c',
                'export MYSQL_PWD="$(cat /run/secrets/'+secret_file_name+')"; exec mysql --protocol=TCP --host=127.0.0.1 --batch --skip-column-names "$@"',
                'remoteops-conditional-recheck','--user=root','--database='+self.values[prefix+'_MYSQL_DATABASE'],
                '--execute='+query],timeout=60)
            expected=([b'0']*6+[b'0\t0\t0',b'20261003_0024'] if role=='app-mysql'
                      else [b'0',b'0',b'0003_fe01221_event_contract'])
            if raw.splitlines()!=expected:return None
            hashes[role]=sha256(raw)
        return {'application_transaction_boundary':True,'queues_idle':True,'pve_off':True,
                'schema_heads_unchanged':True,'observation_sha256':hashes,
                'checked_at':datetime.now(timezone.utc).isoformat()}

    def assert_writers_stopped(self, baseline):
        for role in WRITERS:
            row = self._row(baseline['objects'][role]['id'])
            if not stopped_state(row) or container_identity(row) != baseline['objects'][role]:
                fail('LEGACY_WRITER_STATE_CHANGED')

    @staticmethod
    def _writer_state(row):
        state = row.get('State') or {}
        return {
            'status': state.get('Status'),
            'running': state.get('Running'),
            'pid': state.get('Pid'),
            'paused': state.get('Paused', False),
            'restarting': state.get('Restarting', False),
        }

    def _rc5_initial_stop_approval(self, intent, *, admission=False):
        """Recognize only the already claimed company rc.5 recovery case."""
        context = getattr(self, 'operation_context', {})
        approval = getattr(self, 'supersession_approval', {})
        effect = context.get('supersession_effects', {}).get('supersession-stop-current-writers', {})
        source = 'a60e446f5d46bad32cf2c326b1da2c3d42fab8c6'
        root = '/opt/remote-ops-platform/v0.11.0-rc.5'
        child = '3fc266e8-8a60-435c-b1ec-0833601155d7'
        if (not isinstance(approval, Mapping)
                or context.get('operation_id') != child or self.plan.operation_id != child
                or context.get('kind') != 'deploy'
                or context.get('supersession_contract') != SUPERSESSION_CONTRACT
                or context.get('superseded_operation_id') != D122_OPERATION_ID
                or context.get('approval_sha256') != sha256(canonical_bytes(approval))
                or context.get('supersession_phase') not in {'TARGET_BOUND', 'WRITERS_STOPPED'}
                or self.plan.source_commit != source or self.plan.version_root != root
                or self.plan.metadata.get('profile') != 'legacy-supersession'
                or self.plan.metadata.get('superseded_operation_id') != D122_OPERATION_ID
                or self.plan.metadata.get('previous_source_commit') != F2_SOURCE
                or self.plan.metadata.get('previous_version_root') != F2_VERSION_ROOT
                or approval.get('contract') != SUPERSESSION_CONTRACT
                or approval.get('status') != 'APPROVED' or approval.get('approved_by') != 'PM'
                or approval.get('operation_id') != D122_OPERATION_ID
                or approval.get('supersession_id') != child
                or approval.get('environment') != self.plan.environment
                or approval.get('project') != self.plan.project
                or approval.get('target', {}).get('source_commit') != source
                or approval.get('target', {}).get('version_root') != root):
            return None
        current = approval.get('current', {})
        initial = {'objects': current.get('writers'), 'states': current.get('writer_states'),
                   'version_root': root, 'source_commit': source}
        if intent != initial or effect.get('intent') != initial:
            return None
        if admission and (context.get('supersession_phase') != 'TARGET_BOUND'
                or effect.get('state') not in {'NOT_ISSUED', 'ISSUED'}
                or context.get('writers_stopped_receipt') is not None):
            return None
        return approval

    @staticmethod
    def _initial_failed_start_state(row):
        state = row.get('State') or {}
        status, running, restarting, pid = (state.get(key) for key in
                                            ('Status', 'Running', 'Restarting', 'Pid'))
        if (state.get('Paused') is not False or state.get('OOMKilled') is not False
                or type(running) is not bool or type(restarting) is not bool
                or type(pid) is not int or pid < 0):
            return False
        if status == 'running':
            return running and not restarting and pid > 0
        failed_exit = type(state.get('ExitCode')) is int and state['ExitCode'] == 1
        if status == 'restarting':
            return running and restarting and pid == 0 and failed_exit
        if status == 'exited':
            return not running and not restarting and pid == 0 and failed_exit
        return False

    def validate_partial_writers(self, intent):
        """Bind all seven current partial application objects before replace."""
        objects = intent.get('objects')
        states = intent.get('states')
        if (not isinstance(objects, Mapping) or set(objects) != set(WRITERS)
                or not isinstance(states, Mapping) or set(states) != set(WRITERS)):
            fail('SUPERSESSION_WRITER_BINDING_INVALID')
        approval = self._rc5_initial_stop_approval(intent, admission=True)
        observed = {}
        for role in WRITERS:
            expected = objects[role]
            expected_state = states[role]
            if not isinstance(expected, Mapping) or not isinstance(expected_state, Mapping):
                fail('SUPERSESSION_WRITER_BINDING_INVALID')
            row = self._service(role)
            failed_start = approval is not None and role in D122_STARTUP_FAILURE_ROLES
            if (container_identity(row) != expected
                    or (not self._initial_failed_start_state(row) if failed_start
                        else self._writer_state(row) != dict(expected_state))):
                fail('SUPERSESSION_WRITER_STATE_CHANGED')
            observed[role] = {'object': container_identity(row), 'state': self._writer_state(row)}
        if approval is not None:
            # Both the pre-issue gate and the action entry repeat the real
            # fixed-image/script/log/idle proof; the approval remains history.
            self.validate_startup_failure_evidence(approval['startup_boundary'], require_stopped=False)
        return observed

    def _normal_stop_signal(self, row):
        images = json.loads(self.reader.run(['docker', 'image', 'inspect', row['Image']]))
        if len(images) != 1 or images[0].get('Id') != row['Image']:
            fail('SUPERSESSION_STOP_SIGNAL_INVALID')
        def number(value):
            if value in (None, '', 'SIGTERM', 'TERM', '15', 15):
                return 15
            if value in ('SIGQUIT', 'QUIT', '3', 3):
                return 3
            fail('SUPERSESSION_STOP_SIGNAL_INVALID')
        image_signal = number(images[0].get('Config', {}).get('StopSignal'))
        container_signal = number(row.get('Config', {}).get('StopSignal'))
        if container_signal != image_signal:
            fail('SUPERSESSION_STOP_SIGNAL_INVALID')
        return container_signal

    def _stop_proof_directory(self):
        from .application import _trusted_directory
        directory = self.registry / 'journal' / self.plan.operation_id / 'supersession-stop-proofs'
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        _trusted_directory(directory)
        if os.name == 'posix' and stat.S_IMODE(directory.stat().st_mode) != 0o700:
            fail('SUPERSESSION_WRITER_STOP_RECEIPT_DRIFT')
        return directory

    @staticmethod
    def _stop_file_reference(path):
        from .core import file_identity
        return {'path':str(path), 'sha256':sha256(read_ordinary(path,private=True)),
                'bytes':path.stat().st_size, 'identity':file_identity(path.lstat())}

    @staticmethod
    def _stop_read_reference(reference, *, private=True):
        from .application import _trusted_file
        path = _trusted_file(Path(reference['path']))
        raw = read_ordinary(path,private=private,expected_identity=reference['identity'])
        if sha256(raw) != reference['sha256'] or len(raw) != reference['bytes']:
            fail('SUPERSESSION_WRITER_STOP_RECEIPT_DRIFT')
        return raw

    def _normal_stop_event_receipt(self, role, intent, capture):
        try:
            row = self._service(role)
            cid = intent['objects'][role]['id']
            if (container_identity(row) != intent['objects'][role] or not stopped_state(row)
                    or row['State'].get('OOMKilled') is not False
                    or capture['operation_id'] != self.plan.operation_id
                    or capture['intent_sha256'] != sha256(canonical_bytes(intent))
                    or capture.get('complete_raw') is not True
                    or capture['signal'] != self._normal_stop_signal(row)):
                return None
            raw = self._stop_read_reference(capture['raw'])
            command = json.loads(self._stop_read_reference(capture['command_return']))
            if (command.get('returncode') != 0 or command.get('operation_id') != self.plan.operation_id
                    or command.get('intent_sha256') != capture['intent_sha256']
                    or command.get('started_at') != capture['started_at']
                    or command.get('finished_at') != capture['finished_at']
                    or command.get('argv', [])[:4] != ['docker','stop','--time','60']
                    or cid not in command['argv'][4:]):
                return None
            self._stop_read_reference(command['stdout'])
            begin = datetime.fromisoformat(capture['started_at'])
            end = datetime.fromisoformat(capture['finished_at'])
            finished = datetime.fromisoformat(row['State']['FinishedAt'].replace('Z','+00:00'))
            if begin.tzinfo is None or end.tzinfo is None or not begin <= finished <= end:
                return None
            if not 1 <= len(raw.splitlines()) <= 128:
                return None
            parsed = [json.loads(line) for line in raw.splitlines()]
            for event in parsed:
                if (not isinstance(event, Mapping) or event.get('Type') != 'container'
                        or event.get('Actor', {}).get('ID') != cid
                        or event.get('Action') not in {'kill','die','stop'}
                        or type(event.get('timeNano')) is not int or type(event.get('time')) is not int
                        or event['time'] != event['timeNano']//10**9
                        or not int(begin.timestamp()*10**9) <= event['timeNano'] <= int(end.timestamp()*10**9)):
                    return None
            kills = [e for e in parsed if e['Action']=='kill']
            dies = [e for e in parsed if e['Action']=='die']
            stops = [e for e in parsed if e['Action']=='stop']
            if len(kills) != 1 or len(dies) != 1 or len(stops) != 1:
                return None
            signal = capture['signal']
            code = row['State']['ExitCode']
            if (str(kills[0]['Actor'].get('Attributes',{}).get('signal')) != str(signal)
                    or type(code) is not int or code not in ({0} if signal==3 else {0,143})
                    or str(dies[0]['Actor'].get('Attributes',{}).get('exitCode')) != str(code)
                    or not kills[0]['timeNano'] <= dies[0]['timeNano'] <= stops[0]['timeNano']):
                return None
            return {'container_id':cid, 'events_sha256':sha256(raw), 'event_bytes':len(raw),
                    'signals':[signal], 'exit_codes':[code], 'normal_exit':code==0,
                    'expected_sigterm':signal==15 and code==143,
                    'started_at':capture['started_at'], 'finished_at':capture['finished_at'],
                    'container_finished_at':row['State']['FinishedAt'],
                    'graceful_shutdown_verified':code==0, 'event_trace':'VERIFIED'}
        except (ReleaseError, OSError, ValueError, TypeError, KeyError):
            return None

    def stop_partial_writers(self, intent):
        from .owner import ActionOutcome
        observed = self.validate_partial_writers(intent)
        approval = self._rc5_initial_stop_approval(intent, admission=True)
        running = [role for role in WRITERS if observed[role]['state']['running'] is True
                   or approval is not None and role in D122_STARTUP_FAILURE_ROLES]
        normal = {role:self._normal_stop_signal(self._service(role)) for role in running
                  if role not in D122_STARTUP_FAILURE_ROLES}
        directory = self._stop_proof_directory()
        argv = ['docker','stop','--time','60',*[intent['objects'][role]['id'] for role in running]]
        started_at = datetime.now(timezone.utc)
        command_intent = {'operation_id':self.plan.operation_id,
            'intent_sha256':sha256(canonical_bytes(intent)), 'argv':argv,
            'started_at':started_at.isoformat(), 'normal_signals':normal}
        atomic_write(directory/'command-intent.json',canonical_bytes(command_intent),replace=False)
        stdout = self.reader.run(argv,timeout=480) if running else b''
        finished_at = datetime.now(timezone.utc)
        atomic_write(directory/'docker-stop.stdout',stdout,replace=False)
        command_return = {**command_intent, 'finished_at':finished_at.isoformat(),
            'returncode':0, 'basis':'CHECKED_READER_RETURN',
            'stdout':self._stop_file_reference(directory/'docker-stop.stdout')}
        atomic_write(directory/'command-return.json',canonical_bytes(command_return),replace=False)
        captures = {}
        # Save every normal actor before interpreting any event. Invalid or
        # empty first-actor evidence must never discard the remaining actors.
        for role, signal in normal.items():
            cid = intent['objects'][role]['id']
            try:
                raw = self.reader.run(['docker','events','--since',started_at.isoformat(),
                    '--until',finished_at.isoformat(),'--filter',f'container={cid}',
                    '--format','{{json .}}'],timeout=60)
                error = None
            except ReleaseError as exc:
                raw = b''
                error = exc.code
            atomic_write(directory/(role+'.events.raw'),raw[:262144],replace=False)
            capture = {'operation_id':self.plan.operation_id,
                'intent_sha256':command_intent['intent_sha256'], 'signal':signal,
                'started_at':started_at.isoformat(), 'finished_at':finished_at.isoformat(),
                'raw':self._stop_file_reference(directory/(role+'.events.raw')),
                'complete_raw':len(raw)<=262144 and error is None,
                'observed_bytes':len(raw), 'observed_sha256':sha256(raw), 'read_error':error,
                'command_return':self._stop_file_reference(directory/'command-return.json')}
            atomic_write(directory/(role+'.capture.json'),canonical_bytes(capture),replace=False)
            captures[role] = capture
        events = {}
        invalid = False
        for role,capture in captures.items():
            receipt = self._normal_stop_event_receipt(role,intent,capture)
            if receipt is None:
                invalid = True
                continue
            events[role] = receipt
            atomic_write(directory/(role+'.json'),canonical_bytes({
                'operation_id':self.plan.operation_id, 'intent_sha256':command_intent['intent_sha256'],
                'capture':self._stop_file_reference(directory/(role+'.capture.json')),
                'receipt':receipt}),replace=False)
        if invalid:
            return ActionOutcome('UNKNOWN','SUPERSESSION_NORMAL_STOP_EVENTS_UNVERIFIED')
        return ActionOutcome('PASS','SUPERSESSION_WRITERS_STOPPED',fields={'events':events})

    def _adopt_rc5_issued_stop(self, intent, effect):
        """Confirm one already issued stop without inventing missing events."""
        from .application import _trusted_file
        from .core import file_identity
        from .locks import HeldLock
        approval = self._rc5_initial_stop_approval(intent)
        if approval is None or effect.get('state') not in {'UNKNOWN','CONFIRMED'}:
            return None
        path = self.registry / 'journal' / self.plan.operation_id / 'supersession-stop-proofs' / 'PM-STOP-ADOPTION.json'
        if not path.exists():
            return None
        high = self.operation_high
        if (high.kind != 'high' or not high.active
                or os.name == 'posix' and not isinstance(high,HeldLock)):
            fail('SUPERSESSION_STOP_ADOPTION_INVALID')
        high.assert_valid()
        saved_reference = (effect.get('receipt') or {}).get('conditional_adoption')
        raw = (self._stop_read_reference(saved_reference) if saved_reference else
               read_ordinary(_trusted_file(path),private=True))
        reference = {'path':str(path),'sha256':sha256(raw),'bytes':len(raw),
                     'identity':file_identity(path.lstat())}
        if saved_reference is not None and reference != saved_reference:
            fail('SUPERSESSION_STOP_ADOPTION_DRIFT')
        record = json.loads(raw)
        if (record.get('contract') != 'GOV-V2-04K-RC5-STOP-ADOPTION-v1'
                or record.get('status') != 'APPROVED' or record.get('approved_by') != 'PM'
                or record.get('operation_id') != D122_OPERATION_ID
                or record.get('child_operation_id') != self.plan.operation_id
                or record.get('target_source_commit') != self.plan.source_commit
                or record.get('target_version_root') != self.plan.version_root
                or record.get('event_trace') != 'EVENT_TRACE_UNAVAILABLE'
                or record.get('graceful_shutdown_verified') is not False):
            fail('SUPERSESSION_STOP_ADOPTION_INVALID')
        historical = {key:effect.get(key) for key in ('intent','issued_at','returned_at','returned')}
        if (record.get('effect') != historical
                or historical['issued_at'] != '2026-10-13T11:17:10.278278+00:00'
                or historical['returned_at'] != '2026-10-13T11:17:12.292030+00:00'
                or historical['returned'] != {'status':'UNKNOWN',
                    'code':'SUPERSESSION_NORMAL_STOP_EVENTS_UNVERIFIED','fields':{}}):
            fail('SUPERSESSION_STOP_ADOPTION_EFFECT_INVALID')
        refs = record['references']
        required = {'authority','approval','link','unknown','old_journal','actual_call',
                    'execution_result','execution_stdout','controller','site_binding',
                    'site_current','writers','images','event_query_summary',
                    'event_raw_frontend','event_raw_guacamole','clock_query_summary'}
        if set(refs) != required:
            fail('SUPERSESSION_STOP_ADOPTION_EVIDENCE_MISSING')
        payloads = {key:self._stop_read_reference(ref,private=key!='site_current')
                    for key,ref in refs.items()}
        context = self.operation_context
        if (refs['approval']['path'] != context['approval_path']
                or refs['approval']['identity'] != context['approval_identity']
                or sha256(payloads['approval']) != context['approval_sha256']
                or json.loads(payloads['approval']) != approval):
            fail('SUPERSESSION_STOP_ADOPTION_APPROVAL_INVALID')
        link = json.loads(payloads['link'])
        if (Path(refs['link']['path']) != self.registry/'journal'/D122_OPERATION_ID/'supersession-link.json'
                or link.get('old_operation_id') != D122_OPERATION_ID
                or link.get('child_operation_id') != self.plan.operation_id
                or link.get('approval_sha256') != context['approval_sha256']
                or sha256(payloads['old_journal']) != approval['old']['journal_sha256']
                or refs['old_journal']['identity'] != approval['old']['journal_identity']):
            fail('SUPERSESSION_STOP_ADOPTION_HISTORY_INVALID')
        unknown = json.loads(payloads['unknown'])
        if (unknown.get('operation_id') != self.plan.operation_id
                or unknown.get('status') != 'UNKNOWN' or unknown.get('supersession_phase') != 'TARGET_BOUND'
                or unknown.get('plan') != context['plan']
                or unknown.get('data_receipt') != context['data_receipt']
                or {key:unknown['supersession_effects']['supersession-stop-current-writers'].get(key)
                    for key in historical} != historical):
            fail('SUPERSESSION_STOP_ADOPTION_UNKNOWN_INVALID')
        call = json.loads(payloads['actual_call'])
        controller = json.loads(payloads['controller'])['controller']
        controller_root = Path(RC5_STOP_ADOPTION_INPUTS['controller_root'])
        names = {'tools/remoteops.py',*('tools/runtime_release/'+name+'.py' for name in
            ('__init__','core','layout','material','config','locks','owner','operations','application','legacy','cli'))}
        if (sha256(payloads['actual_call']) != RC5_STOP_ADOPTION_INPUTS['call_sha256']
                or controller.get('source_commit') != '3a09fd50af54af1883f94de24131eca349a955f7'
                or controller.get('root') != str(controller_root)
                or set(controller.get('files',{})) != names
                or call.get('controller') != controller
                or call.get('target_artifact_source') != self.plan.source_commit
                or call.get('child') != self.plan.operation_id):
            fail('SUPERSESSION_STOP_ADOPTION_CONTROLLER_INVALID')
        for name,ref in controller['files'].items():
            if Path(ref['path']) != controller_root/name:
                fail('SUPERSESSION_STOP_ADOPTION_CONTROLLER_INVALID')
            self._stop_read_reference(ref,private=False)
        if sha256(canonical_bytes({name:ref['sha256'] for name,ref in controller['files'].items()})) != RC5_STOP_ADOPTION_INPUTS['closure_sha256']:
            fail('SUPERSESSION_STOP_ADOPTION_CONTROLLER_INVALID')
        execution = json.loads(payloads['execution_result'])
        if (execution.get('exit') != 0 or execution.get('journal') != unknown
                or execution.get('stdout_sha256') != sha256(payloads['execution_stdout'])):
            fail('SUPERSESSION_STOP_ADOPTION_CONTROL_FLOW_INVALID')
        queries = json.loads(payloads['event_query_summary'])
        clock_queries = json.loads(payloads['clock_query_summary'])
        if (record.get('original_stop_query_persisted') is not False
                or any(queries[role].get('event_count') != 0
                       or queries[role].get('events') != []
                       or clock_queries['roles'][role].get('event_count') != 0
                       or payloads['event_raw_'+role] != b''
                       for role in ('frontend','guacamole'))):
            fail('SUPERSESSION_STOP_ADOPTION_EVENT_GAP_INVALID')
        authority = payloads['authority'].decode('utf-8')
        if ('当前已发停止的确认与证据缺口裁定' not in authority
                or 'graceful_shutdown_verified=false' not in authority
                or '本次可以按受限综合证明确认已停止' not in authority):
            fail('SUPERSESSION_STOP_ADOPTION_AUTHORITY_INVALID')
        site = json.loads(payloads['site_binding'])
        if (refs['site_current']['path'] != site['site']
                or sha256(payloads['site_current']) != site['maintenance_sha256']):
            fail('SUPERSESSION_STOP_ADOPTION_MAINTENANCE_INVALID')
        snapshots = json.loads(payloads['writers'])
        images = json.loads(payloads['images'])
        if set(snapshots) != set(WRITERS) or set(images) != {'frontend','guacamole'}:
            fail('SUPERSESSION_STOP_ADOPTION_OBJECTS_INVALID')
        events = {}
        begin = datetime.fromisoformat(historical['issued_at'])
        end = datetime.fromisoformat(historical['returned_at'])
        for role in WRITERS:
            row = self._service(role)
            saved = snapshots[role]
            if (container_identity(row) != intent['objects'][role]
                    or saved['object'] != intent['objects'][role]
                    or not stopped_state(row) or row['State'].get('OOMKilled') is not False
                    or saved['state'] != self._writer_state(row)
                    or saved['exit_code'] != row['State']['ExitCode']
                    or saved['finished_at'] != row['State']['FinishedAt']):
                fail('SUPERSESSION_STOP_ADOPTION_STATE_INVALID')
            if role in {'frontend','guacamole'}:
                code = 0 if role=='frontend' else 143
                signal = 3 if role=='frontend' else 15
                finished = datetime.fromisoformat(saved['finished_at'].replace('Z','+00:00'))
                if (row['State']['ExitCode'] != code or not begin <= finished <= end
                        or self._normal_stop_signal(row) != signal
                        or images[role]['Id'] != row['Image']
                        or images[role]['Config'].get('StopSignal') != row['Config'].get('StopSignal')):
                    fail('SUPERSESSION_STOP_ADOPTION_NORMAL_STATE_INVALID')
                events[role] = {'container_id':row['Id'],'exit_codes':[code],
                    'signals':None,'event_trace':'EVENT_TRACE_UNAVAILABLE',
                    'graceful_shutdown_verified':False,'normal_exit':code==0,
                    'container_finished_at':saved['finished_at'],
                    'confirmation_basis':'PM_CONTROL_FLOW_AND_STATE_ADOPTION'}
            elif role in D122_STARTUP_FAILURE_ROLES:
                if row['State']['Status'] != 'exited' or row['State']['ExitCode'] != 1:
                    fail('SUPERSESSION_STOP_ADOPTION_STATE_INVALID')
            elif row['State']['Status'] != 'created' or row['State']['ExitCode'] != 0:
                fail('SUPERSESSION_STOP_ADOPTION_STATE_INVALID')
        self.assert_data(context['data_receipt'])
        self.validate_startup_failure_evidence(approval['startup_boundary'],require_stopped=True)
        high.assert_valid()
        return {'reference':reference,'events':events}

    def confirm_partial_writers_stopped(self, intent, effect=None):
        try:
            approval = self._rc5_initial_stop_approval(intent)
            objects, states = {}, {}
            for role in WRITERS:
                row = self._service(role)
                identity = container_identity(row)
                state = self._writer_state(row)
                if (identity != intent['objects'][role]
                        or state['running'] is not False or state['pid'] != 0
                        or state['status'] not in {'created', 'exited'}
                        or state['paused'] is not False or state['restarting'] is not False
                        or approval is not None and role in D122_STARTUP_FAILURE_ROLES
                        and row['State'].get('OOMKilled') is not False):
                    return None
                objects[role], states[role] = identity, state
            events = {}
            adoption = None
            for role in WRITERS:
                if intent['states'][role].get('running') is True and role not in D122_STARTUP_FAILURE_ROLES:
                    proof = self.registry / 'journal' / self.plan.operation_id / 'supersession-stop-proofs' / (role+'.json')
                    if proof.exists():
                        from .application import _trusted_file
                        saved = read_private_json(_trusted_file(proof))
                        if (saved.get('operation_id') != self.plan.operation_id
                                or saved.get('intent_sha256') != sha256(canonical_bytes(intent))):
                            return None
                        capture = json.loads(self._stop_read_reference(saved['capture']))
                        receipt = self._normal_stop_event_receipt(role,intent,capture)
                        if receipt is None or receipt != saved.get('receipt'):
                            return None
                        events[role] = receipt
                    else:
                        if adoption is None:
                            adoption = self._adopt_rc5_issued_stop(intent,effect or {})
                        if adoption is None or role not in adoption['events']:
                            return None
                        events[role] = adoption['events'][role]
            if approval is not None:
                self.validate_startup_failure_evidence(approval['startup_boundary'], require_stopped=True)
            return {'objects': objects, 'states': states, 'events': events, 'stopped': True,
                    **({'conditional_adoption':adoption['reference']} if adoption else {})}
        except (ReleaseError, ValueError, TypeError, KeyError):
            return None

    def assert_partial_writers_stopped(self, receipt):
        if not isinstance(receipt, Mapping) or receipt.get('stopped') is not True:
            fail('SUPERSESSION_WRITER_STOP_RECEIPT_INVALID')
        effect = self.operation_context.get('supersession_effects', {}).get('supersession-stop-current-writers', {})
        intent = effect.get('intent')
        if not isinstance(intent, Mapping) or effect.get('state') != 'CONFIRMED':
            fail('SUPERSESSION_WRITER_STOP_RECEIPT_INVALID')
        current = self.confirm_partial_writers_stopped(intent, effect)
        if current is None or current != receipt:
            fail('SUPERSESSION_WRITER_STOP_RECEIPT_DRIFT')

    def replace_partial_writers(self, plan, intent):
        """Replace only the seven already bound application containers.

        ``--no-start`` leaves the new objects stopped.  The subsequent
        supersession-start effect owns the only start attempt, so a partial
        replacement can be confirmed without guessing whether Compose ran.
        """
        from .owner import ActionOutcome
        self.validate_partial_writers(intent)
        self.reader.run([
            'docker', 'compose', '--project-name', plan.project,
            '--project-directory', plan.version_root, '--env-file', str(self.root / '.env'),
            '-f', str(self.root / 'docker-compose.yml'), 'up', '--no-start',
            '--force-recreate', '--pull', 'never', '--no-build', '--no-deps', *WRITERS,
        ], timeout=120)
        return ActionOutcome('PASS', 'SUPERSESSION_WRITERS_REPLACED')

    def _writer_source_matches_target(self, role, row):
        """Keep material, creation and immutable image origins distinct."""
        if role != 'guacamole':
            return container_identity(row)['source_commit'] == self.plan.source_commit
        service = self.rendered()['services'][role]
        rows = json.loads(read_ordinary(self.root/'offline-images/MANIFEST.json'))
        matches = [item for item in rows if item.get('image') == service['image']]
        if len(matches) != 1:
            return False
        material = matches[0]
        images = json.loads(self.reader.run(['docker','image','inspect',row['Image']]))
        if (len(images) != 1 or material.get('source_commit') != self.plan.source_commit
                or material.get('build_mode') != 'official'
                or material.get('image_id') != row['Image']
                or images[0].get('Id') != row['Image']):
            return False
        return container_identity(row)['source_commit'] == (
            images[0].get('Config',{}).get('Labels') or {}).get('org.opencontainers.image.revision')

    def confirm_replaced_writers(self, intent):
        try:
            old_objects = intent['objects']
            objects, states = {}, {}
            for role in WRITERS:
                row = self._service(role)
                identity = container_identity(row)
                state = self._writer_state(row)
                if (identity['id'] == old_objects[role]['id']
                        or not self._writer_source_matches_target(role,row)
                        or state['running'] is not False or state['pid'] != 0
                        or state['status'] not in {'created', 'exited'}
                        or state['paused'] is not False or state['restarting'] is not False):
                    return None
                objects[role], states[role] = identity, state
            return {'objects': objects, 'states': states, 'replaced': True,
                    'source_commit': self.plan.source_commit,
                    'version_root': self.plan.version_root}
        except (ReleaseError, ValueError, TypeError, KeyError):
            return None

    def assert_replaced_writers(self, receipt):
        try:
            if (not isinstance(receipt, Mapping)
                    or set(receipt.get('objects', {})) != set(WRITERS)
                    or set(receipt.get('states', {})) != set(WRITERS)):
                fail('SUPERSESSION_WRITER_RECEIPT_INVALID')
            for role in WRITERS:
                row = self._service(role)
                if (container_identity(row) != receipt['objects'][role]
                        or self._writer_state(row) != receipt['states'][role]):
                    fail('SUPERSESSION_WRITER_RECEIPT_DRIFT')
        except (ReleaseError, ValueError, TypeError, KeyError):
            fail('SUPERSESSION_WRITER_RECEIPT_DRIFT')

    def _database_identity(self, role, cid):
        if role not in {'app-mysql', 'gateway-db'}:
            fail('LEGACY_DATABASE_ROLE_INVALID')
        prefix = 'APP' if role == 'app-mysql' else 'GATEWAY'
        secret_file_name = 'app_db_password' if role == 'app-mysql' else 'gateway_db_password'
        raw = self.reader.run(['docker', 'exec', cid, 'sh', '-c',
            'export MYSQL_PWD="$(cat /run/secrets/' + secret_file_name + ')"; exec mysql --protocol=TCP --host=127.0.0.1 --batch --skip-column-names "$@"',
            'remoteops-db-read', '--user=' + self.values[prefix + '_MYSQL_USER'],
            '--database=' + self.values[prefix + '_MYSQL_DATABASE'],
            '--execute=SELECT DATABASE(),@@server_uuid;SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE();'], timeout=60)
        rows = raw.decode('utf-8').splitlines()
        if len(rows) != 2 or not rows[1].isdigit() or int(rows[1]) < 1:
            fail('LEGACY_DATABASE_IDENTITY_INVALID')
        return sha256(raw)

    def recreate_data(self, plan, intent):
        from .owner import ActionOutcome
        # Verify actual old objects/physical resources immediately before up.
        for role, identity in intent['objects'].items():
            if container_identity(self._row(identity['id'])) != identity:
                fail('LEGACY_EFFECT_IDENTITY_CHANGED')
        self.reader.run(['docker', 'compose', '--project-name', plan.project,
            '--project-directory', plan.version_root, '--env-file', str(self.root / '.env'),
            '-f', str(self.root / 'docker-compose.yml'), 'up', '-d', '--wait', '--wait-timeout', '120',
            '--force-recreate', '--pull', 'never', '--no-build', '--no-deps', *DATA_ROLES], timeout=180)
        return ActionOutcome('PASS', 'LEGACY_DATA_RECREATED')

    def confirm_data(self, intent):
        objects, locations, databases, handoffs = {}, {}, {}, []
        try:
            for role in DATA_ROLES:
                row = self._service(role)
                state = row['State']
                if (state.get('Running') is not True or row['Id'] == intent['objects'][role]['id']
                        or (role != 'guacd' and state.get('Health', {}).get('Status') != 'healthy')):
                    return None
                identity = container_identity(row)
                previous = intent['objects'][role]
                verified=self._old_target_mount_handoff(role,previous['mounts'],identity['mounts'])
                if ({key: item['id'] for key, item in identity['networks'].items()}
                        != {key: item['id'] for key, item in previous['networks'].items()}):
                    return None
                handoffs.extend(verified)
                objects[role] = identity
                if role in HOST_FIELDS:
                    networks = row['NetworkSettings']['Networks']
                    service_networks = self.rendered()['services'][role]['networks']
                    if len(service_networks) != 1:
                        return None
                    network = self.rendered()['networks'][next(iter(service_networks))]['name']
                    connection = networks[network]
                    locations[role] = {'cid': row['Id'], 'network': network,
                        'network_id': connection['NetworkID'], 'host': connection['IPAddress'], 'port': 3306}
                    databases[role] = self._database_identity(role, row['Id'])
            return {'objects': objects, 'locations': locations, 'databases': databases,
                    **({'secret_handoffs':handoffs} if handoffs else {})}
        except (ReleaseError, ValueError, TypeError, KeyError):
            return None

    def assert_data(self, receipt):
        for role, identity in receipt['objects'].items():
            row = self._service(role)
            if container_identity(row) != identity or row['State'].get('Running') is not True:
                fail('LEGACY_DATA_IDENTITY_CHANGED')
            if role in HOST_FIELDS and self._database_identity(role, row['Id']) != receipt['databases'][role]:
                fail('LEGACY_DATABASE_IDENTITY_INVALID')

    def supersession_current_conditions(self):
        context = {**self.operation_context, 'migration_baseline': {
            'objects': self.operation_context['data_receipt']['objects']}}
        return self._conditional_current_conditions(context)

    def validate_startup_failure_evidence(self, boundary, *, require_stopped=True):
        """Recheck the three bounded pre-service failures against current F2 objects."""
        import io, tarfile
        from .application import _trusted_file
        failures = boundary.get('roles') if isinstance(boundary, Mapping) else None
        current = boundary.get('current_objects') if isinstance(boundary, Mapping) else None
        if not isinstance(failures, Mapping) or not isinstance(current, Mapping):
            fail('SUPERSESSION_STARTUP_EVIDENCE_INVALID')
        receipts = {}
        for role in D122_STARTUP_FAILURE_ROLES:
            failure = failures.get(role)
            expected = current.get(role)
            if not isinstance(failure, Mapping) or not isinstance(expected, Mapping):
                fail('SUPERSESSION_STARTUP_EVIDENCE_INVALID')
            row = self._service(role)
            identity = container_identity(row)
            if (
                identity != expected
                or identity.get('image_id') != failure.get('old_image_id')
                or identity.get('source_commit') != failure.get('old_source_commit')
                or require_stopped and not stopped_state(row)
            ):
                fail('SUPERSESSION_STARTUP_EVIDENCE_INVALID')
            images = {'api': 'sha256:ebd07cee1528bc6aa05bbacaf0b8e5d0f09bf61c11d268e42639e9a0e58471b9',
                      'sync-worker': 'sha256:ebd07cee1528bc6aa05bbacaf0b8e5d0f09bf61c11d268e42639e9a0e58471b9',
                      'gateway': 'sha256:dfeeebb62f9eeda7fbedfa818db09a6e2b81d411e4d1ce900d8b7e482a979725'}
            expected_script = '3dece946d39d478b224744680900032fc434d759f3146ee8a7e0dfeef1730183'
            if identity['image_id'] != images[role] or failure.get('script_sha256') != expected_script:
                fail('SUPERSESSION_STARTUP_EVIDENCE_INVALID')
            archive_raw = self.reader.run(['docker', 'cp', row['Id'] +
                ':/usr/local/bin/fe012-21-contract-preflight', '-'], timeout=30)
            if len(archive_raw) > 131072:
                fail('SUPERSESSION_STARTUP_SCRIPT_INVALID')
            try:
                with tarfile.open(fileobj=io.BytesIO(archive_raw), mode='r:') as archive:
                    members = archive.getmembers()
                    if len(members) != 1 or not members[0].isfile() or members[0].size != 34107:
                        fail('SUPERSESSION_STARTUP_SCRIPT_INVALID')
                    script = archive.extractfile(members[0]).read()
            except (tarfile.TarError, OSError, AttributeError):
                fail('SUPERSESSION_STARTUP_SCRIPT_INVALID')
            if sha256(script) != expected_script:
                fail('SUPERSESSION_STARTUP_SCRIPT_INVALID')
            log_path = _trusted_file(Path(failure.get('log_path', '')),
                                     code='SUPERSESSION_STARTUP_LOG_INVALID')
            log_raw = read_ordinary(log_path, private=True, expected_identity=failure['log_identity'])
            if (len(log_raw) > 262144 or sha256(log_raw) != failure.get('log_sha256')
                    or b'LAYOUT_PARENT_INVALID' not in log_raw or b'FE012_21_PREFLIGHT=PASS' in log_raw):
                fail('SUPERSESSION_STARTUP_LOG_INVALID')
            receipts[role] = {
                'container_id': row['Id'],
                'image_id': identity['image_id'],
                'source_commit': identity['source_commit'],
                'script_sha256': failure['script_sha256'],
                'log_sha256': sha256(log_raw),
                'log_identity': failure['log_identity'],
                'code': failure['code'],
                'before_service': failure['before_service'],
            }
        current = self.supersession_current_conditions()
        if current is None:
            fail('SUPERSESSION_CURRENT_CONDITIONS_INVALID')
        return {'roles': receipts, 'current_conditions': current}

    def validate_retained_data_compatibility(self, retained, data):
        """Derive compatibility from actual old/new definitions, not JSON claims."""
        from .config import SubprocessComposeRenderer, validate_rendered_runtime_secrets
        old_root = Path(self.plan.metadata['previous_version_root'])
        old_values = parse_env(read_ordinary(old_root / '.env', private=True).decode('utf-8'))
        old_rendered = SubprocessComposeRenderer(command_path=self.adapter.host_path).render_json(
            read_ordinary(old_root / 'docker-compose.yml', private=True).decode('utf-8'),
            old_values, project_directory=str(old_root))
        new_rendered = self.rendered()
        validate_rendered_runtime_secrets(old_rendered)
        validate_rendered_runtime_secrets(new_rendered)
        def image_ids(root):
            return {item['image']: item['image_id'] for item in
                    json.loads(read_ordinary(root / 'offline-images/MANIFEST.json'))}
        old_images, new_images = image_ids(old_root), image_ids(self.root)
        if retained.get('objects') != data.get('objects'):
            fail('SUPERSESSION_DATA_OBJECT_BINDING_INVALID')
        for role in DATA_ROLES:
            previous = old_rendered['services'][role]
            target = new_rendered['services'][role]
            row = self._service(role)
            if row['State'].get('Health', {}).get('Status') != 'healthy':
                fail('SUPERSESSION_DATA_HEALTH_CHANGED')
            old_id = old_images.get(previous['image'])
            new_id = new_images.get(target['image'])
            if not old_id or old_id != new_id or row['Image'] != old_id:
                fail('SUPERSESSION_DATA_DEFINITION_CHANGED')
            image = json.loads(self.reader.run(['docker', 'image', 'inspect', previous['image']]))[0]
            if image.get('Id') != old_id:
                fail('SUPERSESSION_DATA_DEFINITION_CHANGED')
            validate_container(row, role=role, project=self.plan.project,
                service=previous, rendered=old_rendered, image=image, cid=row['Id'])
            labels = row['Config'].get('Labels') or {}
            if (labels.get('com.docker.compose.project.working_dir') != str(old_root)
                    or labels.get('com.docker.compose.project.config_files') != str(old_root / 'docker-compose.yml')):
                fail('SUPERSESSION_DATA_CREATION_SOURCE_CHANGED')
            def semantic(service):
                result = dict(service)
                result['image'] = old_id
                result['labels'] = dict(result.get('labels') or {})
                # This is the one material SOURCE marker. All other service
                # fields, including Secret uses and environment, stay strict.
                result['labels'].pop('org.opencontainers.image.revision', None)
                return result
            if semantic(previous) != semantic(target):
                fail('SUPERSESSION_DATA_DEFINITION_CHANGED')
            for secret in previous.get('secrets', []):
                name = secret if isinstance(secret, str) else secret['source']
                if old_rendered['secrets'][name] != new_rendered['secrets'][name]:
                    fail('SUPERSESSION_DATA_SECRET_CHANGED')
            if old_rendered.get('networks') != new_rendered.get('networks'):
                fail('SUPERSESSION_DATA_NETWORK_CHANGED')
            if old_rendered.get('volumes') != new_rendered.get('volumes'):
                fail('SUPERSESSION_DATA_VOLUME_CHANGED')

    def _old_target_mount_handoff(self,role,previous,current):
        """Only an admitted G7 use may change its readonly Secret bind source."""
        from .application import _trusted_directory,_trusted_file
        from .core import file_identity as fd_identity
        from .config import read_runtime_secret
        from .locks import HeldLock
        def indexed(values):
            if not isinstance(values,list):fail('LEGACY_MOUNT_HANDOFF_INVALID')
            result={}
            for value in values:
                if (not isinstance(value,Mapping) or set(value)!={'type','source','target','rw'}
                        or value['type'] not in {'bind','volume','tmpfs'}
                        or not isinstance(value['source'],str) or value['type']!='tmpfs' and not value['source']
                        or not isinstance(value['target'],str) or not value['target'].startswith('/')
                        or type(value['rw']) is not bool or value['target'] in result):
                    fail('LEGACY_MOUNT_HANDOFF_INVALID')
                result[value['target']]=value
            return result
        old,new=indexed(previous),indexed(current)
        if set(old)!=set(new):fail('LEGACY_MOUNT_HANDOFF_INVALID')
        changed=[target for target in old if old[target]!=new[target]]
        if not changed:return []
        context=self.operation_context;high=self.operation_high
        if (os.name=='posix' and not isinstance(high,HeldLock) or high.kind!='high' or high.order!=1 or not high.active
                or str(high.path)!=context['high_lock_path']):fail('LEGACY_MOUNT_HANDOFF_PARENT_INVALID')
        high.assert_valid();_trusted_directory(self.registry)
        journal=read_private_json(_trusted_file(self.registry/'journal'/(self.plan.operation_id+'.json')))
        if (context['operation_id']!=self.plan.operation_id or journal['operation_id']!=self.plan.operation_id
                or journal['high_lock_path']!=str(high.path) or journal['plan']!=context['plan']
                or journal['migration_baseline']!=context['migration_baseline']
                or previous!=context['migration_baseline']['objects'][role]['mounts']):
            fail('LEGACY_MOUNT_HANDOFF_BASELINE_DRIFT')
        baseline=validate_secret_file_bindings(context['migration_baseline']['secret_file_bindings'])
        acceptance_path=_trusted_file(self.registry/'legacy-acceptance.json');accepted=read_private_json(acceptance_path)
        registration=read_private_json(_trusted_file(self.registry/'journal'/(operation_uuid(accepted['operation_id'])+'.json')))
        if (accepted.get('status')!='ACCEPTED' or accepted.get('source_commit')!=LEGACY_SOURCE
                or accepted.get('version_root')!=self.plan.metadata['previous_version_root']
                or registration.get('kind')!='legacy-register' or registration.get('status')!='COMMITTED'
                or registration.get('operation_id')!=accepted['operation_id']
                or registration.get('version_root')!=accepted['version_root']
                or registration.get('phase')!='REGISTERED' or registration.get('environment')!=self.plan.environment
                or registration.get('project')!=self.plan.project
                or accepted['sample']!=registration['sample']
                or accepted!=registration['targets']['legacy-acceptance.json']
                or read_ordinary(acceptance_path,private=True)!=canonical_bytes(accepted)
                or file_identity(acceptance_path)!=registration['published_identities']['legacy-acceptance.json']
                or baseline!=validate_secret_file_bindings(accepted['sample']['secret_file_bindings'])):
            fail('LEGACY_MOUNT_HANDOFF_REGISTRATION_INVALID')
        verified=[]
        for target in changed:
            before,after=old[target],new[target]
            uses=[item for item in baseline['bindings'] if item['role']==role and item['target']==target]
            if (len(uses)!=1 or before['type']!='bind' or after['type']!='bind'
                    or before['rw'] is not False or after['rw'] is not False):
                fail('LEGACY_MOUNT_HANDOFF_USE_INVALID')
            use=uses[0]
            # Path() removes only the producer's lexical '.'/separator form;
            # it does not follow symlinks or equate arbitrary mount sources.
            if (str(Path(before['source']))!=str(Path(use['source_path']))
                    or str(Path(after['source']))!=str(Path(use['approved_path']))
                    or self.values.get(use['source_key'])!=use['approved_path']):
                fail('LEGACY_MOUNT_HANDOFF_SOURCE_INVALID')
            approved=Path(use['approved_path']);source=Path(use['source_path'])
            kwargs={'logical_name':use['logical'],'role':role,'target':target}
            if use['relation']=='SAME_FILE':
                canonical=source.resolve(strict=True)
                if (canonical!=approved.resolve(strict=True) or fd_identity(source.stat())!=use['source_identity']):
                    fail('LEGACY_SECRET_SOURCE_DRIFT')
                value=read_runtime_secret(approved,expected_identity=use['approved_identity'],**kwargs);del value
                if (source.resolve(strict=True)!=canonical or fd_identity(source.stat())!=use['source_identity']):
                    fail('LEGACY_SECRET_SOURCE_DRIFT')
            else:
                first=read_runtime_secret(approved,expected_identity=use['approved_identity'],**kwargs)
                second=read_runtime_secret(source,expected_identity=use['source_identity'],**kwargs)
                equal=first==second;del first,second
                if not equal:fail('LEGACY_SECRET_COPY_DIFFERS')
                if fd_identity(source.lstat())!=use['source_identity']:fail('LEGACY_SECRET_SOURCE_DRIFT')
            if fd_identity(approved.lstat())!=use['approved_identity']:fail('LEGACY_SECRET_SOURCE_DRIFT')
            high.assert_valid();verified.append(dict(use))
        return verified

    def database_gates(self, plan, data, baseline):
        gates = {}
        for role in ('backend', 'gateway'):
            gate = subprocess.run([str(self.root / 'scripts/fe012-21-contract-preflight.sh'), 'SERVICE', '--host-preflight'],
                cwd=self.root, env=self.adapter._h_env(role), stdin=subprocess.DEVNULL,
                capture_output=True, timeout=90, check=False)
            gates[role + '_h'] = (gate.returncode == 0 and
                ('FE012_21_PREFLIGHT=PASS MODE=SERVICE SCOPE=HOST_SCHEMA ROLE=' + role).encode() in gate.stdout.splitlines())
        fingerprint = guac_fingerprint(self.reader, data['objects']['guac-db']['id'], self.values)
        gates.update(guac_auth=True, guac_schema=fingerprint == baseline['guac_schema_sha256'])
        return gates

    def confirm_writers(self, intent):
        try:
            objects = {}
            for role in WRITERS:
                row = self._service(role)
                if (row['State'].get('Running') is not True
                        or (self.rendered()['services'][role].get('healthcheck')
                            and row['State'].get('Health', {}).get('Status') != 'healthy')):
                    return None
                objects[role] = container_identity(row)
            return objects
        except (ReleaseError, ValueError, TypeError, KeyError):
            return None

    def _require_low(self, low, expected_path=None):
        from .locks import HeldLock
        if (not isinstance(low,HeldLock) or not low.active or low.kind!='control' or low.order!=2
                or (expected_path is not None and str(low.path)!=expected_path)):
            fail('CONTROL_LOCK_REQUIRED')
        low.assert_valid()

    def _control_off_under_low(self, low, data):
        self._require_low(low)
        self.assert_data(data)
        # Same disabled/drained facts as control.py drain_snapshot, using the
        # original mysql read-only client. Expired well-formed owner claims are
        # preserved. No full root command can reacquire/unlock this held low FD.
        cid=data['objects']['app-mysql']['id']
        pending=('pending_instance_id','pending_generation','pending_owner_hash',
                 'pending_binding_revision','pending_binding_hash','pending_deadline')
        query=("SELECT enabled,time_block,"
            "IF(owner_hash IS NULL AND claim_until IS NULL,1,IF(REGEXP_LIKE(owner_hash,'^[0-9a-f]{64}$','c') AND claim_until IS NOT NULL AND claim_until<=UTC_TIMESTAMP(6),1,0)),"
            "IF("+' AND '.join(name+' IS NULL' for name in pending)+",1,0),"
            "IF(circuit_until IS NULL OR circuit_until<=UTC_TIMESTAMP(6),1,0) FROM proxmox_refresh_control WHERE id=1;")
        raw=self.reader.run(['docker','exec',cid,'sh','-c',
            'export MYSQL_PWD="$(cat /run/secrets/app_db_password)"; exec mysql --protocol=TCP --host=127.0.0.1 --batch --skip-column-names "$@"',
            'remoteops-control-read','--user='+self.values['APP_MYSQL_USER'],
            '--database='+self.values['APP_MYSQL_DATABASE'],'--execute='+query],timeout=30)
        if raw.strip()!=b'0\t0\t1\t1\t1':
            fail('LEGACY_CONTROL_DRAIN_UNCONFIRMED')
        gate=Path('/var/lib/remote-ops/proxmox-refresh-control/inflight.json')
        from .application import _trusted_directory
        for directory in (gate.parent.parent,gate.parent):
            if directory.exists():_trusted_directory(directory)
        if gate.exists() or gate.is_symlink():
            fail('LEGACY_CONTROL_INFLIGHT')
        low.assert_valid()
        return {'db_enabled':False,'admission':False,'inflight':False,'drain_confirmed':True}

    def _worker_ids(self):
        raw=self.reader.run(['docker','ps','-aq','--no-trunc','--filter',
            'label=com.docker.compose.project='+self.plan.project,'--filter',
            'label=com.docker.compose.service=proxmox-refresh-worker']).decode('ascii').splitlines()
        if any(not re.fullmatch(r'[0-9a-f]{64}',value) for value in raw) or len(raw)>1:
            fail('LEGACY_WORKER_IDENTITY_INVALID')
        return raw

    def validate_stage_worker(self, plan, intent, low):
        self._require_low(low,intent['control_lock_path'])
        self.before_action()
        self._control_off_under_low(low,intent['data_receipt'])
        ids=self._worker_ids()
        previous=intent['previous']
        stop_receipt={'id':None,'state':'NONE','running':False,'pid':0}
        if previous.get('absent') is True:
            if ids:fail('LEGACY_WORKER_IDENTITY_INVALID')
        else:
            if ids!=[previous['id']]:fail('LEGACY_WORKER_IDENTITY_INVALID')
            row=self._row(previous['id'])
            state=row['State']
            if (container_identity(row)!=previous or state.get('Status') not in {'created','exited'}
                    or state.get('Running') is not False or state.get('Pid')!=0
                    or state.get('Paused',False) is not False or state.get('Restarting',False) is not False):
                fail('LEGACY_WORKER_NOT_STOPPED')
            stop_receipt={'id':row['Id'],'state':state['Status'],'running':state['Running'],
                          'pid':state['Pid'],'exit_code':state.get('ExitCode'),
                          'normal_exit':state.get('ExitCode')==0,
                          'conditional_stop':state.get('ExitCode')==137}
        if (sha256(read_ordinary(self.root/'.env',private=True))!=intent['env_sha256']
                or sha256(read_ordinary(self.root/'docker-compose.yml',private=True))!=intent['compose_sha256']):
            fail('LEGACY_DERIVATION_EXTERNAL_DRIFT')
        low.assert_valid()
        return {'old_stop':stop_receipt,'control_off':True,'target_verified':True}

    def stage_worker(self, plan, intent, low):
        from .owner import ActionOutcome
        self.validate_stage_worker(plan,intent,low)
        # up --no-start is the bounded create/recreate form. --no-deps prevents
        # touching the data/other writer roles, even when Compose knows depends_on.
        self.reader.run(['docker','compose','--project-name',plan.project,'--project-directory',plan.version_root,
            '--env-file',str(self.root/'.env'),'-f',str(self.root/'docker-compose.yml'),
            'up','--no-start','--force-recreate','--no-deps','--no-build','--pull','never',
            'proxmox-refresh-worker'],timeout=120)
        low.assert_valid()
        return ActionOutcome('PASS','LEGACY_WORKER_CREATED')

    def _worker_receipt(self, row, *, created):
        state=row['State']
        if (row['Config']['Labels'].get('org.opencontainers.image.revision')!=self.plan.source_commit
                or state.get('Paused',False) is not False or state.get('Restarting',False) is not False):
            fail('LEGACY_WORKER_IDENTITY_INVALID')
        if created:
            if (state.get('Status')!='created' or state.get('Running') is not False
                    or type(state.get('Pid')) is not int or state['Pid']!=0
                    or not str(state.get('StartedAt','')).startswith('0001-01-01T00:00:00')
                    or row.get('RestartCount')!=0):
                fail('LEGACY_WORKER_NOT_UNSTARTED')
        elif (state.get('Status')!='running' or state.get('Running') is not True
                or type(state.get('Pid')) is not int or state['Pid']<=0
                or state.get('Health',{}).get('Status')!='healthy'):
            fail('LEGACY_WORKER_RUNNING_UNVERIFIED')
        networks={}
        for name in row['NetworkSettings']['Networks']:
            physical=json.loads(self.reader.run(['docker','network','inspect',name]))
            if len(physical)!=1 or physical[0]['Name']!=name:
                fail('LEGACY_PHYSICAL_RESOURCE_INVALID')
            networks[name]=physical[0]['Id']
        return {'object':container_identity(row),'physical_networks':networks,
                'source_commit':self.plan.source_commit,'version_root':self.plan.version_root,
                'revision':self.plan.target_revision,'state':state['Status'],'running':state['Running'],
                'pid':state['Pid'],'started_at':state['StartedAt'],'restart_count':row.get('RestartCount'),
                'never_started':created}

    def confirm_worker(self, intent, low):
        try:
            self._require_low(low,intent['control_lock_path'])
            control=self._control_off_under_low(low,intent['data_receipt'])
            row=self._service('proxmox-refresh-worker')
            receipt=self._worker_receipt(row,created=True)
            previous=intent['previous']
            if not previous.get('absent'):
                if row['Id']==previous['id']:return None
                old=self.reader.run(['docker','ps','-aq','--no-trunc','--filter','id='+previous['id']]).strip()
                if old:return None
                handoffs=self._old_target_mount_handoff('proxmox-refresh-worker',previous['mounts'],receipt['object']['mounts'])
                if (receipt['physical_networks']!=
                        {name:value['id'] for name,value in previous['networks'].items()}):
                    return None
                if handoffs:receipt['secret_handoffs']=handoffs
            receipt.update(previous=previous,control=control,data_receipt=intent['data_receipt'])
            low.assert_valid()
            return receipt
        except (ReleaseError,ValueError,TypeError,KeyError):
            return None

    def assert_staged_worker(self, receipt, low):
        self._require_low(low)
        self._control_off_under_low(low,receipt['data_receipt'])
        current=self._worker_receipt(self._service('proxmox-refresh-worker'),created=True)
        if any(current[key]!=receipt[key] for key in current):
            fail('LEGACY_STAGED_WORKER_DRIFT')

    def final_worker(self, staged, enabled):
        current=self._worker_receipt(self._service('proxmox-refresh-worker'),created=not enabled)
        if current['physical_networks']!=staged['physical_networks'] or current['object']['mounts']!=staged['object']['mounts']:
            fail('LEGACY_FINAL_WORKER_DRIFT')
        if not enabled and current['object']!=staged['object']:
            fail('LEGACY_FINAL_WORKER_DRIFT')
        if enabled and current['object']['id']!=staged['object']['id']:
            if self.reader.run(['docker','ps','-aq','--no-trunc','--filter','id='+staged['object']['id']]).strip():
                fail('LEGACY_EXTRA_WORKER_OBJECT')
        return current

    def assert_final_worker(self, receipt, enabled):
        current=self._worker_receipt(self._service('proxmox-refresh-worker'),created=not enabled)
        if current!=receipt:
            fail('LEGACY_FINAL_WORKER_DRIFT')
