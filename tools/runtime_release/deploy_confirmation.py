"""Adopt completed ordinary native actions, using private immutable witnesses.

This module has no action dispatcher. Its external reads use the normal target
adapter and fixed Docker/SQL queries. Business material and controller code have
separate approved identities; neither identity is inferred from current health.
"""
from __future__ import annotations

import json
import os
import re
import stat
import sys
import time
import uuid
from pathlib import Path

from .core import ReleaseError, atomic_write, canonical_bytes, read_ordinary, sha256
from .locks import DEFAULT_CONTROL_LOCK_PATH

CONTRACT = 'ORDINARY_DEPLOY_NATIVE_SUCCESS_V1'
FIVE = ('source_verified', 'images_verified', 'schema_verified', 'dependencies_verified', 'healthy')
DATA = {'app-mysql', 'gateway-db', 'guac-db', 'guacd'}


def require(condition, code):
    if not condition:
        raise ReleaseError(code)


def exact(value, keys):
    require(type(value) is dict and set(value) == set(keys), 'DEPLOY_CONFIRM_SHAPE_INVALID')


def decode(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, 'DEPLOY_CONFIRM_DUPLICATE_KEY')
            result[key] = value
        return result
    try:
        return json.loads(raw, object_pairs_hook=pairs)
    except (ValueError, UnicodeError):
        raise ReleaseError('DEPLOY_CONFIRM_JSON_INVALID') from None


def directory(path, *, private=False):
    from .application import _trusted_directory
    path = Path(path)
    _trusted_directory(path)
    require(path.resolve() == path, 'DEPLOY_CONFIRM_PATH_INVALID')
    if private:
        require(stat.S_IMODE(path.stat().st_mode) == 0o700, 'DEPLOY_CONFIRM_DIRECTORY_MODE')
    return path


def read(path, *, private=True):
    path = Path(path)
    directory(path.parent)
    require(path.is_absolute() and path.resolve() == path, 'DEPLOY_CONFIRM_PATH_INVALID')
    require(path.lstat().st_size <= 8 * 1024 * 1024, 'DEPLOY_CONFIRM_INPUT_TOO_LARGE')
    return read_ordinary(path, private=private)


def reference(value, expected=None, *, private=True, absent=False):
    exact(value, {'path', 'sha256'})
    require(type(value['path']) is str and (expected is None or value['path'] == str(expected)),
            'DEPLOY_CONFIRM_REFERENCE_SCOPE')
    path = Path(value['path'])
    if absent and value['sha256'] is None:
        directory(path.parent)
        require(not os.path.lexists(path), 'DEPLOY_CONFIRM_BASE_CHANGED')
        return None
    require(type(value['sha256']) is str and re.fullmatch('[0-9a-f]{64}', value['sha256']),
            'DEPLOY_CONFIRM_HASH_INVALID')
    raw = read(path, private=private)
    require(sha256(raw) == value['sha256'], 'DEPLOY_CONFIRM_HASH_CHANGED')
    return raw


def caller():
    return {'pid': os.getpid(), 'pid_starttime': Path('/proc/self/stat').read_text().rsplit(')', 1)[1].split()[19],
            'boot_id': Path('/proc/sys/kernel/random/boot_id').read_text().strip()}


def ended(value):
    exact(value, {'pid', 'pid_starttime', 'boot_id'})
    require(type(value['pid']) is int and value['pid'] > 0 and type(value['pid_starttime']) is str
            and value['pid_starttime'].isdigit() and value['boot_id'] == caller()['boot_id'],
            'DEPLOY_CONFIRM_CALLER_INVALID')
    path = Path('/proc') / str(value['pid']) / 'stat'
    require(not path.exists() or path.read_text().rsplit(')', 1)[1].split()[19] != value['pid_starttime'],
            'DEPLOY_CONFIRM_CALLER_LIVE')


