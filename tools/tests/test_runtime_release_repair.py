"""Review counterexamples at the real operation/file interfaces."""
import contextlib
import io
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
from runtime_release.core import ReleaseError  # noqa: E402
from runtime_release.locks import ParentJoinError, _file_identity  # noqa: E402
from runtime_release.operations import FakeActionAdapter, OperationEngine, ActionOutcome  # noqa: E402
from runtime_release.cli import main  # noqa: E402


class RepairCounterexampleTests(unittest.TestCase):
    @unittest.skipUnless(os.name == 'posix', 'real replaced inode gate requires POSIX')
    def test_replaced_high_lock_cannot_publish_activation_metadata(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            high_path = root/'high.lock'
            class ReplacedLock(FakeActionAdapter):
                def validate_deployment(self, plan, phase):
                    result = super().validate_deployment(plan, phase)
                    if phase == 'after':
                        high_path.unlink()
                        high_path.write_bytes(b'')
                        high_path.chmod(0o600)
                    return result
            active = []
            engine = OperationEngine(root=root, environment='synthetic', project='synthetic',
                adapter=ReplacedLock(db_enabled=False, env_enabled=False),
                high_lock_path=high_path, control_lock_path=root/'control.lock',
                active_store=SimpleNamespace(write_active_selection=lambda value: active.append(value)))
            plan = engine.plan_deployment(target_revision='r1', version_root=str(root), source_commit='a'*40,
                                          services=('api',), need_drain=())
            with self.assertRaisesRegex(ReleaseError, 'LOCK_IDENTITY_CHANGED'):
                engine.apply(plan)
            self.assertEqual(active, [])

    @unittest.skipUnless(os.name == 'posix', 'real root-owned material readback requires POSIX')
    def test_production_deployment_adapter_consumes_actual_role_schema_and_image_receipts(self):
        from runtime_release.operations import SubprocessActionAdapter, OperationPlan
        from runtime_release.config import RUNTIME_ROLE_NAMES
        from runtime_release.material import prepare_release
        sys.path.insert(0, str(Path(__file__).parent))
        from test_runtime_release_material import MaterialTests, SOURCE
        fixture = MaterialTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        root = fixture.root / 'target'
        prepare_release(fixture.native, output_root=root, source_commit=SOURCE,
                        version='v2.0.0-rc.1', source_root=fixture.source_root, change_notes='Synthetic adapter evidence.\n')
        for name, raw in (('.env', b'COMPOSE_PROJECT_NAME=synthetic\n'), ('docker-compose.yml', b'services: {}\n')):
            (root/name).write_bytes(raw)
            (root/name).chmod(0o600)
        manifest = json.loads((root/'offline-images/MANIFEST.json').read_bytes())
        images = {row['image']: row['image_id'] for row in manifest}
        image = manifest[0]['image']
        rendered = {'services': {role: {'image': image} for role in RUNTIME_ROLE_NAMES}}
        plan = OperationPlan(operation_id='11111111-1111-1111-1111-111111111111', kind='deploy',
            environment='synthetic', project='synthetic', target_revision='r1', version_root=str(root), source_commit=SOURCE)
        adapter = SubprocessActionAdapter(root=root, project='synthetic', control_script=root/'scripts/proxmox-refresh-control.sh')
        for fault, expected in ((None, 'PASS'), ('image', 'UNKNOWN'), ('schema', 'UNKNOWN'), ('container', 'UNKNOWN')):
            with self.subTest(fault=fault):
                roles_seen = []
                ids = {}
                def external(argv, **kwargs):
                    import hashlib
                    if argv[1:3] == ['image', 'inspect']:
                        return SimpleNamespace(returncode=0, stdout=(('sha256:'+'0'*64) if fault=='image' else images[argv[-1]])+'\n')
                    if argv[0] == str(root/'scripts/fe012-21-contract-preflight.sh'):
                        role = kwargs['env']['FE012_21_HOST_ROLE']
                        roles_seen.append(role)
                        line = b'' if fault=='schema' else f'FE012_21_PREFLIGHT=PASS MODE=SERVICE SCOPE=HOST_SCHEMA ROLE={role}\n'.encode()
                        return SimpleNamespace(returncode=0, stdout=line)
                    if argv[1] == 'ps':
                        role = argv[-1].split('=', 2)[-1]
                        cid = hashlib.sha256(role.encode()).hexdigest()
                        ids[cid] = role
                        return SimpleNamespace(returncode=0, stdout=cid+'\n')
                    if argv[1] == 'inspect':
                        cid = argv[-1]
                        return SimpleNamespace(returncode=0, stdout=json.dumps({'id': cid,
                            'image': ('sha256:'+'0'*64) if fault=='container' else images[image],
                            'state': 'running', 'health': 'none', 'project': 'synthetic', 'service': ids[cid]}))
                    raise AssertionError(argv)
                with patch('runtime_release.config.SubprocessComposeRenderer.render_json', return_value=rendered), \
                     patch('runtime_release.operations.subprocess.run', side_effect=external):
                    result = adapter.validate_deployment(plan, 'after')
                self.assertEqual(result.status, expected, result.code)
                if fault is None:
                    self.assertEqual(roles_seen, ['backend', 'gateway'])

    def test_each_activation_proof_is_consumed_before_active_selection(self):
        for field in ('source_verified', 'images_verified', 'schema_verified', 'dependencies_verified', 'healthy'):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as name:
                root = Path(name)
                class InvalidEffect(FakeActionAdapter):
                    def validate_deployment(self, plan, phase):
                        result = super().validate_deployment(plan, phase)
                        if phase == 'after':
                            return ActionOutcome('PASS', 'INJECTED_BAD_PROOF', fields={**result.fields, field: False})
                        return result
                active = []
                adapter = InvalidEffect(db_enabled=False, env_enabled=False)
                engine = OperationEngine(root=root, environment='synthetic', project='synthetic', adapter=adapter,
                    high_lock_path=root/'high.lock', control_lock_path=root/'control.lock',
                    active_store=SimpleNamespace(write_active_selection=lambda value: active.append(value)))
                plan = engine.plan_deployment(target_revision='r1', version_root=str(root), source_commit='a'*40,
                                              services=('api',), need_drain=())
                durability = contextlib.nullcontext() if os.name == 'posix' else patch('runtime_release.core.fsync_directory')
                with durability:
                    result = engine.apply(plan)
                self.assertEqual(result.status, 'UNKNOWN')
                self.assertEqual(active, [])

    @unittest.skipUnless(os.name == 'posix', 'real concurrent FD gate requires POSIX')
    def test_concurrent_claim_does_not_overwrite_first_intent(self):
        import subprocess
        from runtime_release.locks import HighMutex
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            engine = OperationEngine(root=root, environment='synthetic', project='synthetic',
                adapter=FakeActionAdapter(), high_lock_path=root/'high.lock', control_lock_path=root/'control.lock')
            plan = engine.plan_config(target_revision='r1', version_root=str(root), source_commit='a'*40)
            engine.journal_dir.mkdir(mode=0o700, parents=True)
            journal = engine._journal_path(plan.operation_id)
            journal.write_text(json.dumps({'operation_id': plan.operation_id, 'status': 'UNKNOWN', 'admission_before': True}))
            journal.chmod(0o600)
            before = journal.read_bytes()
            script = ('import sys;sys.path.insert(0,sys.argv[1]);'
                'from runtime_release.operations import OperationEngine,FakeActionAdapter;'
                'from runtime_release.core import ReleaseError;import json;'
                'e=OperationEngine(root=sys.argv[2],environment="synthetic",project="synthetic",'
                'adapter=FakeActionAdapter(),high_lock_path=sys.argv[3],control_lock_path=sys.argv[4]);\n'
                'try:e.apply(json.loads(sys.argv[5]));raise SystemExit(90)\n'
                'except ReleaseError as error:print(error.code)')
            with HighMutex(engine.high_lock_path):
                result = subprocess.run([sys.executable, '-I', '-B', '-c', script, str(Path(__file__).parents[1]),
                    str(root), str(engine.high_lock_path), str(engine.control_lock_path), json.dumps(plan.as_dict())],
                    capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), 'OPERATION_LOCK_BUSY')
            self.assertEqual(journal.read_bytes(), before)

    def test_metadata_resume_rechecks_persisted_effect_and_rejects_disk_drift(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            env = root/'.env'
            env.write_bytes(b'VALUE=target\n')
            expected = env.read_bytes()
            published = []
            def publish(**kwargs):
                published.append(kwargs)
                if len(published) == 1:
                    raise ReleaseError('CURRENT_CONFIG_PUBLISH_UNKNOWN')
            checked = []
            def verify(plan):
                checked.append(plan.operation_id)
                return ActionOutcome('PASS' if env.read_bytes() == expected else 'UNKNOWN', 'EFFECT_EXTERNAL_DRIFT')
            store = SimpleNamespace(read_revision=lambda revision: SimpleNamespace(revision=revision), publish=publish)
            engine = OperationEngine(root=root, environment='synthetic', project='synthetic',
                adapter=FakeActionAdapter(db_enabled=False, env_enabled=False), revision_store=store,
                high_lock_path=root/'high.lock', control_lock_path=root/'control.lock', effect_verifier=verify)
            plan = engine.plan_config(target_revision='r2', base_revision='r1', version_root=str(root),
                source_commit='a'*40, need_drain=(), metadata={'requires_file_publish': False})
            durability = contextlib.nullcontext() if os.name == 'posix' else patch('runtime_release.core.fsync_directory')
            reader = contextlib.nullcontext() if os.name == 'posix' else patch('runtime_release.operations.read_private_json',
                side_effect=lambda path, **kwargs: json.loads(path.read_bytes()))
            with durability, reader:
                first = engine.apply(plan)
                self.assertEqual(first.status, 'FINALIZATION_PENDING')
                env.write_bytes(b'VALUE=external\n')
                resumed = engine.resume(first.operation_id)
            self.assertEqual(resumed.status, 'UNKNOWN')
            self.assertEqual(len(published), 1)
            self.assertEqual(len(checked), 2)

    def test_public_target_configuration_preparation_dispatch(self):
        requests = []
        class Preparation:
            def __init__(self, **kwargs):
                pass
            def execute(self, request):
                requests.append(request)
                return {'status': 'CONFIGURED', 'revision': 'r2'}
        out, err = io.StringIO(), io.StringIO()
        code = main(['--environment', 'synthetic', 'config', 'prepare', '--target-revision', 'r2'],
                    application_factory=Preparation, stdout=out, stderr=err)
        self.assertEqual(code, 0, err.getvalue())
        self.assertEqual(requests[0]['command'], 'config prepare')

    def test_schema_precondition_failure_cannot_start_writer_or_select_active(self):
        class InvalidSchema(FakeActionAdapter):
            def validate_deployment(self, plan, phase):
                return ActionOutcome('FAIL', 'DEPLOY_SCHEMA_UNVERIFIED')
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            adapter = InvalidSchema(db_enabled=False, env_enabled=False)
            active = []
            engine = OperationEngine(root=root, environment='synthetic', project='synthetic', adapter=adapter,
                                     high_lock_path=root/'high.lock', control_lock_path=root/'control.lock',
                                     active_store=SimpleNamespace(write_active_selection=lambda value: active.append(value)))
            plan = engine.plan_deployment(target_revision='r2', version_root=str(root), source_commit='a'*40,
                                          services=('api',), need_drain=())
            durability = contextlib.nullcontext() if os.name == 'posix' else patch('runtime_release.core.fsync_directory')
            with durability:
                result = engine.apply(plan)
            self.assertNotEqual(result.status, 'COMPLETE')
            self.assertNotIn('up', adapter.calls)
            self.assertEqual(active, [])

    def test_same_uuid_apply_cannot_overwrite_unknown_or_repeat_effects(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            adapter = FakeActionAdapter(db_enabled=True, env_enabled=True)
            adapter.fail_unknown_on_service = True
            engine = OperationEngine(root=root, environment='synthetic', project='synthetic', adapter=adapter,
                                     high_lock_path=root/'high.lock', control_lock_path=root/'control.lock')
            plan = engine.plan_deployment(target_revision='r2', base_revision='r1', version_root=str(root),
                                          source_commit='a'*40, services=('api',))
            # Windows lacks directory fsync; no control/lock/file read is
            # replaced. The same counterexample runs with real fsync on Linux.
            durability = contextlib.nullcontext() if os.name == 'posix' else patch('runtime_release.core.fsync_directory')
            reader = contextlib.nullcontext() if os.name == 'posix' else patch(
                'runtime_release.operations.read_private_json',
                side_effect=lambda path, **kwargs: json.loads(path.read_bytes()))
            with durability, reader:
                first = engine.apply(plan)
                self.assertEqual(first.status, 'UNKNOWN')
                journal = Path(first.journal_path)
                before = journal.read_bytes()
                calls = list(adapter.calls)
                with self.assertRaisesRegex(ReleaseError, 'OPERATION_ALREADY_CLAIMED'):
                    engine.apply(plan)
                self.assertEqual(journal.read_bytes(), before)
                self.assertEqual(adapter.calls, calls)
                self.assertTrue(json.loads(before)['admission_before'])

    def test_lock_identity_rejects_non_root_preclaim_projection(self):
        path = Path(tempfile.gettempdir())/'synthetic-lock'
        item = SimpleNamespace(st_mode=stat.S_IFREG|0o600, st_uid=1000, st_gid=1000,
                               st_nlink=1, st_dev=1, st_ino=2)
        with patch('runtime_release.locks.os.name', 'posix'), patch('runtime_release.locks.os.lstat', return_value=item):
            with self.assertRaises(ParentJoinError):
                _file_identity(path)

    @unittest.skipUnless(os.name == 'posix' and os.environ.get('REMOTEOPS_TEST_ISOLATED') == 'GOV-V2-02',
                         'real ownership/path replacement requires approved isolated Linux')
    def test_non_root_lock_and_replaced_inode_are_rejected(self):
        from runtime_release.locks import HighMutex, LockError
        with tempfile.TemporaryDirectory() as name:
            path = Path(name)/'high.lock'
            path.write_bytes(b'')
            path.chmod(0o600)
            os.chown(path, 1234, 1234)
            with self.assertRaises(LockError):
                HighMutex(path).acquire()
            os.chown(path, 0, 0)
            with HighMutex(path) as held:
                replacement = path.with_name('replacement')
                replacement.write_bytes(b'')
                replacement.chmod(0o600)
                os.replace(replacement, path)
                with self.assertRaises(LockError):
                    held.assert_valid()
