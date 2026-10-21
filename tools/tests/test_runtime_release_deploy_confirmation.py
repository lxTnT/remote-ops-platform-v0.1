"""Normal apply/capture -> real source CLI in new Linux processes.

Only external daemon/DB/material/Compose/control behavior is synthetic. The
adapter's capture producer, observer, validators, locks, stores, confirmation,
publishers and CAS run unchanged. Control and up use actual child processes.
"""
import hashlib
import json
import os
import stat
import subprocess
import sys
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).parents[2].parent / 'vendor'), str(Path(__file__).parents[1]), str(Path(__file__).parent)]
from runtime_release import application, config, operations
from runtime_release.core import atomic_write, canonical_bytes, sha256
from runtime_release.deploy_confirmation import CONTRACT, DB_READ, caller
from runtime_release.legacy import LegacyRuntimeReader, MigrationRuntime
from runtime_release.operations import SubprocessActionAdapter
import test_runtime_release_deploy_control_scope as scope_fixture

SOURCE = Path(__file__).parents[2]
REAL_APP = application.RuntimeApplication


def put(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_write(path, canonical_bytes(value), mode=0o600)


def ref(path):
    return {'path': str(path), 'sha256': sha256(path.read_bytes()) if path.exists() else None}


class ExternalWorld:
    def __init__(self, root):
        self.root = root
        self.f = object.__new__(scope_fixture.DeployControlScopeTests)
        unittest.TestCase.__init__(self.f, 'test_unknown_enable_is_not_replayed')
        self.f.old, self.f.target = root / 'old', root / 'target'
        self.f.sources = {self.f.old: 'a' * 40, self.f.target: 'b' * 40}
        self.f.backend_overrides = {}
        self.f.worker_overrides = None
        self.f.status_bad = False
        self.f.gate_present = False
        self.f.bad_drain = False
        self.f.control_reads = 0

    def state(self):
        return json.loads((self.root / 'world.json').read_text())

    def rendered(self, _external=None):
        return {'services': {role: {'image': 'synthetic', 'command': ['python'],
                    **({'healthcheck': {'test': ['CMD', 'true']}} if role == 'proxmox-refresh-worker' else {}),
                    'environment': {config.CONTROLLED_CAPABILITY_KEY: 'true'} if role == 'proxmox-refresh-worker' else {}}
                    for role in config.RUNTIME_ROLE_NAMES}, 'networks': {}, 'volumes': {}}

    def row(self, role):
        state = self.state()
        f = self.f
        f.world = {**state, 'root': Path(state['root'])}
        row = f.row('proxmox-refresh-worker' if role == 'proxmox-refresh-worker' else 'api')
        row['Id'] = hashlib.sha256(role.encode()).hexdigest()
        row['Config']['Labels']['com.docker.compose.service'] = role
        if role != 'proxmox-refresh-worker':
            row['State'].pop('Health', None)
        row['Config']['Healthcheck'] = {'Test': ['CMD', 'true']} if role == 'proxmox-refresh-worker' else None
        if state.get('unhealthy') and role == 'api':
            row['State']['Status'] = 'exited'
        if state.get('data_changed') and role == 'app-mysql':
            row['Created'] = 'changed'
        return row

    def io(self, argv, **kwargs):
        if argv[:2] == ['docker', 'ps']:
            filters = [x for x in argv if x.startswith('label=com.docker.compose.service=')]
            roles = [filters[0].split('=', 2)[2]] if filters else config.RUNTIME_ROLE_NAMES
            return ('\n'.join(self.row(role)['Id'] for role in roles) + '\n').encode()
        if argv[:2] == ['docker', 'inspect']:
            by_id = {self.row(role)['Id']: self.row(role) for role in config.RUNTIME_ROLE_NAMES}
            return canonical_bytes([by_id[cid] for cid in argv[2:]])
        if argv[:3] == ['docker', 'image', 'inspect']:
            if '--format' in argv:
                return ('sha256:' + 'd' * 64 + '\n').encode()
            return canonical_bytes([{'Id': 'sha256:' + 'd' * 64, 'Config': {}}])
        if argv[:2] == ['docker', 'exec'] and argv[-1] == DB_READ:
            state = self.state()
            counts = {key: 0 for key in ('slots', 'leases', 'sessions', 'launches', 'claims', 'revokes',
                      'transfers', 'transfer_outbox', 'sync_pending', 'onboarding_operations')}
            counts.update(head='synthetic-head', idle_fence=1)
            if state.get('activity'):
                counts['leases'] = 1
            return canonical_bytes({'counts': counts, 'bindings': [{'synthetic': n} for n in range(9)]})
        if argv[:2] == ['docker', 'exec']:
            state = self.state()
            self.f.world = {**state, 'root': Path(state['root'])}
            self.f.backend_overrides = {'pending_present': bool(state.get('bad'))}
            return self.f.docker_io([*argv[:2], 'e' * 64, *argv[3:]], **kwargs)
        raise AssertionError(('UNEXPECTED_EXTERNAL_READ', argv))

    def app(self, **kwargs):
        # Tiny immutable material files stand for the already accepted native
        # bundle; normal layout, config, after validation and owner checks run.
        app = REAL_APP(**kwargs, adapter=operations.FakeActionAdapter(), material_verifier=self.f.material)
        self.last_app = app
        self.f.app = app
        def build(root=None):
            root = Path(root or self.f.old)
            native = SubprocessActionAdapter(root=root, project='synthetic',
                control_script=root / 'scripts/proxmox-refresh-control.sh',
                host_path=[str(self.root / 'bin'), '/usr/local/bin', '/usr/bin'],
                host_runtime_descriptor=app.registry_root / 'host-runtime.json',
                scoped_on_observer=app._observe_rc5_on)
            native.bound_source_material_verifier = self.f.material
            return native, 'synthetic'
        app._injected_adapter = None
        app._build_adapter = build
        app.engine.adapter = build(self.f.old)[0]
        app.engine.high_lock_path = self.root / 'high.lock'
        app.engine.control_lock_path = self.root / 'control.lock'
        original = app.store._writer
        def store(path, *args, **kw):
            if self.fault == 'pointer-before' and path == app.store.pointer_path:
                raise SystemExit(77)
            result = original(path, *args, **kw)
            if self.fault == 'pointer-after' and path == app.store.pointer_path:
                raise SystemExit(77)
            return result
        app.store._writer = store
        return app

    def install(self):
        stack = ExitStack()
        stack.enter_context(patch.object(LegacyRuntimeReader, 'run', lambda reader, argv, **kw: self.io(argv, **kw)))
        stack.enter_context(patch.object(MigrationRuntime, 'rendered', lambda runtime: self.rendered()))
        stack.enter_context(patch.object(config.SubprocessComposeRenderer, 'render_json', lambda renderer, *a, **kw: self.rendered()))
        original = subprocess.run
        def run(argv, **kw):
            if argv[0] == 'docker':
                raw = self.io(argv)
            elif str(argv[0]).endswith('fe012-21-contract-preflight.sh'):
                role = kw['env']['FE012_21_HOST_ROLE']
                raw = ('FE012_21_PREFLIGHT=PASS MODE=SERVICE SCOPE=HOST_SCHEMA ROLE=' + role + '\n').encode()
            else:
                return original(argv, **kw)
            return subprocess.CompletedProcess(argv, 0, raw.decode() if kw.get('text') else raw, '' if kw.get('text') else b'')
        stack.enter_context(patch.object(subprocess, 'run', run))
        from runtime_release import application as module
        trusted, lexists = module._trusted_directory, os.path.lexists
        gate = Path('/var/lib/remote-ops/proxmox-refresh-control/inflight.json')
        stack.enter_context(patch.object(module, '_trusted_directory', lambda p, **kw: p if p in (gate.parent, gate.parent.parent) else trusted(p, **kw)))
        stack.enter_context(patch.object(module.os.path, 'lexists', lambda p: False if Path(p) == gate else lexists(p)))
        stack.enter_context(patch.object(application, 'RuntimeApplication', self.app))
        return stack


@unittest.skipUnless(os.name == 'posix' and os.geteuid() == 0 and sys.flags.isolated, 'isolated root Linux -I required')
class DeployConfirmationTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.fixture = scope_fixture.DeployControlScopeTests('test_unknown_enable_is_not_replayed')
        original_env = scope_fixture.actual_env_text
        with patch.object(scope_fixture, 'actual_env_text', lambda: original_env().replace(
                '/etc/remote-ops/p2-003/runtime/guacamole-connection-catalog.properties', './catalog.properties')):
            self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root, self.app, self.plan = self.fixture.root, self.fixture.app, self.fixture.plan
        self.world = ExternalWorld(self.root)
        (self.root / 'bin').mkdir(mode=0o700)
        script = '''#!PYTHON
import json,sys
from pathlib import Path
p=Path(WORLD);v=json.loads(p.read_text());action=sys.argv[1] if len(sys.argv)>1 else 'up'
if action=='compose':action='up'
if action in ('enable','disable','up'):
 v['actions'].append(action)
 if action=='disable':v.update(on=False,worker=False)
 if action=='up':v.update(root=TARGET,source='b'*40,worker=True)
 if action=='enable':v.update(on=True,bad=True)
 p.write_text(json.dumps(v))
if action in ('enable','disable'):
 code='ENABLE_CONFIRMED' if action=='enable' else 'DISABLE_DRAIN_CONFIRMED'
 print('RESULT: PASS\\nCODE: '+code+'\\nCONTROL_CODE: CONTROL_CHANGED\\nFENCE_STATE: '+('CONFIRMED_TRUE' if action=='enable' else 'CONFIRMED_FALSE')+'\\nDRAIN_STATE: '+('NOT_ATTEMPTED' if action=='enable' else 'CONFIRMED')+'\\nRESIDUAL_PRESENT: false')
elif action=='status':print('RESULT: PASS\\nCODE: STATUS_OK\\nFENCE_STATE: '+('CONFIRMED_TRUE' if v['on'] else 'CONFIRMED_FALSE'))
elif action=='observation':print('RESULT: PASS\\nCODE: STATUS_OK\\nOBSERVATION: '+json.dumps(dict(env_enabled=True,db_enabled=v['on'],admission=v['on'],inflight=False,worker_state='RUNNING' if v['worker'] else 'STOPPED')))
'''.replace('PYTHON', sys.executable).replace('WORLD', repr(str(self.root / 'world.json'))).replace('TARGET', repr(str(self.fixture.target)))
        for root in (self.fixture.old, self.fixture.target):
            (root / 'scripts').mkdir()
            for name in ('proxmox-refresh-control.sh', 'fe012-21-contract-preflight.sh'):
                path = root / 'scripts' / name
                path.write_text(script);path.chmod(0o755)
            version = {'source_commit': self.fixture.sources[root], 'image_manifest': {'path': 'offline-images/MANIFEST.json'},
                       'jar': {'path': 'test.jar', 'sha256': sha256(b'jar')},
                       'required_db_schemas': [{'service': 'backend', 'heads': ['synthetic-head']}, {'service': 'gateway', 'heads': ['gateway-head']}]}
            put(root / 'VERSION.json', version)
            (root / 'VERSION.json').chmod(0o644)
            (root / 'MANIFEST-SHA256.txt').write_text('synthetic immutable material\n')
            (root / 'test.jar').write_bytes(b'jar')
            put(root / 'offline-images/MANIFEST.json', [dict(image='synthetic' if n == 0 else 'synthetic'+str(n),
                image_id='sha256:'+'d'*64, source_commit=self.fixture.sources[root]) for n in range(8)])
        docker = self.root / 'bin/docker';docker.write_text(script);docker.chmod(0o755)
        self.state = {'on': True, 'worker': True, 'root': str(self.fixture.old), 'source': 'a'*40, 'actions': []}
        put(self.root / 'world.json', self.state)
        self.private = self.root / 'private';self.private.mkdir(mode=0o700)
        scope = self.app.registry_root
        (scope / 'owner').mkdir(mode=0o700)
        put(scope / 'host-runtime.json', {'python': sys.executable, 'path': [str(self.root / 'bin'), '/usr/local/bin', '/usr/bin']})
        put(self.private / 'before.json', [self.world.row(role) for role in config.RUNTIME_ROLE_NAMES])
        put(self.private / 'bindings.json', [{'synthetic': n} for n in range(9)])
        put(self.private / 'plan.json', {'operation_plan': self.plan.as_dict()})
        jobs = self.private / 'jobs';jobs.mkdir(mode=0o700)
        (jobs / 'hmac.key').write_bytes(b'synthetic-hmac');(jobs / 'hmac.key').chmod(0o600)
        put(self.private / 'profile.json', {'job_root': str(jobs)})
        catalog = Path(self.fixture.revisions['r2'].values['GUACAMOLE_CONNECTION_CATALOG_HOST_PATH'])
        catalog = catalog if catalog.is_absolute() else self.fixture.target / catalog
        catalog.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        catalog.write_bytes(b'synthetic-nine-catalog');catalog.chmod(0o600)
        self.catalog = catalog
        # Approved complete controller export, Git blob/mode manifest. Actual
        # source bytes are the tested Git archive, no mutable implementation IO.
        manifest = {'source': 'c'*40, 'files': []}
        for p in sorted(SOURCE.rglob('*')):
            if p.is_file() and '.git' not in p.parts and '__pycache__' not in p.parts:
                raw=p.read_bytes();manifest['files'].append({'path': p.relative_to(SOURCE).as_posix(), 'bytes':len(raw),
                    'sha256':sha256(raw),'git_blob':hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest(),
                    'mode':'100755' if stat.S_IMODE(p.stat().st_mode)==0o755 else '100644'})
        put(self.private / 'controller.json', manifest);(self.private / 'controller.json').chmod(0o644)
        self.command('apply')
        self.parent = self.app.engine._journal_path(self.plan.operation_id)
        initial = json.loads(self.parent.read_text())
        self.assertEqual((initial['status'], initial['detail'], initial['external_effects_confirmed']),
                         ('UNKNOWN', 'CONTROL_ENABLE_UNCONFIRMED', False))
        self.assertEqual(initial['post_enable_observation']['reason'], 'DEPLOY_CONTROL_BACKEND_UNKNOWN')
        self.assertEqual(self.world.state()['actions'], ['disable','up','enable'])
        self.original = self.parent.read_bytes()
        (self.private / 'unknown.json').write_bytes(self.original);(self.private / 'unknown.json').chmod(0o600)
        self.state = self.world.state();self.state['bad'] = False;put(self.root / 'world.json', self.state)
        root = self.fixture.target
        native_root = self.parent.with_suffix('')
        self.a = {'contract':CONTRACT,'operation_id':self.plan.operation_id,'environment':'synthetic','registry_root':str(scope),
            'business_source':'b'*40,'controller':{'controller_root':str(SOURCE),'controller_source':'c'*40,
                'controller_manifest':str(self.private/'controller.json'),'controller_manifest_sha256':sha256((self.private/'controller.json').read_bytes())},
            'parent':ref(self.private/'unknown.json'),'plan':ref(self.private/'plan.json'),
            'cli_caller':ref(self.private/'apply-caller.json'),'cli_exit':ref(self.private/'apply-exit.json'),
            'current':ref(self.app.store.pointer_path),'active':ref(self.app.store.active_selection_path),
            'owner':ref(scope/'owner/current.json'),'host':ref(scope/'host-runtime.json'),
            'source_env':ref(self.fixture.old/'.env'),'target_env':ref(root/'.env'),'target_compose':ref(root/'docker-compose.yml'),
            'materials':{key:ref(root/name) for key,name in {'version':'VERSION.json','manifest':'MANIFEST-SHA256.txt',
                'images':'offline-images/MANIFEST.json','jar':'test.jar'}.items()},'containers':ref(self.private/'before.json'),
            'bindings':ref(self.private/'bindings.json'),'catalog':ref(catalog),'profile':ref(self.private/'profile.json'),
            'hmac':ref(jobs/'hmac.key'), 'native_files':{p.relative_to(native_root).as_posix():sha256(p.read_bytes())
                for directory in ('native-control-captures','service-calls') for p in (native_root/directory).rglob('*') if p.is_file()}}
        self.approval = self.private/'approval.json';self.save_approval()

    def save_approval(self):
        put(self.approval,self.a)

    def command(self, action, *, fault=None, expect=0):
        payload={'root':str(self.root),'action':action,'operation':self.plan.operation_id,'fault':fault}
        path=self.root/'request.json';put(path,payload)
        child = subprocess.run([sys.executable,'-I','-B',str(Path(__file__).resolve()),'--child',str(path)],capture_output=True,text=True,timeout=90)
        self.calls.append({'action': action, 'fault': fault, 'exit': child.returncode})
        debug=self.root/'private/debug.json'
        self.assertEqual(child.returncode,expect,child.stdout+child.stderr+(debug.read_text() if debug.exists() else ''))
        return json.loads((child.stdout or child.stderr).strip()) if expect != 77 else None

    def unchanged(self):
        self.assertEqual(self.parent.read_bytes(),self.original)
        self.assertEqual(self.world.state()['actions'],['disable','up','enable'])

    def test_source_cli_new_process_confirms_and_repeat_is_historical(self):
        active=self.app.store.active_selection_path.stat()
        result=self.command('confirm');self.assertEqual(result['status'],'COMPLETE')
        self.assertEqual(self.app.store.current().revision,'r2')
        parent=json.loads(self.parent.read_text());self.assertIs(parent['activation_receipt']['retained_data_verified'],False)
        self.assertEqual((self.parent.with_suffix('')/'native-success-confirmation/original-unknown.json').read_bytes(),self.original)
        before={str(p):(p.read_bytes(),p.stat().st_mtime_ns) for p in self.app.registry_root.rglob('*') if p.is_file()}
        self.state=self.world.state();self.state.update(activity=True,bad=True);put(self.root/'world.json',self.state)
        self.assertEqual(self.command('confirm')['status'],'COMPLETE')
        self.assertEqual(before,{str(p):(p.read_bytes(),p.stat().st_mtime_ns) for p in self.app.registry_root.rglob('*') if p.is_file()})
        self.assertEqual(active.st_ino,self.app.store.active_selection_path.stat().st_ino)
        self.assertEqual(self.world.state()['actions'],['disable','up','enable'])

    def test_resume_without_confirmation_still_stops(self):
        self.assertEqual(self.command('resume')['status'],'UNKNOWN');self.unchanged()

    def tearDown(self):
        output = os.environ.get('REMOTEOPS_CONFIRM_MATRIX')
        if output and hasattr(self, 'a'):
            p=Path(output);rows=json.loads(p.read_text()) if p.exists() else []
            native=self.parent.with_suffix('')
            inventory={file.relative_to(native).as_posix():sha256(file.read_bytes())
                for name in ('native-control-captures','service-calls') for file in (native/name).rglob('*') if file.is_file()}
            rows.append({'case':self._testMethodName,'commands':self.calls,'native_actions':self.world.state()['actions'],
                         'native_raw_hashes_preserved':inventory==self.a['native_files'],
                         'final_parent_status':json.loads(self.parent.read_text())['status']})
            put(p,rows)

    def test_controller_approved_git_bytes_required(self):
        for field in ('controller_source','controller_manifest_sha256'):
            old=self.a['controller'][field];self.a['controller'][field]='0'*len(old);self.save_approval()
            self.command('confirm',expect=1);self.unchanged();self.a['controller'][field]=old

    def test_high_lock_excludes_concurrent_confirmation(self):
        from runtime_release.locks import HighMutex
        with HighMutex(self.root/'high.lock'):
            self.command('confirm',expect=1);self.unchanged()

    def test_private_approval_invalid(self):
        for kind in ('mode','extra','duplicate','link','symlink','type'):
            with self.subTest(kind=kind):
                self.save_approval()
                if kind=='mode':self.approval.chmod(0o644)
                if kind=='extra':put(self.approval,{**self.a,'extra':True})
                if kind=='type':put(self.approval,{**self.a,'operation_id':True})
                if kind=='duplicate':self.approval.write_bytes(self.approval.read_bytes().replace(b'{',b'{"contract":"wrong",',1))
                link=self.private/'other'
                if kind=='link':os.link(self.approval,link)
                if kind=='symlink':self.approval.rename(link);self.approval.symlink_to(link)
                self.command('confirm',expect=1);self.unchanged()
                if kind=='symlink':self.approval.unlink();link.rename(self.approval)
                elif link.exists():link.unlink()
                self.approval.chmod(0o600)

    def test_fresh_on_health_data_activity_jobs_rejected(self):
        for field in ('bad','unhealthy','data_changed','activity','job'):
            with self.subTest(field=field):
                state=self.world.state();state[field]=True;put(self.root/'world.json',state)
                job=self.private/'jobs/job'
                if field=='job':job.write_text('present')
                self.command('confirm',expect=1);self.unchanged()
                state[field]=False;put(self.root/'world.json',state)
                if job.exists():job.unlink()

    def test_captures_and_raw_rejected(self):
        base=self.parent.with_suffix('')/'native-control-captures'
        enable=next(p for p in base.iterdir() if json.loads((p/'intent.json').read_text())['action']=='enable')
        for field in ('status','root','hash','raw','duplicate','missing','plan','script','op','protocol'):
            with self.subTest(field=field):
                files={p:p.read_bytes() for p in enable.iterdir()}
                if field=='status':
                    body=json.loads((enable/'outcome.json').read_text());body['status']='UNKNOWN';put(enable/'outcome.json',body)
                if field in ('root','hash'):
                    body=json.loads((enable/'intent.json').read_text());body['root' if field=='root' else 'actual_script_sha256']='wrong';put(enable/'intent.json',body)
                if field=='raw':(enable/'stdout.private').write_bytes(b'wrong')
                for test,key in (('plan','plan_sha256'),('script','actual_script'),('op','parent_journal')):
                    if field==test:
                        body=json.loads((enable/'intent.json').read_text());body[key]='wrong';put(enable/'intent.json',body)
                if field=='protocol':(enable/'stdout.private').write_bytes(files[enable/'stdout.private']+b'RESULT: PASS\n')
                duplicate=base/'11111111-1111-4111-8111-111111111111'
                if field=='duplicate':
                    import shutil
                    shutil.copytree(enable,duplicate)
                if field=='missing':(enable/'outcome.json').unlink()
                self.command('confirm',expect=1);self.unchanged()
                for p,raw in files.items():p.write_bytes(raw);p.chmod(0o600)
                if duplicate.exists():
                    for p in duplicate.iterdir():p.unlink()
                    duplicate.rmdir()

    def test_foreign_current_active_owner_rejected(self):
        for path in (self.app.store.pointer_path,self.app.store.active_selection_path,self.app.registry_root/'owner/current.json'):
            with self.subTest(path=path.name):
                old=path.read_bytes() if path.exists() else None
                put(path,{'foreign':True})
                self.command('confirm',expect=1);self.unchanged()
                if old is None:path.unlink()
                else:path.write_bytes(old)

    def test_live_original_caller_rejected(self):
        put(self.private/'apply-caller.json',caller());self.a['cli_caller']=ref(self.private/'apply-caller.json');self.save_approval()
        self.command('confirm',expect=1);self.unchanged()

    def replace_original(self, body):
        put(self.parent, body)
        put(self.private/'unknown.json', body)
        put(self.private/'plan.json', {'operation_plan':body['plan']})
        self.original=self.parent.read_bytes()
        self.a['parent']=ref(self.private/'unknown.json');self.a['plan']=ref(self.private/'plan.json')
        self.save_approval()

    def test_live_service_caller_and_nonpass_up_rejected(self):
        body=json.loads(self.original)
        for item in (body['service_action_intents'][0],body['service_action_receipts'][0]):
            item.update(caller())
        body['service_action_receipt']=body['service_action_receipts'][0]
        self.replace_original(body)
        result=self.command('confirm',expect=1);self.assertEqual(result['code'],'DEPLOY_CONFIRM_SERVICE_UNCONFIRMED');self.unchanged()

    def test_nonpass_and_wrong_argv_up_rejected(self):
        original=json.loads(self.original)
        for kind in ('exit','timeout','argv'):
            with self.subTest(kind=kind):
                body=json.loads(canonical_bytes(original))
                receipt=body['service_action_receipts'][0]
                if kind=='exit':receipt.update(status='UNKNOWN',exit=1)
                if kind=='timeout':receipt['timeout']=True
                if kind=='argv':
                    receipt['argv'].append('--force-recreate');body['service_action_intents'][0]['argv'].append('--force-recreate')
                body['service_action_receipt']=dict(receipt)
                self.replace_original(body);self.command('confirm',expect=1);self.unchanged()

    def test_wrong_profiles_off_and_scope_refuse(self):
        original=json.loads(self.original)
        changes=[('profile','legacy-migrate'),('schema_transition',{'present':True}),('kind','config'),
                 ('final_state','off'),('admission_before',False),('high_lock_path','/wrong.lock')]
        for field,value in changes:
            with self.subTest(field=field):
                body=json.loads(canonical_bytes(original))
                if field in ('profile','schema_transition'):body['plan']['metadata'][field]=value
                elif field in ('kind','final_state'):body['plan'][field]=value
                else:body[field]=value
                self.replace_original(body);self.command('confirm',expect=1);self.unchanged()

    def test_confirmation_caller_live_refuses(self):
        self.command('confirm',fault='proof-after',expect=77)
        put(self.parent.with_suffix('')/'native-success-confirmation/caller.json',caller())
        result=self.command('confirm',expect=1);self.assertEqual(result['code'],'DEPLOY_CONFIRM_CALLER_LIVE');self.unchanged()

    def test_changed_approval_and_owner_after_partial_write_refuse(self):
        self.command('confirm',fault='owned-only',expect=77)
        before=self.parent.read_bytes()
        alternate=self.private/'alternate-exit.json';put(alternate,{'exit':0})
        old=self.a['cli_exit'];self.a['cli_exit']=ref(alternate);self.save_approval()
        self.command('confirm',expect=1);self.assertEqual(before,self.parent.read_bytes())
        self.a['cli_exit']=old;self.save_approval()
        put(self.app.registry_root/'owner/current.json',{'foreign':True})
        self.command('confirm',expect=1);self.assertEqual(before,self.parent.read_bytes())
        self.assertEqual(self.world.state()['actions'],['disable','up','enable'])

    def test_partial_confirmation_requires_same_explicit_approval(self):
        self.command('confirm',fault='adoption-after',expect=77)
        before=self.parent.read_bytes()
        result=self.command('resume',expect=1)
        self.assertEqual(result['code'],'DEPLOY_CONFIRM_APPROVAL_REQUIRED')
        self.assertEqual(before,self.parent.read_bytes())
        self.assertEqual(self.command('confirm')['status'],'COMPLETE')
        self.assertEqual(self.world.state()['actions'],['disable','up','enable'])

    def test_metadata_partial_writes_only_resume_original_tail(self):
        # Each test process owns a single operation. Choose the actual writer
        # seam externally; no publisher/verifier/completion result is replaced.
        self.command('confirm',fault='effects-after',expect=77)
        self.assertEqual(self.command('confirm')['status'],'COMPLETE')
        self.assertEqual(self.world.state()['actions'],['disable','up','enable'])

    def test_history_header_guard(self):
        self.command('confirm')
        body=json.loads(self.parent.read_text());body['operation_id']='11111111-1111-4111-8111-111111111111';put(self.parent,body)
        result=self.command('confirm',expect=1);self.assertEqual(result['code'],'OPERATION_ID_MISMATCH')

    def test_complete_confirmation_returns_original_history_after_later_selection(self):
        self.assertEqual(self.command('confirm')['status'],'COMPLETE')
        draft=config.import_actual(self.fixture.env_text,environment='synthetic',
            source=config.SourceIdentity(str(self.fixture.target),'b'*40,'c'*64),
            role_values=scope_fixture.role_snapshots(actual=True))
        later=config.ConfigRevision.from_draft('later',draft,parent_revision='r2')
        self.app.store._write_immutable_revision(later)
        put(self.app.store.pointer_path,{'schema_version':config.CONFIG_SCHEMA_VERSION,'environment':'synthetic',
            'revision':'later','config_digest':later.config_digest})
        put(self.app.store.active_selection_path,{'foreign_later_selection':True})
        put(self.app.registry_root/'owner/current.json',{'foreign_later_owner':True})
        state=self.world.state();state.update(on=False,bad=True,activity=True,unhealthy=True);put(self.root/'world.json',state)
        before={str(p):(p.read_bytes(),p.stat().st_mtime_ns) for p in self.app.registry_root.rglob('*') if p.is_file()}
        result=self.command('confirm');self.assertEqual((result['status'],result['operation_id']),('COMPLETE',self.plan.operation_id))
        self.assertEqual(result.get('actual',{}),{})
        self.assertEqual(before,{str(p):(p.read_bytes(),p.stat().st_mtime_ns) for p in self.app.registry_root.rglob('*') if p.is_file()})


def child(path):
    import runpy
    request=json.loads(path.read_text());root=Path(request['root']);world=ExternalWorld(root);world.fault=request['fault']
    action=request['action'];scope=root/'registry/synthetic';plan=json.loads((root/'private/plan.json').read_text())
    if action=='apply':put(root/'private/apply-caller.json',caller())
    with world.install():
        original=application.atomic_write
        def write(p,*args,**kwargs):
            if request['fault']=='owned-only' and p==scope/'owner/current.json':
                raise SystemExit(77)
            if request['fault']=='effects-before' and p==scope/'journal'/request['operation']/'effects.json':
                raise SystemExit(77)
            result=original(p,*args,**kwargs)
            if request['fault']=='effects-after' and p==scope/'journal'/request['operation']/'effects.json':
                raise SystemExit(77)
            return result
        journal_original=operations.atomic_write
        def journal(p,raw,*args,**kwargs):
            match=p==scope/'journal'/(request['operation']+'.json')
            body=json.loads(raw) if match else {}
            adoption=body.get('native_success_confirmation') is not None and body.get('phase')=='FEATURES_RESTORED'
            terminal=body.get('phase')=='COMPLETE'
            if match and (request['fault']=='adoption-before' and adoption or request['fault']=='terminal-before' and terminal):
                raise SystemExit(77)
            result=journal_original(p,raw,*args,**kwargs)
            if match and (request['fault']=='adoption-after' and adoption or request['fault']=='terminal-after' and terminal):
                raise SystemExit(77)
            return result
        from runtime_release import deploy_confirmation as module
        proof_original=module.atomic_write
        def proof(p,*args,**kwargs):
            result=proof_original(p,*args,**kwargs)
            if request['fault'] and request['fault']=={'proof.json':'proof-after','caller.json':'claim-after',
                                   'original-unknown.json':'original-after'}.get(p.name):
                raise SystemExit(77)
            return result
        with patch.object(application,'atomic_write',write), patch.object(operations,'atomic_write',journal), patch.object(module,'atomic_write',proof):
            sys.argv=[str(SOURCE/'tools/remoteops.py'),'--registry-root',str(root/'registry'),'--environment','synthetic',
                      '--version-directory',str(root/'target'),'deploy',action]
            sys.argv+=['--plan',str(root/'private/plan.json')] if action=='apply' else ['--operation-id',request['operation']]
            if action=='confirm':sys.argv+=['--approval',str(root/'private/approval.json')]
            try:runpy.run_path(str(SOURCE/'tools/remoteops.py'),run_name='__main__')
            except SystemExit as exc:
                if hasattr(world, 'last_app'):
                    put(root/'private/debug.json', getattr(world.last_app.adapter,'last_observation_evidence',{}))
                if action=='apply':put(root/'private/apply-exit.json',{'exit':exc.code})
                raise


def metadata_test(fault):
    def test(self):
        self.command('confirm',fault=fault,expect=77)
        self.assertEqual(self.command('confirm')['status'],'COMPLETE')
        self.assertEqual(self.world.state()['actions'],['disable','up','enable'])
        self.assertEqual((self.parent.with_suffix('')/'native-success-confirmation/original-unknown.json').read_bytes(),self.original)
    return test


for _fault in ('original-after','proof-after','claim-after','adoption-before','adoption-after','owned-only',
               'effects-before','pointer-before','pointer-after','terminal-before','terminal-after'):
    setattr(DeployConfirmationTests,'test_writer_recovery_'+_fault.replace('-','_'),metadata_test(_fault))


if __name__=='__main__' and '--child' in sys.argv:
    sys.path[:0]=[str(SOURCE/'tools'),str(SOURCE/'tools/tests')]
    child(Path(sys.argv[-1]))