DB_READ = '''import json
from sqlalchemy import text
from app.cli import _control_session_factory
engine,sessions=_control_session_factory()
try:
 with sessions() as s:
  s.execute(text('SET TRANSACTION READ ONLY'))
  q={
   'head':'SELECT version_num FROM alembic_version',
   'slots':'SELECT COUNT(*) FROM workspace_lease_slots',
   'leases':"SELECT COUNT(*) FROM workspace_leases WHERE status IS NULL OR BINARY status NOT IN ('RELEASED','EXPIRED','FORCE_RELEASED')",
   'sessions':'SELECT COUNT(*) FROM remote_sessions WHERE disconnected_at IS NULL',
   'launches':"SELECT COUNT(*) FROM guacamole_launch_intents WHERE status IS NULL OR BINARY status NOT IN ('FAILED','EXPIRED')",
   'claims':"SELECT COUNT(*) FROM guacamole_launch_claims WHERE state IS NULL OR BINARY state IN ('COMMITTED','CONSUMED') OR (BINARY state='AUTHORIZED' AND (claim_expires_at IS NULL OR claim_expires_at>UTC_TIMESTAMP(6))) OR BINARY state NOT IN ('AUTHORIZED','COMMITTED','CONSUMED','CANCELLED')",
   'revokes':"SELECT COUNT(*) FROM guacamole_revoke_outbox WHERE status IS NULL OR BINARY status<>'SUCCEEDED'",
   'transfers':"SELECT COUNT(*) FROM file_transfer_records WHERE status IS NULL OR BINARY status NOT IN ('COMPLETED','FAILED','CANCELLED')",
   'transfer_outbox':"SELECT COUNT(*) FROM file_transfer_outbox WHERE status IS NULL OR BINARY status<>'DELIVERED'",
   'sync_pending':"SELECT COUNT(*) FROM sync_runs WHERE status IS NULL OR BINARY status NOT IN ('SUCCEEDED','PARTIAL','SOURCE_UNAVAILABLE','FAILED')",
   'onboarding_operations':'SELECT COUNT(*) FROM resource_onboarding_operations',
   'idle_fence':"SELECT COUNT(*) FROM guacamole_maintenance_fence WHERE scope='GLOBAL' AND holder_operation_id IS NULL AND phase='IDLE' AND generation=0"}
  counts={k:s.execute(text(v)).scalar_one() for k,v in q.items()}
  bindings=[dict(r) for r in s.execute(text("SELECT HEX(id) AS id, HEX(pool_id) AS pool_id, HEX(dedicated_environment_id) AS dedicated_environment_id, proxmox_node, proxmox_vm_id, guacamole_connection_id, compatibility_key, status, registration_source_marker FROM workspace_instances ORDER BY id")).mappings()]
  s.rollback();print(json.dumps({'counts':counts,'bindings':bindings},sort_keys=True))
finally:engine.dispose()
'''


