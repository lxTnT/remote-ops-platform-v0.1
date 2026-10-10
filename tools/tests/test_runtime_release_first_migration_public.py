"""Public register -> real material/config -> finite migration -> current.

Daemon and control/DB facts are synthetic. H runs its original exact script,
real Compose, schema validator and client arguments with SQL query/reflection
results supplied at the external SQLAlchemy seam. These are source gates.
"""
import io
import json
import os
import sys
import subprocess
import shlex
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
from runtime_release.application import RuntimeApplication
from runtime_release.cli import main
from runtime_release.config import SubprocessComposeRenderer, synthetic_role_snapshots_from_compose, parse_env
from runtime_release.core import ReleaseError, sha256, canonical_bytes
from runtime_release.operations import FakeActionAdapter, SubprocessActionAdapter, ActionOutcome
from runtime_release.material import prepare_release
from runtime_release import legacy
from test_runtime_release_first_migration import RegistrationTests
import test_runtime_release_material as materials
from test_runtime_release_worker_fixture import WorkerDaemon


@unittest.skipUnless(os.name == 'posix' and os.environ.get('REMOTEOPS_TEST_COMPOSE'),
                     'requires authorized isolated Linux, actual Compose and POSIX FD')
class FirstMigrationPublicTests(unittest.TestCase):
    def setUp(self):
        RegistrationTests.setUp(self)
        fixture = materials.MaterialTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.target = fixture.root / 'target'
        entries = json.loads((fixture.native / 'MANIFEST.json').read_bytes())
        for entry in entries:
            entry.update(build_mode='online' if entry['image'].startswith('remote-ops/') else 'official',
                         repo_digest=entry['image']+'@sha256:'+'3'*64,
                         baseline_image_id='', baseline_original_revision='', baseline_reference='')
        raw = (json.dumps(entries, indent=2)+'\n').encode()
        (fixture.native / 'MANIFEST.json').write_bytes(raw)
        (fixture.native / 'MANIFEST.sha256').write_bytes((sha256(raw)+'  MANIFEST.json\n').encode())
        prepare_release(fixture.native, output_root=self.target, source_commit=materials.SOURCE,
                        version='v0.11.0-rc.1', source_root=fixture.source_root, change_notes='Synthetic source gate.\n')
        self.renderer = SubprocessComposeRenderer(os.environ['REMOTEOPS_TEST_COMPOSE'])
        template = (self.target / 'templates/docker-compose.yml').read_bytes()
        (self.old / 'docker-compose.yml').write_bytes(template)
        manifest = self.package / 'MANIFEST-SHA256.txt'
        rows = [line for line in manifest.read_text().splitlines() if not line.endswith('  deploy/p2-003/docker-compose.yml')]
        rows.append(sha256(template)+'  deploy/p2-003/docker-compose.yml')
        manifest.write_bytes(('\n'.join(sorted(rows))+'\n').encode())
        self.payload['manifest_sha256'] = sha256(manifest.read_bytes())
        actual = self.renderer.render_json(template.decode(), self.sample['values'], project_directory=str(self.old))
        roles = synthetic_role_snapshots_from_compose(actual, self.sample['values'])
        self.sample['role_values'] = {name: role.to_mapping() for name, role in roles.items() if name in legacy.MIGRATION_ROLES}
        self.sample['objects'] = {role: {'id': format(index+1,'064x')} for index, role in enumerate(legacy.MIGRATION_ROLES)}
        self.trace = []
        self.gate_bad = False
        self.guac_bad = False
        self.location_change = True
        self.hold = None
        self.data_changed = False
        self.old_adapter = FakeActionAdapter(db_enabled=True, env_enabled=True)
        self.new_adapter = FakeActionAdapter(db_enabled=False, env_enabled=True)
        self.worker=WorkerDaemon(self,actual)
        self.sample['objects']['proxmox-refresh-worker']=legacy.container_identity(self.worker.rows[self.worker.old_cid])
        disable=self.old_adapter.disable
        def stop_original_worker(**kwargs):
            result=disable(**kwargs)
            self.worker.stopped()
            return result
        self.old_adapter.disable=stop_original_worker
        enable=self.new_adapter.enable
        def enable_original_worker(**kwargs):
            result=enable(**kwargs)
            if result.status=='PASS':self.worker.final_enable()
            return result
        self.new_adapter.enable=enable_original_worker
        self.locations = {
            'app-mysql': {'cid': 'a'*64, 'network': 'synthetic-app', 'network_id': 'c'*64, 'host': '192.0.2.10', 'port':3306},
            'gateway-db': {'cid': 'b'*64, 'network': 'synthetic-gateway', 'network_id': 'd'*64, 'host': '192.0.2.20', 'port':3306}}
        self.make_h_clients()
        self.payload['host_runtime'] = {'python': str(Path(sys.executable).resolve()),
                                       'path': [str(self.bins), '/usr/local/bin', '/usr/bin']}
        self.write_input()
        parent = self
        class External:
            def validate_stage_worker(self,plan,intent,low):
                return parent.worker.runtime(plan).validate_stage_worker(plan,intent,low)
            def stage_worker(self,plan,intent,low):
                parent.trace.append('worker-stage-issued')
                parent.worker.runtime(plan).stage_worker(plan,intent,low)
                parent.trace.append('worker-created')
                return ActionOutcome('PASS')
            def confirm_worker(self,intent,low):
                if parent.hold=='worker-unconfirmed':return None
                from runtime_release.operations import OperationPlan
                plan=legacy.effective_plan(json.loads((parent.app.registry_root/'journal'/(parent.operation_plan_id+'.json')).read_bytes()),parent.app.store)
                return parent.worker.runtime(plan).confirm_worker(intent,low)
            def assert_staged_worker(self,receipt,low):
                from runtime_release.operations import OperationPlan
                plan=legacy.effective_plan(json.loads((parent.app.registry_root/'journal'/(parent.operation_plan_id+'.json')).read_bytes()),parent.app.store)
                return parent.worker.runtime(plan).assert_staged_worker(receipt,low)
            def final_worker(self,staged,enabled):
                plan=legacy.effective_plan(json.loads((parent.app.registry_root/'journal'/(parent.operation_plan_id+'.json')).read_bytes()),parent.app.store)
                return parent.worker.runtime(plan).final_worker(staged,enabled)
            def assert_final_worker(self,receipt,enabled):
                plan=legacy.effective_plan(json.loads((parent.app.registry_root/'journal'/(parent.operation_plan_id+'.json')).read_bytes()),parent.app.store)
                return parent.worker.runtime(plan).assert_final_worker(receipt,enabled)
            def admit(self, plan):
                parent.trace.append('admitted')
                return parent.sample
            def confirm_control(self, enabled):
                adapter = parent.new_adapter if enabled or 'writers-started' in parent.trace else parent.old_adapter
                if parent.hold == ('enable' if enabled else 'disable'): return None
                return dict(adapter.observe().__dict__) if adapter.db_enabled is enabled else None
            def stop_writers(self, intent):
                parent.trace.append('writers-stopped')
                return ActionOutcome('PASS')
            def confirm_stopped(self, intent):
                return None if parent.hold == 'stop-writers' else {'objects': intent}
            def recreate_data(self, plan, intent):
                parent.trace.append('data-recreated')
                return ActionOutcome('PASS')
            def confirm_data(self, intent):
                if parent.hold == 'recreate-data': return None
                locations = json.loads(json.dumps(parent.locations))
                if not parent.location_change:
                    for item in locations.values(): item['host'] = '127.0.0.1'
                return {'objects': intent['objects'], 'locations': locations}
            def assert_data(self, receipt):
                if parent.data_changed: raise ReleaseError('LEGACY_DATA_IDENTITY_CHANGED')
            def assert_writers_stopped(self, baseline):
                if 'writers-started' in parent.trace: raise ReleaseError('LEGACY_WRITER_STATE_CHANGED')
            def database_gates(self, plan, data, baseline):
                parent.trace.extend(['backend-h', 'gateway-h', 'guac-auth', 'guac-schema'])
                parent.sql_config.write_bytes(canonical_bytes({'trace': str(parent.sql_trace),
                    **({'backend_revision':'wrong'} if parent.gate_bad else {})}))
                # Execute the actual original H, arguments, material and schema
                # parser. Only external SQL results are synthetic.
                adapter = SubprocessActionAdapter(root=parent.target, project=plan.project,
                    control_script=parent.target/'scripts/proxmox-refresh-control.sh',
                    host_path=parent.payload['host_runtime']['path'])
                gates = {}
                for role in ('backend','gateway'):
                    result = subprocess.run([str(parent.target/'scripts/fe012-21-contract-preflight.sh'),
                        'SERVICE','--host-preflight'], cwd=parent.target, env=adapter._h_env(role),
                        capture_output=True, timeout=90)
                    parent.gate_results.append({'role':role,'exit':result.returncode,
                        'stdout':result.stdout.decode(),'stderr':result.stderr.decode()})
                    gates[role+'_h'] = result.returncode == 0 and (
                        'FE012_21_PREFLIGHT=PASS MODE=SERVICE SCOPE=HOST_SCHEMA ROLE='+role).encode() in result.stdout.splitlines()
                class GuacReader:
                    def run(self, argv, *, timeout):
                        parent.guac_argv.append(argv)
                        return b'guacamole_synthetic\tchanged\n' if parent.guac_bad else b'guacamole_synthetic\tcolumns\n'
                fingerprint = legacy.guac_fingerprint(GuacReader(), 'f'*64,
                                                       parse_env((parent.target/'.env').read_text()))
                gates.update(guac_auth=True,guac_schema=fingerprint == parent.sample['guac_schema_sha256'])
                if parent.hold=='worker-running':
                    parent.worker.rows[parent.worker.old_cid]['State'].update(Status='running',Running=True,Pid=13)
                return gates
            def confirm_writers(self, intent):
                return None if parent.hold == 'start-writers' else {'objects':intent}
        self.old_adapter.migration_runtime = External()
        self.new_adapter.migration_runtime = External()
        original_up = self.old_adapter.up
        def up(*args, **kwargs):
            parent.trace.append('writers-started')
            return original_up(*args, **kwargs)
        self.old_adapter.up = up
        original_factory = self.factory
        class Factory(original_factory):
            def __init__(self, **kwargs):
                super().__init__(**kwargs, adapter=parent.old_adapter, renderer=parent.renderer)
                self.engine.high_lock_path = parent.root / 'high.lock'
                self.engine.control_lock_path = parent.root / 'low.lock'
                # Real target factory verifies root/revision then receives the
                # independently bound external control adapter for that root.
                self._injected_adapter = None
                self._build_adapter = lambda root=None: (parent.new_adapter, parent.sample['values']['COMPOSE_PROJECT_NAME'])
                parent.app = self
        self.factory = Factory
        self.gate_results = []
        self.guac_argv = []
        self.sample['guac_schema_sha256'] = sha256(b'guacamole_synthetic\tcolumns\n')

    write_input = RegistrationTests.write_input
    register = RegistrationTests.register
    command = RegistrationTests.command

    def make_h_clients(self):
        self.bins = self.root / 'h-bin'
        self.bins.mkdir(mode=0o700)
        self.sql_config = self.root / 'sql-config.json'
        self.sql_trace = self.root / 'sql-trace.jsonl'
        fixture = Path(__file__).with_name('test_runtime_release_sql_fixture.py')
        python = str(Path(sys.executable).resolve())
        shim = self.bins / 'python3'
        shim.write_text(f'#!{python}\nimport sys,runpy,subprocess\ncode=sys.stdin.read()\n'
            + f'if "from sqlalchemy import" in code:\n runpy.run_path({str(fixture)!r})["install"]({str(self.sql_config)!r})\n exec(compile(code,"<original-H>","exec"))\n'
            + f'else:\n raise SystemExit(subprocess.run([{python!r},*sys.argv[1:]],input=code,text=True).returncode)\n')
        shim.chmod(0o755)
        docker = self.bins / 'docker'
        docker.write_text(f'#!{python}\nimport subprocess,sys\nargs=sys.argv[1:]\n'
            + 'if "--file" in args:args[args.index("--file")]="-f"\n'
            + f'raise SystemExit(subprocess.run([{os.environ["REMOTEOPS_TEST_COMPOSE"]!r},*args]).returncode)\n')
        docker.chmod(0o755)

    def prepare(self, *, original_on=True):
        self.sample['observation'].update(db_enabled=original_on, admission=original_on,
                                         worker_state='RUNNING' if original_on else 'STOPPED')
        self.old_adapter.db_enabled = self.old_adapter.admission = original_on
        self.old_adapter.worker_state = 'RUNNING' if original_on else 'STOPPED'
        if not original_on and not self.worker.rows:
            self.sample['observation']['worker_state']='NONE'
            self.old_adapter.worker_state='NONE'
        self.register()
        self.snapshot = self.root / 'snapshot.json'
        self.snapshot.write_bytes(canonical_bytes({'environment':'synthetic',
            'source': {'version_root':str(self.package),'source_commit':legacy.LEGACY_SOURCE},
            'values':self.sample['values'],'role_values':self.sample['role_values']}))
        self.snapshot.chmod(0o600)
        # Runtime commands select the real new material explicitly.
        self.command('config','import','--snapshot',str(self.snapshot),'--revision','prepared')
        self.command('config','prepare','--target-revision','prepared')
        self.plan_file = self.root / 'plan.json'
        static_before = {path.relative_to(self.target).as_posix(): (sha256(path.read_bytes()),legacy.file_identity(path))
                         for path in self.target.rglob('*') if path.is_file()}
        installed = subprocess.run([str(self.target/'scripts/remoteops'), '--registry-root',str(self.registry),
            '--environment','synthetic','--version-directory',str(self.target), 'deploy','plan',
            '--profile','legacy-migrate','--target-revision','prepared','--output',str(self.plan_file)],
            capture_output=True,timeout=30,env={'HOME':str(self.root),'PYTHONDONTWRITEBYTECODE':'1'})
        self.assertEqual(installed.returncode,0,installed.stdout.decode()+installed.stderr.decode())
        self.assertEqual(json.loads(installed.stdout)['status'],'PLANNED')
        static_after = {path.relative_to(self.target).as_posix(): (sha256(path.read_bytes()),legacy.file_identity(path))
                        for path in self.target.rglob('*') if path.is_file()}
        self.assertEqual(static_after,static_before)
        self.original_plan = self.plan_file.read_bytes()
        plan=json.loads(self.original_plan)['operation_plan']
        self.operation_plan_id=plan['operation_id']
        window={**self.payload['window'],'operation_id':plan['operation_id'],
                'target_source_commit':plan['source_commit'],'target_version_root':plan['version_root']}
        path=self.registry/'synthetic/legacy-maintenance-window.json'
        path.write_bytes(canonical_bytes(window));path.chmod(0o600)
        self.original_configured = (self.target / 'config/CONFIGURED.json').read_bytes()

    def command(self, *args, expect=0):
        out, err = io.StringIO(), io.StringIO()
        code = main(['--registry-root',str(self.registry),'--environment','synthetic',
                     '--version-directory',str(self.target),*args], application_factory=self.factory,
                    stdout=out,stderr=err)
        self.assertEqual(code,expect,out.getvalue()+err.getvalue())
        value=json.loads(out.getvalue() or err.getvalue())
        if value.get('status') in {'UNKNOWN','FINALIZATION_PENDING'} and value.get('operation_id'):
            path=self.registry/'synthetic/journal'/(value['operation_id']+'.json')
            if path.exists():
                journal=json.loads(path.read_bytes())
                print(json.dumps({'test_pending_phase':journal.get('migration_phase'),
                                  'detail':journal.get('detail'),'trace':self.trace}))
        return value

    def test_public_derived_target_h_and_on_off_current_active_owned_effects(self):
        self.prepare()
        result = self.command('deploy','apply','--plan',str(self.plan_file))
        self.assertEqual(result['status'],'COMPLETE', self.gate_results)
        effective = 'legacy-location-' + result['operation_id']
        self.assertEqual(self.app.store.current().revision,effective)
        self.assertEqual(self.app.store.read_active_selection()['config_revision_at_selection'],effective)
        owned = json.loads((self.app.registry_root/'owner/current.json').read_bytes())
        self.assertEqual(owned['config_revision'],effective)
        effects = json.loads((self.app.registry_root/'journal'/result['operation_id']/'effects.json').read_bytes())
        self.assertEqual(effects['target_revision'],effective)
        self.assertEqual(effects['worker_staged_receipt']['state'],'created')
        self.assertTrue(effects['worker_staged_receipt']['never_started'])
        self.assertEqual(effects['worker_final_receipt']['state'],'running')
        self.assertNotEqual(effects['worker_staged_receipt']['object']['id'],effects['worker_final_receipt']['object']['id'])
        self.assertEqual(self.plan_file.read_bytes(),self.original_plan)
        self.assertEqual((self.target/'config/CONFIGURED.json').read_bytes(),self.original_configured)
        rows = [json.loads(line) for line in self.sql_trace.read_text().splitlines()]
        self.assertTrue(any('192.0.2.10' in row['url'] for row in rows if row['role']=='backend'))
        self.assertTrue(any('192.0.2.20' in row['url'] for row in rows if row['role']=='gateway'))
        self.assertLess(self.trace.index('guac-schema'),self.trace.index('writers-started'))
        self.assertLess(self.trace.index('guac-schema'),self.trace.index('worker-stage-issued'))
        self.assertLess(self.trace.index('worker-created'),self.trace.index('writers-started'))
        print(json.dumps({'public_chain':'derived-on','operation_id':result['operation_id'],
                          'effective_revision':effective,'trace':self.trace,'H':self.gate_results}))

    def test_public_gate_failure_keeps_writer_stopped_and_same_uuid_continues(self):
        self.prepare(original_on=False)
        self.gate_bad = True
        pending = self.command('deploy','apply','--plan',str(self.plan_file))
        self.assertEqual(pending['status'],'UNKNOWN')
        self.assertNotIn('writers-started',self.trace)
        self.assertTrue(any('ALEMBIC_HEAD_MISMATCH' in row['stderr'] for row in self.gate_results))
        self.gate_bad = False
        resumed = self.command('deploy','resume','--operation-id',pending['operation_id'])
        self.assertEqual(resumed['status'],'COMPLETE', self.gate_results)
        self.assertFalse(self.new_adapter.db_enabled)
        self.assertEqual(self.trace.count('data-recreated'),1)

    def test_public_unchanged_location_reuses_prepared_revision(self):
        self.location_change = False
        self.prepare(original_on=False)
        before = (self.target/'.env').read_bytes()
        identity = legacy.file_identity(self.target/'.env')
        result = self.command('deploy','apply','--plan',str(self.plan_file))
        self.assertEqual(result['status'],'COMPLETE', self.gate_results)
        self.assertEqual(self.app.store.current().revision,'prepared')
        self.assertEqual((self.target/'.env').read_bytes(),before)
        self.assertEqual(legacy.file_identity(self.target/'.env'),identity)
        self.assertEqual(next(iter(self.worker.rows.values()))['State']['Status'],'created')
        self.assertNotIn('enable',self.new_adapter.calls)

    def test_public_double_file_interruption_fresh_resume_uses_same_effective_target(self):
        self.prepare()
        original_replace = legacy.os.replace
        def interrupted(source, destination):
            if Path(destination) == self.target/'docker-compose.yml':
                raise ReleaseError('TEST_SECOND_FILE_INTERRUPTED')
            return original_replace(source,destination)
        # Compose template bytes often remain unchanged when only HOST values
        # change. Interrupt the durable journal after the new env inode lands;
        # this exercises the real two-file receipt's partial publication.
        original_fsync = __import__('runtime_release.core',fromlist=['fsync_directory']).fsync_directory
        held = {'fired':False}
        def fail_after_env(directory):
            if Path(directory) == self.target and not held['fired']:
                held['fired']=True
                raise ReleaseError('TEST_ENV_DURABILITY_UNKNOWN')
            return original_fsync(directory)
        with patch('runtime_release.core.fsync_directory',side_effect=fail_after_env):
            pending = self.command('deploy','apply','--plan',str(self.plan_file))
        self.assertTrue(held['fired'])
        self.assertEqual(pending['status'],'UNKNOWN')
        self.assertNotIn('writers-started',self.trace)
        env_identity = legacy.file_identity(self.target/'.env')
        resumed = self.command('deploy','resume','--operation-id',pending['operation_id'])
        self.assertEqual(resumed['status'],'COMPLETE',self.gate_results)
        self.assertEqual(legacy.file_identity(self.target/'.env'),env_identity)
        self.assertEqual(self.trace.count('data-recreated'),1)
        self.assertEqual(self.old_adapter.calls.count('disable'),1)

    def test_public_partial_publication_same_bytes_new_inode_is_rejected(self):
        self.prepare()
        original_fsync = __import__('runtime_release.core',fromlist=['fsync_directory']).fsync_directory
        held = {'fired':False}
        def fail_after_env(directory):
            if Path(directory)==self.target and not held['fired']:
                held['fired']=True
                raise ReleaseError('TEST_ENV_DURABILITY_UNKNOWN')
            return original_fsync(directory)
        with patch('runtime_release.core.fsync_directory',side_effect=fail_after_env):
            pending = self.command('deploy','apply','--plan',str(self.plan_file))
        path = self.target/'.env'
        replacement = self.target/'replacement-private'
        replacement.write_bytes(path.read_bytes());replacement.chmod(0o600)
        os.replace(replacement,path)
        result = self.command('deploy','resume','--operation-id',pending['operation_id'])
        self.assertEqual(result['status'],'UNKNOWN')
        self.assertNotIn('writers-started',self.trace)
        journal = json.loads((self.app.registry_root/'journal'/(pending['operation_id']+'.json')).read_bytes())
        self.assertEqual(journal['detail'],'LEGACY_DERIVATION_EXTERNAL_DRIFT')

    def test_public_guac_fingerprint_or_data_drift_prevents_writer(self):
        self.prepare(original_on=False)
        self.guac_bad = True
        pending = self.command('deploy','apply','--plan',str(self.plan_file))
        self.assertEqual(pending['status'],'UNKNOWN')
        self.assertNotIn('writers-started',self.trace)
        self.assertTrue(self.guac_argv)
        self.assertIn('--database='+self.sample['values']['GUACAMOLE_MYSQL_DATABASE'],self.guac_argv[-1])
        self.guac_bad=False
        self.data_changed=True
        still = self.command('deploy','resume','--operation-id',pending['operation_id'])
        self.assertEqual(still['status'],'UNKNOWN')
        self.assertNotIn('writers-started',self.trace)

    def test_public_owner_metadata_failure_fresh_resume_does_not_replay_actions(self):
        self.prepare()
        from runtime_release import application
        write = application.atomic_write
        def fail_owner(path,*args,**kwargs):
            if Path(path)==self.app.registry_root/'owner/current.json':
                raise ReleaseError('TEST_OWNER_PUBLICATION_UNKNOWN')
            return write(path,*args,**kwargs)
        with patch('runtime_release.application.atomic_write',side_effect=fail_owner):
            pending=self.command('deploy','apply','--plan',str(self.plan_file))
        self.assertEqual(pending['status'],'FINALIZATION_PENDING')
        counts=(self.old_adapter.calls.count('disable'),self.old_adapter.calls.count('up'),self.new_adapter.calls.count('enable'))
        resumed=self.command('deploy','resume','--operation-id',pending['operation_id'])
        self.assertEqual(resumed['status'],'COMPLETE',self.gate_results)
        self.assertEqual((self.old_adapter.calls.count('disable'),self.old_adapter.calls.count('up'),self.new_adapter.calls.count('enable')),counts)

    def test_public_resolved_bytes_drift_is_rejected_before_writer(self):
        self.prepare()
        self.gate_bad=True
        pending=self.command('deploy','apply','--plan',str(self.plan_file))
        self.assertEqual(pending['status'],'UNKNOWN')
        with (self.target/'.env').open('ab') as stream:
            stream.write(b'OTHER=external\n')
        self.gate_bad=False
        result=self.command('deploy','resume','--operation-id',pending['operation_id'])
        self.assertEqual(result['status'],'UNKNOWN')
        self.assertNotIn('writers-started',self.trace)
        journal=json.loads((self.app.registry_root/'journal'/(pending['operation_id']+'.json')).read_bytes())
        self.assertEqual(journal['detail'],'LEGACY_DERIVATION_EXTERNAL_DRIFT')

    def test_derived_journal_reaches_original_root_parent_fd_and_image_boundary(self):
        self.prepare()
        self.gate_bad=True
        pending=self.command('deploy','apply','--plan',str(self.plan_file))
        self.assertEqual(pending['status'],'UNKNOWN')
        journal_path=self.app.registry_root/'journal'/(pending['operation_id']+'.json')
        journal=json.loads(journal_path.read_bytes())
        # Original root requires the product's actual high mutex path. This
        # disposable process uses that real FD, unchanged source and parser;
        # only its external Docker child is redirected to a bounded rejection.
        from runtime_release.locks import HighMutex, DEFAULT_HIGH_LOCK_PATH
        journal.update(high_lock_path=str(DEFAULT_HIGH_LOCK_PATH),phase='ACTIVE_SELECTED',status='IN_PROGRESS')
        journal_path.write_bytes(canonical_bytes(journal));journal_path.chmod(0o600)
        trace=self.root/'root-child-trace.jsonl'
        child=self.bins/'root-docker-boundary'
        python=str(Path(sys.executable).resolve())
        child.write_text(f'#!{python}\nimport sys,json,subprocess\nfrom pathlib import Path\n'
            + f'with Path({str(trace)!r}).open("a") as stream:stream.write(json.dumps(sys.argv[1:])+"\\n")\n'
            + f'if sys.argv[1:2]==["compose"] and ("config" in sys.argv or "version" in sys.argv):\n raise SystemExit(subprocess.run([{os.environ["REMOTEOPS_TEST_COMPOSE"]!r},*sys.argv[1:]]).returncode)\n'
            + 'raise SystemExit(42)\n')
        child.chmod(0o755)
        original=self.target/'scripts/proxmox-refresh-control.sh'
        driver=self.root/'root-parent-fd-boundary.py'
        driver.write_text('import os,re,subprocess,sys,fcntl\nfrom pathlib import Path\n'
            + f'original=Path({str(original)!r});root=Path({str(self.target)!r});docker={str(child)!r}\n'
            + 'real=subprocess.Popen\ndef effect(argv,*args,**kwargs):\n if argv[0]=="docker":argv=[docker,*argv[1:]]\n return real(argv,*args,**kwargs)\nsubprocess.Popen=effect\n'
            + 'code=re.findall(r"<<\'PY\'\\n(.*?)\\nPY",original.read_text(),re.S)[-1]\n'
            + f'sys.argv=[str(original),str(root),str(os.getppid()),str(original),"enable","--reason","ACTIVATION_BEGIN","--parent-fd",sys.argv[1],"--parent-journal",{str(journal_path)!r}]\n'
            + 'exec(compile(code,str(original),"exec"),{"__name__":"__main__"})\n')
        with HighMutex(DEFAULT_HIGH_LOCK_PATH) as high:
            shell=('umask 077; exec 9<>/run/lock/remote-ops-p2-003-proxmox-refresh-control.lock; '
                   'flock -n 9 || exit 71; '+shlex.quote(python)+' -I -B '+shlex.quote(str(driver))+' '+str(high.fd)+'; rc=$?; exit "$rc"')
            result=subprocess.run(['/bin/bash','-c',shell],
                pass_fds=(high.fd,),capture_output=True,timeout=30,
                env={'PATH':'/usr/local/bin:/usr/bin','HOME':str(self.root),'LANG':'C.UTF-8'})
        self.assertNotEqual(result.returncode,0)
        self.assertTrue(trace.exists(),result.stdout.decode()+result.stderr.decode())
        rows=[json.loads(line) for line in trace.read_text().splitlines()]
        self.assertTrue(any(row[:2]==['image','inspect'] for row in rows),rows)
        self.assertNotIn(b'PARENT_JOIN_UNTRUSTED',result.stdout+result.stderr)
        self.assertNotIn(b'CONTROL_PRECONDITION_CHANGED',result.stdout+result.stderr)

    def test_public_none_worker_is_created_off_without_enable_or_db_write(self):
        self.worker.rows.clear()
        self.sample['objects']['proxmox-refresh-worker']={'id':None,'absent':True,
            'project':self.sample['values']['COMPOSE_PROJECT_NAME'],'service':'proxmox-refresh-worker'}
        self.prepare(original_on=False)
        result=self.command('deploy','apply','--plan',str(self.plan_file))
        self.assertEqual(result['status'],'COMPLETE')
        self.assertEqual(next(iter(self.worker.rows.values()))['State']['Status'],'created')
        self.assertNotIn('enable',self.new_adapter.calls)
        self.assertTrue(all(not any(word in command for word in ('start','UPDATE','INSERT','DELETE')) for command in self.worker.calls))

    def test_public_worker_unknown_fresh_confirmation_never_recreates_or_rolls_back_after_enable(self):
        self.prepare()
        self.hold='worker-unconfirmed'
        pending=self.command('deploy','apply','--plan',str(self.plan_file))
        self.assertEqual(pending['status'],'UNKNOWN')
        count=sum(command[:2]==['docker','compose'] for command in self.worker.calls)
        still=self.command('deploy','resume','--operation-id',pending['operation_id'])
        self.assertEqual(still['status'],'UNKNOWN')
        self.assertEqual(sum(command[:2]==['docker','compose'] for command in self.worker.calls),count)
        self.hold=None
        done=self.command('deploy','resume','--operation-id',pending['operation_id'])
        self.assertEqual(done['status'],'COMPLETE')
        self.assertEqual(sum(command[:2]==['docker','compose'] for command in self.worker.calls),count)
        again=self.command('deploy','resume','--operation-id',pending['operation_id'])
        self.assertEqual(again['status'],'COMPLETE')
        self.assertEqual(sum(command[:2]==['docker','compose'] for command in self.worker.calls),count)
        self.assertEqual(next(iter(self.worker.rows.values()))['State']['Status'],'running')

    def test_public_running_worker_rejected_before_create_or_writer_start(self):
        self.prepare(original_on=False)
        self.hold='worker-running'
        result=self.command('deploy','apply','--plan',str(self.plan_file))
        self.assertEqual(result['status'],'UNKNOWN')
        self.assertNotIn('writers-started',self.trace)
        self.assertFalse(any(command[:2]==['docker','compose'] for command in self.worker.calls))
        journal=json.loads((self.app.registry_root/'journal'/(result['operation_id']+'.json')).read_bytes())
        self.assertEqual(journal['migration_effects']['stage-worker']['state'],'NOT_ISSUED')