class DeployConfirmation:
    def __init__(self, app, approval):
        require(os.name == 'posix' and os.geteuid() == 0 and sys.flags.isolated and sys.flags.dont_write_bytecode,
                'DEPLOY_CONFIRM_ISOLATED_ROOT_REQUIRED')
        self.app, self.engine = app, app.engine
        path = Path(approval)
        directory(path.parent, private=True)
        self.raw = read(path)
        self.a = decode(self.raw)
        exact(self.a, {'contract', 'operation_id', 'environment', 'registry_root', 'business_source',
                       'controller', 'parent', 'plan', 'cli_caller', 'cli_exit', 'current', 'owner', 'active',
                       'source_env', 'target_env', 'target_compose', 'host', 'materials', 'containers',
                       'bindings', 'catalog', 'profile', 'hmac', 'native_files'})
        require(self.a['contract'] == CONTRACT, 'DEPLOY_CONFIRM_CONTRACT_INVALID')
        host = decode(reference(self.a['host'], app.registry_root / 'host-runtime.json'))
        require(type(host.get('python')) is str and Path(host['python']).is_absolute()
                and Path(sys.executable).resolve() == Path(host['python']).resolve(), 'DEPLOY_CONFIRM_PYTHON_SCOPE')
        read(Path(host['python']).resolve(), private=False)
        # The approved manifest binds complete Git blob bytes/modes, including
        # the normal source entry and every imported SDK module. No env import.
        controller = self.a['controller']
        exact(controller, {'controller_root', 'controller_source', 'controller_manifest', 'controller_manifest_sha256'})
        require(all(type(v) is str for v in controller.values()), 'DEPLOY_CONFIRM_CONTROLLER_SCOPE')
        manifest = decode(read(controller['controller_manifest'], private=False))
        exact(manifest, {'source', 'files'})
        require(type(manifest['files']) is list, 'DEPLOY_CONFIRM_CONTROLLER_SCOPE')
        for row in manifest['files']:
            exact(row, {'path', 'mode', 'bytes', 'sha256', 'git_blob'})
            require(type(row['bytes']) is int and row['bytes'] >= 0
                    and all(type(row[k]) is str for k in ('path', 'mode', 'sha256', 'git_blob')),
                    'DEPLOY_CONFIRM_CONTROLLER_SCOPE')
        from .source_material import verify_controller_source
        root = verify_controller_source(controller)
        require(root / 'tools/runtime_release/deploy_confirmation.py' == Path(__file__).resolve(),
                'DEPLOY_CONFIRM_CONTROLLER_SCOPE')
        for name, module in tuple(sys.modules.items()):
            if name == 'runtime_release' or name.startswith('runtime_release.'):
                require(Path(module.__file__).resolve().is_relative_to(root / 'tools/runtime_release'),
                        'DEPLOY_CONFIRM_MODULE_SCOPE')

    def _native(self, context, plan):
        engine, a = self.engine, self.a
        parent = engine._journal_path(plan.operation_id)
        base = parent.with_suffix('')
        inventory = {}
        captures = directory(base / 'native-control-captures', private=True)
        actions, completed_at = {}, 0
        for capture in captures.iterdir():
            directory(capture, private=True)
            require(str(uuid.UUID(capture.name)) == capture.name, 'DEPLOY_CONFIRM_CAPTURE_ID')
            require({p.name for p in capture.iterdir()} == {'intent.json', 'outcome.json', 'stdout.private', 'stderr.private'},
                    'DEPLOY_CONFIRM_CAPTURE_COUNT')
            raw = {p.name: read(p) for p in capture.iterdir()}
            inventory.update({str((capture / name).relative_to(base)): sha256(data) for name, data in raw.items()})
            intent, outcome = decode(raw['intent.json']), decode(raw['outcome.json'])
            exact(intent, {'argv', 'action', 'root', 'actual_script', 'actual_script_sha256', 'interpreter',
                           'host_runtime', 'exec_continuation', 'native_controller_binding', 'parent_journal',
                           'parent_sha256', 'source_commit', 'plan_sha256', 'phase', 'high_lock_path',
                           'control_lock_path', 'parent_fd', 'issued_at_ns'})
            exact(outcome, {'status', 'code', 'fields', 'exit', 'timeout', 'stdout_sha256', 'stderr_sha256',
                            'stdout_path', 'stderr_path', 'parent_journal', 'ended_at_ns', 'interpreter',
                            'host_runtime', 'exec_continuation'})
            action = intent['action']
            require(action in {'disable', 'enable'} and action not in actions, 'DEPLOY_CONFIRM_CAPTURE_COUNT')
            root = Path(plan.metadata['previous_version_root'] if action == 'disable' else plan.version_root)
            adapter, project = self.app._build_adapter(root)
            identity = adapter.native_execution_identity()
            script = root / 'scripts/proxmox-refresh-control.sh'
            require(project == plan.project and intent['root'] == str(root)
                    and intent['actual_script'] == str(script)
                    and intent['actual_script_sha256'] == sha256(read(script, private=False))
                    and intent['interpreter'] is None and outcome['interpreter'] is None
                    and intent['native_controller_binding'] == '' and intent['exec_continuation'] is None
                    and outcome['exec_continuation'] is None
                    and intent['host_runtime'] == outcome['host_runtime'] == identity['host_runtime']
                    and identity['interpreter'] is None, 'DEPLOY_CONFIRM_EXECUTOR_SCOPE')
            fd = intent['parent_fd']
            require(type(fd) is int and fd >= 0
                    and intent['argv'] == [str(script), action, '--reason',
                        'MAINTENANCE_DISABLE' if action == 'disable' else 'ACTIVATION_BEGIN',
                        '--parent-fd', str(fd), '--parent-journal', str(parent)]
                    and intent['parent_journal'] == outcome['parent_journal'] == str(parent)
                    and intent['source_commit'] == plan.source_commit
                    and intent['plan_sha256'] == sha256(canonical_bytes(plan.as_dict()))
                    and type(intent['parent_sha256']) is str and re.fullmatch('[0-9a-f]{64}', intent['parent_sha256'])
                    and intent['high_lock_path'] == context['high_lock_path'] == str(engine.high_lock_path)
                    and intent['control_lock_path'] == str(DEFAULT_CONTROL_LOCK_PATH)
                    and intent['phase'] == ('MAINTENANCE' if action == 'disable' else 'ACTIVE_SELECTED')
                    and type(intent['issued_at_ns']) is int and type(outcome['ended_at_ns']) is int
                    and outcome['ended_at_ns'] >= intent['issued_at_ns'], 'DEPLOY_CONFIRM_CAPTURE_SCOPE')
            fields = {}
            for line in raw['stdout.private'].decode('utf-8').splitlines():
                if not line.strip():
                    continue
                key, separator, value = line.partition(':')
                key, value = key.strip(), value.strip()
                require(separator and key not in fields and value, 'DEPLOY_CONFIRM_RAW_PROTOCOL')
                fields[key] = value
            expected = {'RESULT': 'PASS', 'CODE': 'ENABLE_CONFIRMED' if action == 'enable' else 'DISABLE_DRAIN_CONFIRMED',
                        'FENCE_STATE': 'CONFIRMED_TRUE' if action == 'enable' else 'CONFIRMED_FALSE',
                        'DRAIN_STATE': 'NOT_ATTEMPTED' if action == 'enable' else 'CONFIRMED', 'RESIDUAL_PRESENT': 'false'}
            require(set(fields) == set(expected) | {'CONTROL_CODE'}
                    and all(fields[k] == v for k, v in expected.items())
                    and fields['CONTROL_CODE'] in {'CONTROL_CHANGED', 'CONTROL_NOOP', 'CONTROL_ALREADY_ENABLED'}
                    and fields == outcome['fields'] and outcome['code'] == fields['CODE']
                    and outcome['status'] == 'PASS' and type(outcome['exit']) is int and outcome['exit'] == 0
                    and outcome['timeout'] is False, 'DEPLOY_CONFIRM_NATIVE_NOT_PASS')
            for stream in ('stdout', 'stderr'):
                require(outcome[stream + '_path'] == str(capture / (stream + '.private'))
                        and outcome[stream + '_sha256'] == sha256(raw[stream + '.private']), 'DEPLOY_CONFIRM_RAW_CHANGED')
            actions[action] = capture.name
            completed_at = max(completed_at, outcome['ended_at_ns'])
        require(set(actions) == {'enable', 'disable'}, 'DEPLOY_CONFIRM_CAPTURE_COUNT')
        intents, receipts = context.get('service_action_intents'), context.get('service_action_receipts')
        require(type(intents) is list and type(receipts) is list and len(intents) == len(receipts) == 1
                and context.get('service_action_evidence_required') is True
                and engine.service_receipt_evidence(plan.operation_id), 'DEPLOY_CONFIRM_SERVICE_UNCONFIRMED')
        receipt = receipts[0]
        require(receipt['status'] == 'PASS' and type(receipt['exit']) is int and receipt['exit'] == 0
                and receipt['timeout'] is False, 'DEPLOY_CONFIRM_UP_NOT_PASS')
        target = self.app._target_adapter(plan)
        expected_argv = [target.docker, 'compose', '--project-name', plan.project, '--project-directory', plan.version_root,
                         '--env-file', str(Path(plan.version_root) / '.env'), '-f', str(Path(plan.version_root) / 'docker-compose.yml'),
                         'up', '-d', '--wait', '--wait-timeout', '180', '--pull', 'never', '--no-build', '--no-deps', *plan.services]
        require(receipt['argv'] == intents[0]['argv'] == expected_argv, 'DEPLOY_CONFIRM_UP_SCOPE')
        # The original producer creates this intermediate with mkdir(parents),
        # so its mode can be 0755 under a 022 umask. The operation ancestor is
        # private, the call leaf is 0700, and every raw file remains 0600.
        service_root = directory(base / 'service-calls')
        require({p.name for p in service_root.iterdir()} == {receipt['call_id']}, 'DEPLOY_CONFIRM_SERVICE_COUNT')
        call_root = directory(service_root / receipt['call_id'], private=True)
        require({p.name for p in call_root.iterdir()} == {'stdout.bin', 'stderr.bin'}, 'DEPLOY_CONFIRM_SERVICE_COUNT')
        for stream in ('stdout', 'stderr'):
            path = call_root / (stream + '.bin')
            require(receipt[stream + '_path'] == str(path), 'DEPLOY_CONFIRM_UP_SCOPE')
            data = read(path)
            require(type(receipt[stream + '_length']) is int and len(data) == receipt[stream + '_length']
                    and sha256(data) == receipt[stream + '_sha256'], 'DEPLOY_CONFIRM_RAW_CHANGED')
            inventory[str(path.relative_to(base))] = sha256(data)
        require(type(a['native_files']) is dict and inventory == a['native_files'], 'DEPLOY_CONFIRM_NATIVE_CHANGED')
        return {'captures': actions, 'files': inventory, 'service_call_id': receipt['call_id'],
                'original_native_status': 'PASS', 'original_up_exit': 0, 'native_completed_at_ns': completed_at}

    def _fresh(self, plan, context):
        from .config import RUNTIME_ROLE_NAMES
        from .legacy import MigrationRuntime
        a, app = self.a, self.app
        root = Path(plan.version_root)
        exact(a['materials'], {'version', 'manifest', 'images', 'jar'})
        version = decode(reference(a['materials']['version'], root / 'VERSION.json', private=False))
        reference(a['materials']['manifest'], root / 'MANIFEST-SHA256.txt', private=False)
        images = decode(reference(a['materials']['images'], root / version['image_manifest']['path'], private=False))
        jar = reference(a['materials']['jar'], root / version['jar']['path'], private=False)
        require(version['source_commit'] == plan.source_commit and len(images) == 8
                and all(row['source_commit'] == plan.source_commit for row in images)
                and sha256(jar) == version['jar']['sha256'], 'DEPLOY_CONFIRM_MATERIAL_SCOPE')
        base = app.store.read_revision(plan.base_revision)
        target = app.store.read_revision(plan.target_revision)
        app.material_verifier(Path(base.source.version_root), expected_source=base.source.source_commit)
        source_version = decode(read(Path(base.source.version_root) / 'VERSION.json', private=False))
        require(source_version['required_db_schemas'] == version['required_db_schemas'], 'DEPLOY_CONFIRM_SCHEMA_TRANSITION')
        from .config import parse_env, CONTROLLED_CAPABILITY_KEY
        require(parse_env(reference(a['source_env'], Path(base.source.version_root) / '.env').decode())
                [CONTROLLED_CAPABILITY_KEY] == 'true', 'DEPLOY_CONFIRM_OFF_NOT_SUPPORTED')
        require(sha256(reference(a['target_env'], root / '.env')) == plan.metadata['target_env_sha256']
                and sha256(reference(a['target_compose'], root / 'docker-compose.yml')) == plan.metadata['target_compose_sha256'],
                'DEPLOY_CONFIRM_TARGET_FILES')
        reference(a['host'], app.registry_root / 'host-runtime.json')
        adapter = app._target_adapter(plan)
        validation = adapter.validate_deployment(plan, 'after')
        require(validation.status == 'PASS' and all(validation.fields.get(k) is True for k in FIVE),
                'DEPLOY_CONFIRM_AFTER_UNVERIFIED')
        external = MigrationRuntime(adapter, plan, app.registry_root)
        reader = external.reader
        ids = reader.run(['docker', 'ps', '-aq', '--no-trunc', '--filter', 'label=com.docker.compose.project=' + plan.project]).decode().split()
        require(ids and len(ids) == len(set(ids)) and all(re.fullmatch('[0-9a-f]{64}', x) for x in ids), 'DEPLOY_CONFIRM_OBJECT_IDS')
        rows = decode(reader.run(['docker', 'inspect', *ids]))
        require(type(rows) is list and {r['Id'] for r in rows} == set(ids) and len(rows) == len(ids), 'DEPLOY_CONFIRM_OBJECT_IDS')
        def running(objects):
            roles = {}
            for row in objects:
                if row['State']['Running'] is True:
                    labels = row['Config']['Labels']
                    role = labels['com.docker.compose.service']
                    require(labels['com.docker.compose.project'] == plan.project and role not in roles, 'DEPLOY_CONFIRM_ROLE_SET')
                    roles[role] = row
            return roles
        before = running(decode(reference(a['containers'])))
        live = running(rows)
        require(set(live) == set(before) == set(RUNTIME_ROLE_NAMES), 'DEPLOY_CONFIRM_ROLE_SET')
        mounts = lambda row: sorted(canonical_bytes(m) for m in row['Mounts'])
        for role in DATA:
            require(all(live[role][k] == before[role][k] for k in ('Id', 'Created'))
                    and mounts(live[role]) == mounts(before[role]), 'DEPLOY_CONFIRM_DATA_CHANGED')
        for role in set(live) - DATA:
            row = live[role]
            require(row['Image'] in {i['image_id'] for i in images}
                    and row['Config']['Labels']['com.docker.compose.project.working_dir'] == plan.version_root,
                    'DEPLOY_CONFIRM_APP_SCOPE')
        api = external._service('api')
        db = decode(reader.run(['docker', 'exec', api['Id'], '/usr/local/bin/remote-ops-runtime-env', 'python', '-c', DB_READ], timeout=30))
        exact(db, {'counts', 'bindings'})
        exact(db['counts'], {'head', 'idle_fence', 'slots', 'leases', 'sessions', 'launches', 'claims', 'revokes',
                             'transfers', 'transfer_outbox', 'sync_pending', 'onboarding_operations'})
        heads = {row['service']: row['heads'] for row in version['required_db_schemas']}
        require(heads['backend'] == [db['counts']['head']] and type(db['counts']['idle_fence']) is int
                and db['counts']['idle_fence'] == 1 and all(type(v) is int and v == 0 for k, v in db['counts'].items()
                    if k not in {'head', 'idle_fence'}), 'DEPLOY_CONFIRM_ACTIVITY_OR_FENCE')
        require(type(db['bindings']) is list and db['bindings'] == decode(reference(a['bindings'])), 'DEPLOY_CONFIRM_BINDINGS_CHANGED')
        catalog = Path(target.values['GUACAMOLE_CONNECTION_CATALOG_HOST_PATH'])
        reference(a['catalog'], catalog if catalog.is_absolute() else root / catalog)
        profile = decode(reference(a['profile']))
        jobs = directory(profile['job_root'], private=True)
        reference(a['hmac'], jobs / 'hmac.key')
        require(not [p for p in jobs.iterdir() if p.name not in {'hmac.key', 'worker.lock'}], 'DEPLOY_CONFIRM_ROOT_JOB_PRESENT')
        projections = [revision.values.get('APP_REGISTRATION_SOURCE_JSON') for revision in (base, target)]
        if any(projections):
            sources = [decode(value) for value in projections]
            require(all(source['state'] == 'STAGED' for source in sources), 'DEPLOY_CONFIRM_REGISTRATION_STATE')
            require(sources[0]['declarations'] == sources[1]['declarations'], 'DEPLOY_CONFIRM_DECLARATIONS_CHANGED')
        from .c2_config import validate_proof
        from .c2_producer import verify_api_projection
        validate_proof(target.values, environment=app.environment, version_root=root, source_commit=plan.source_commit,
                       pve_host_mapping=target.pve_host_mapping, live=True, runtime_root=root)
        verify_api_projection(root, plan.project, target.values, plan.source_commit)
        observed = adapter.observe()
        require(observed.env_enabled is True and observed.db_enabled is True and observed.admission is True
                and observed.inflight is False and observed.worker_state in {'RUNNING', 'ENABLED'}, 'DEPLOY_CONFIRM_ON_UNVERIFIED')
        self.engine.adapter = adapter
        return {'after': dict(validation.fields), 'observed': dict(observed.__dict__),
                'four_data_equal': True, 'bindings_equal': True, 'activity': db['counts']}

    def verify(self, context, plan, high, *, terminal):
        high.assert_valid()
        a, engine, app = self.a, self.engine, self.app
        require(plan.operation_id == context['operation_id'] == a['operation_id']
                and str(uuid.UUID(plan.operation_id)) == plan.operation_id
                and context['kind'] == plan.kind == 'deploy'
                and context.get('target_revision') == plan.target_revision
                and context.get('admission_before') is True
                and context['environment'] == a['environment'] == plan.environment == app.environment
                and a['registry_root'] == str(app.registry_root)
                and a['business_source'] == plan.source_commit
                and plan.metadata.get('profile') == 'ordinary' and not plan.metadata.get('schema_transition')
                and plan.base_revision and plan.final_state == 'preserve' and set(plan.need_drain) == {'pve'},
                'DEPLOY_CONFIRM_SCOPE_INVALID')
        engine._validate_plan(plan)
        self.destination = engine._journal_path(plan.operation_id).with_suffix('') / 'native-success-confirmation'
        binding = {'contract': CONTRACT, 'approval_sha256': sha256(self.raw), 'controller': a['controller'],
                   'operation_id': plan.operation_id, 'business_source': plan.source_commit,
                   'original_parent_sha256': a['parent']['sha256'], 'plan_sha256': sha256(canonical_bytes(plan.as_dict()))}
        original = reference(a['parent'])
        require(Path(a['parent']['path']) != engine._journal_path(plan.operation_id), 'DEPLOY_CONFIRM_IMMUTABLE_PARENT_REQUIRED')
        original_context = decode(original)
        bound_plan = decode(reference(a['plan']))
        require(bound_plan.get('operation_plan', bound_plan) == plan.as_dict()
                and original_context['plan'] == plan.as_dict() and original_context['operation_id'] == plan.operation_id
                and original_context['status'] == original_context['phase'] == 'UNKNOWN'
                and original_context['detail'] == 'CONTROL_ENABLE_UNCONFIRMED'
                and original_context['external_effects_confirmed'] is False
                and original_context['effect_completed'] is False and original_context['admission_before'] is True
                and original_context['active_published'] is True
                and (original_context.get('current_published') is None or original_context.get('current_published') is False),
                'DEPLOY_CONFIRM_ORIGINAL_INVALID')
        require(original_context.get('observation_target') == {'operation_id': plan.operation_id,
                'version_root': plan.version_root, 'source_commit': plan.source_commit, 'project': plan.project},
                'DEPLOY_CONFIRM_TARGET_SCOPE')
        receipt_path = self.destination / 'proof.json'
        prior_raw = read(receipt_path) if os.path.lexists(receipt_path) else None
        prior = decode(prior_raw) if prior_raw is not None else None
        if prior is not None:
            exact(prior, {'binding', 'native', 'fresh', 'confirmed_at_ns'})
            require(prior['binding'] == binding and read(self.destination / 'original-unknown.json') == original
                    and read(self.destination / 'approval.json') == self.raw and prior_raw == canonical_bytes(prior)
                    and type(prior['confirmed_at_ns']) is int
                    and prior['confirmed_at_ns'] >= prior['native']['native_completed_at_ns'], 'DEPLOY_CONFIRM_PROVENANCE_CHANGED')
        else:
            require(not terminal and read(engine._journal_path(plan.operation_id)) == original, 'DEPLOY_CONFIRM_PARENT_CHANGED')
        if terminal:
            require(prior is not None and context.get('native_success_confirmation') == self.mark(prior)
                    and context.get('effect_completed') is True and context.get('current_published') is True,
                    'DEPLOY_CONFIRM_HISTORY_INVALID')
            return prior
        claim = self.destination / 'caller.json'
        if os.path.lexists(claim):
            ended(decode(read(claim)))
        ended(decode(reference(a['cli_caller'])))
        cli_exit = decode(reference(a['cli_exit']))
        require(type(cli_exit.get('exit')) is int and cli_exit['exit'] == 0, 'DEPLOY_CONFIRM_CLI_NOT_RETURNED')
        require(all(context.get(k) == original_context.get(k) for k in
                    ('plan', 'kind', 'environment', 'target_revision', 'need_drain', 'high_lock_path', 'admission_before',
                     'service_action_intents', 'service_action_receipts', 'service_action_receipt',
                     'completion_base_owner', 'base_active_selection', 'observation_target')),
                'DEPLOY_CONFIRM_ORIGINAL_CHANGED')
        if read(engine._journal_path(plan.operation_id)) != original:
            require(prior is not None and context.get('native_success_confirmation') == self.mark(prior)
                    and engine.metadata_resume_candidate(context), 'DEPLOY_CONFIRM_PARENT_CHANGED')
        engine._assert_no_pending(exclude=plan.operation_id)
        require(engine.completion_selection_evidence(plan).status == 'PASS'
                and read(app.store.active_selection_path) == canonical_bytes(engine._active_selection(plan))
                and reference(a['active'], app.store.active_selection_path) == read(app.store.active_selection_path),
                'DEPLOY_CONFIRM_ACTIVE_CHANGED')
        current = app.store.current()
        require(current is not None and current.revision in {plan.base_revision, plan.target_revision}, 'DEPLOY_CONFIRM_CURRENT_CHANGED')
        if current.revision == plan.base_revision:
            reference(a['current'], app.store.pointer_path)
        else:
            require(prior is not None and context.get('effect_completed') is True, 'DEPLOY_CONFIRM_CURRENT_CHANGED')
        if prior is None:
            reference(a['owner'], app.registry_root / 'owner/current.json', absent=True)
        from .config import parse_env, CONTROLLED_CAPABILITY_KEY
        env = read(Path(plan.version_root) / '.env')
        require(parse_env(env.decode())[CONTROLLED_CAPABILITY_KEY] == 'true', 'DEPLOY_CONFIRM_OFF_NOT_SUPPORTED')
        expected = canonical_bytes(app._completion_owner_payload(plan, Path(plan.version_root), env, True))
        require(app._verify_partial_owner(plan, expected).status == 'PASS', 'DEPLOY_CONFIRM_OWNER_CHANGED')
        # observation_target is already exact above: this binds the actual
        # target adapter without creating or rewriting any parent field.
        engine._bind_target(context)
        if os.path.lexists(app.registry_root / 'journal' / plan.operation_id / 'effects.json'):
            require(app._verify_completion(plan, allow_missing_origin=True).status == 'PASS', 'DEPLOY_CONFIRM_EFFECTS_CHANGED')
        native = self._native(original_context, plan)
        fresh = self._fresh(plan, context)
        if prior is not None:
            require(prior['native'] == native, 'DEPLOY_CONFIRM_PROVENANCE_CHANGED')
            return prior
        return {'binding': binding, 'native': native, 'fresh': fresh, 'confirmed_at_ns': time.time_ns()}

    @staticmethod
    def mark(proof):
        return {**proof['binding'], 'proof_sha256': sha256(canonical_bytes(proof))}

    def persist(self, context, proof):
        directory(self.destination.parent, private=True)
        self.destination.mkdir(mode=0o700, exist_ok=True)
        directory(self.destination, private=True)
        for name, raw in {'original-unknown.json': reference(self.a['parent']), 'approval.json': self.raw,
                          'proof.json': canonical_bytes(proof)}.items():
            path = self.destination / name
            if os.path.lexists(path):
                require(read(path) == raw, 'DEPLOY_CONFIRM_PROVENANCE_CHANGED')
            else:
                atomic_write(path, raw, replace=False)
        claim = self.destination / 'caller.json'
        old = read(claim) if os.path.lexists(claim) else None
        atomic_write(claim, canonical_bytes(caller()), expected=old)
