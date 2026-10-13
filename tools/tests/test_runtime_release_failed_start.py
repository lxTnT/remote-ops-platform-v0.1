"""Fixed rc.5 host recovery; Docker/SQL and admission are synthetic boundaries."""
import copy,io,json,os,subprocess,sys,tarfile,tempfile,unittest
from contextlib import contextmanager
from datetime import datetime,timedelta,timezone
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch
sys.path.insert(0,str(Path(__file__).parents[1]))
from runtime_release import legacy
from runtime_release.application import RuntimeApplication
from runtime_release.cli import main
from runtime_release.core import ReleaseError,canonical_bytes,file_identity,sha256
from runtime_release.operations import OperationPlan

CHILD='3fc266e8-8a60-435c-b1ec-0833601155d7'
SOURCE='a60e446f5d46bad32cf2c326b1da2c3d42fab8c6'
ROOT='/opt/remote-ops-platform/v0.11.0-rc.5'

class FailedStartTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Read the real accepted historical script, never invoke Docker/SSH.
        fixed=Path('/tool-input/f2-source/deploy/p2-003/scripts/fe012-21-contract-preflight.sh')
        cls.script=fixed.read_bytes() if fixed.is_file() else subprocess.run(
            ['git','show',legacy.F2_SOURCE+':deploy/p2-003/scripts/fe012-21-contract-preflight.sh'],
            cwd=Path(__file__).parents[2],capture_output=True,check=True,timeout=20).stdout
        assert len(cls.script)==34107 and sha256(cls.script)=='3dece946d39d478b224744680900032fc434d759f3146ee8a7e0dfeef1730183'

    def setUp(self):
        if os.name=='nt':
            sync=patch('runtime_release.core.fsync_directory',lambda path:None)
            sync.start();self.addCleanup(sync.stop)  # Linux durability is inherited; Windows directory sync is synthetic.
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.directory=Path(self.tmp.name);self.rows={};self.calls=[];self.bad_script=False;self.idle=True
        for index,role in enumerate((*legacy.WRITERS,*legacy.DATA_ROLES),1):
            image=('sha256:dfeeebb62f9eeda7fbedfa818db09a6e2b81d411e4d1ce900d8b7e482a979725' if role=='gateway' else 'sha256:ebd07cee1528bc6aa05bbacaf0b8e5d0f09bf61c11d268e42639e9a0e58471b9')
            self.rows[role]={'Id':f'{index:064x}','Image':image,'Config':{'Image':'synthetic','Env':[],'Cmd':['synthetic'],'Entrypoint':[],'User':'0','Labels':{'com.docker.compose.project':'synthetic','com.docker.compose.service':role,'org.opencontainers.image.revision':legacy.F2_SOURCE}},'Mounts':[],'HostConfig':{'PortBindings':{}},'NetworkSettings':{'Networks':{}},'State':{'Status':'created','Running':False,'Restarting':False,'Pid':0,'Paused':False,'OOMKilled':False,'ExitCode':0}}
        for role in legacy.D122_STARTUP_FAILURE_ROLES:self.state(role,'running',100)
        objects={r:legacy.container_identity(self.rows[r]) for r in legacy.WRITERS}
        states={r:legacy.MigrationRuntime._writer_state(self.rows[r]) for r in legacy.WRITERS}
        failures={}
        for role in legacy.D122_STARTUP_FAILURE_ROLES:
            p=self.directory/(role+'.log');p.write_bytes(b'FE012_21_PREFLIGHT=FAIL REASON=LAYOUT_PARENT_INVALID\n');p.chmod(0o600)
            failures[role]={'code':'LAYOUT_PARENT_INVALID','before_service':True,'old_image_id':objects[role]['image_id'],'old_source_commit':legacy.F2_SOURCE,'before_state':states[role],'script_sha256':sha256(self.script),'log_path':str(p),'log_sha256':sha256(p.read_bytes()),'log_identity':file_identity(p.stat())}
        data={'objects':{r:legacy.container_identity(self.rows[r]) for r in legacy.DATA_ROLES}}
        target={'source_commit':SOURCE,'version_root':ROOT}
        now=datetime.now(timezone.utc)
        self.approval={'contract':legacy.SUPERSESSION_CONTRACT,'status':'APPROVED','approved_by':'PM','operation_id':legacy.D122_OPERATION_ID,'supersession_id':CHILD,'environment':'synthetic','project':'synthetic','current':{'writers':objects,'writer_states':states},'target':target,'retained_data':{'receipt_sha256':sha256(canonical_bytes(data)),'objects':data['objects'],'dependencies':data['objects']},'startup_boundary':{'roles':failures,'current_objects':{r:objects[r] for r in legacy.D122_STARTUP_FAILURE_ROLES},'current_conditions':{'active_business':False,'unfinished_transactions':0,'sync_running':0,'revoke_inflight':0,'undelivered_outbox':0,'pve_off':True}},'maintenance_window':{'status':'APPROVED','contract':'GOV04','exclusive':True,'environment':'synthetic','project':'synthetic','operation_id':CHILD,'target_source_commit':SOURCE,'target_version_root':ROOT,'opens_at':(now-timedelta(minutes=1)).isoformat(),'expires_at':(now+timedelta(hours=1)).isoformat()}}
        self.intent={'objects':objects,'states':states,'version_root':ROOT,'source_commit':SOURCE}
        self.plan=OperationPlan(CHILD,'deploy','synthetic','synthetic','synthetic-revision',version_root=ROOT,source_commit=SOURCE,metadata={'profile':'legacy-supersession','superseded_operation_id':legacy.D122_OPERATION_ID,'previous_source_commit':legacy.F2_SOURCE,'previous_version_root':legacy.F2_VERSION_ROOT,'target_env_sha256':'a'*64,'target_compose_sha256':'b'*64})
        self.context={'operation_id':CHILD,'kind':'deploy','status':'FAILED','detail':'SUPERSESSION_WRITER_STATE_CHANGED','supersession_contract':legacy.SUPERSESSION_CONTRACT,'superseded_operation_id':legacy.D122_OPERATION_ID,'supersession_phase':'TARGET_BOUND','plan':self.plan.as_dict(),'approval_sha256':sha256(canonical_bytes(self.approval)),'approval_identity':{},'supersession_effects':{'supersession-stop-current-writers':{'state':'NOT_ISSUED','intent':copy.deepcopy(self.intent)}},'data_receipt':data}
        self.ext=legacy.MigrationRuntime.__new__(legacy.MigrationRuntime);self.ext.plan=self.plan;self.ext.registry=self.directory;self.ext.root=Path(ROOT);self.ext.operation_context=self.context;self.ext.supersession_approval=self.approval;self.ext._service=lambda role:copy.deepcopy(self.rows[role]);self.ext.reader=SimpleNamespace(run=self.read)
        self.ext.supersession_current_conditions=lambda: {'synthetic_SQL_idle':True} if self.idle else None
        self.ext.assert_data=Mock();self.ext.validate_retained_data_compatibility=Mock()

    def state(self,role,status,pid=0):
        self.rows[role]['State'].update(Status=status,Running=status in {'running','restarting'},Restarting=status=='restarting',Pid=pid,Paused=False,OOMKilled=False,ExitCode=1)

    def read(self,argv,**kwargs):
        if argv[:2]==['docker','cp']:
            body=self.script if not self.bad_script else b'!'+self.script[1:]
            stream=io.BytesIO()
            with tarfile.open(fileobj=stream,mode='w') as archive:
                item=tarfile.TarInfo('preflight');item.size=len(body);archive.addfile(item,io.BytesIO(body))
            return stream.getvalue()
        if argv[:2]==['docker','stop']:
            self.calls.append(argv)
            for row in self.rows.values():
                if row['Id'] in argv[4:]:self.state(row['Config']['Labels']['com.docker.compose.service'],'exited')
            return b''
        if argv[:2]==['docker','compose']:
            raise ReleaseError('SYNTHETIC_NEXT_BOUNDARY_UNKNOWN')
        raise AssertionError(argv)

    def test_running_restart_reverse_and_pid_changes(self):
        before=canonical_bytes(self.intent)
        for status,pid in [('restarting',0),('running',200),('exited',0)]:
            with self.subTest(status=status):
                for role in legacy.D122_STARTUP_FAILURE_ROLES:self.state(role,status,pid)
                if status=='running':self.rows['api']['State']['ExitCode']=0
                self.ext.validate_partial_writers(self.intent)
        self.assertEqual(before,canonical_bytes(self.intent))

    def test_between_before_and_action_change_still_stops_all_three(self):
        self.ext.validate_partial_writers(self.intent)
        for role in legacy.D122_STARTUP_FAILURE_ROLES:self.state(role,'restarting')
        self.state('gateway','exited')
        self.context['supersession_effects']['supersession-stop-current-writers']['state']='ISSUED'
        self.ext.stop_partial_writers(self.intent)
        self.assertEqual(len(self.calls),1)
        self.assertEqual(set(self.calls[0][4:]),{self.rows[r]['Id'] for r in legacy.D122_STARTUP_FAILURE_ROLES})
        receipt=self.ext.confirm_partial_writers_stopped(self.intent)
        self.assertTrue(receipt['stopped'])
        effect=self.context['supersession_effects']['supersession-stop-current-writers'];effect.update(state='CONFIRMED',receipt=receipt)
        self.context['supersession_phase']='WRITERS_STOPPED'
        self.ext.assert_partial_writers_stopped(receipt)
        self.state('api','running',300)
        with self.assertRaisesRegex(ReleaseError,'SUPERSESSION_WRITER_STOP_RECEIPT_DRIFT'):self.ext.assert_partial_writers_stopped(receipt)
        with self.assertRaisesRegex(ReleaseError,'SUPERSESSION_WRITER_STATE_CHANGED'):
            self.ext.validate_partial_writers({'objects':self.intent['objects'],'states':receipt['states'],'version_root':ROOT,'source_commit':SOURCE})

    def test_negative_state_identity_evidence_and_normal_role(self):
        cases=[('oom',lambda:self.rows['api']['State'].update(OOMKilled=True)),('paused',lambda:self.rows['api']['State'].update(Paused=True)),('dead',lambda:self.state('api','dead')),('pid_boolean',lambda:self.rows['api']['State'].update(Pid=True)),('boolean_inconsistent',lambda:self.rows['api']['State'].update(Restarting=True)),('image',lambda:self.rows['api'].update(Image='sha256:'+'f'*64)),('config',lambda:self.rows['api']['Config'].update(Cmd=['different'])),('mount',lambda:self.rows['api']['Mounts'].append({'Type':'bind','Source':'/different','Destination':'/new','RW':False})),('network',lambda:self.rows['api']['NetworkSettings'].update(Networks={'wrong':{'NetworkID':'f'*64}})),('wrong_script',lambda:setattr(self,'bad_script',True)),('wrong_log',lambda:Path(self.approval['startup_boundary']['roles']['api']['log_path']).write_bytes(b'changed')),('idle',lambda:setattr(self,'idle',False)),('normal_role',lambda:self.state('frontend','running',500)),('exit_not_failure',lambda:self.rows['api']['State'].update(Status='exited',Running=False,Restarting=False,Pid=0,ExitCode=0))]
        for name,change in cases:
            with self.subTest(name=name):
                self.setUp();change()
                with self.assertRaises(ReleaseError):self.ext.stop_partial_writers(self.intent)
                self.assertEqual(self.calls,[])

    def test_other_child_stage_or_changed_intent_does_not_gain_exception(self):
        for mutate in [lambda:setattr(self.ext,'plan',replace(self.plan,operation_id='different')),lambda:self.context.update(supersession_phase='WRITERS_REPLACED'),lambda:self.intent['states']['api'].update(pid=999),lambda:self.context.update(approval_sha256='f'*64)]:
            with self.subTest():
                self.setUp();self.state('api','restarting');mutate()
                with self.assertRaises(ReleaseError):self.ext.validate_partial_writers(self.intent)

    def test_stopped_failed_role_oom_or_changed_script_still_rejects(self):
        for role in legacy.D122_STARTUP_FAILURE_ROLES:self.state(role,'restarting')
        self.ext.stop_partial_writers(self.intent)
        self.rows['api']['State']['OOMKilled']=True
        self.assertIsNone(self.ext.confirm_partial_writers_stopped(self.intent))
        self.rows['api']['State']['OOMKilled']=False;self.bad_script=True
        self.assertIsNone(self.ext.confirm_partial_writers_stopped(self.intent))

    def test_public_resume_failed_not_issued_preserves_original_intent(self):
        for role in legacy.D122_STARTUP_FAILURE_ROLES:self.state(role,'restarting')
        journal=self.directory/'journal';journal.mkdir();path=journal/(CHILD+'.json');raw=canonical_bytes(self.approval);ap=self.directory/'approval.json';ap.write_bytes(raw);ap.chmod(0o600);self.context['approval_path']=str(ap);self.context['approval_identity']=file_identity(ap.stat());path.write_bytes(canonical_bytes(self.context));path.chmod(0o600)
        high=SimpleNamespace(assert_valid=lambda:None)
        @contextmanager
        def control(*args):yield high
        high.control=control
        @contextmanager
        def operation():yield high
        def save(value):path.write_bytes(canonical_bytes(value))
        engine=SimpleNamespace(adapter=SimpleNamespace(migration_runtime=self.ext),journal_dir=journal,_held_high=high,control_lock_path='synthetic',_operation_lock=operation,_assert_no_pending_except=lambda values:None,_write_journal=save,_context_plan=lambda value:OperationPlan.from_value(value['plan']),_bind_target=lambda value:None)
        app=RuntimeApplication.__new__(RuntimeApplication);app.registry_root=self.directory;app.environment='synthetic';app.engine=engine;app._ensure_runtime=lambda:None
        app._read_supersession_link=lambda old:{'child_operation_id':CHILD}
        app._validate_supersession_approval=lambda *args,**kw:(copy.deepcopy(self.approval),{'plan':{'environment':'synthetic','project':'synthetic'}},raw,file_identity(ap.stat()))
        app._read_maintenance_approval=lambda *args:None
        stdout=io.StringIO();stderr=io.StringIO()
        code=main(['--registry-root',str(self.directory),'--environment','synthetic','--version-directory',ROOT,'deploy','resume','--operation-id',CHILD],application_factory=lambda **kwargs:app,stdout=stdout,stderr=stderr)
        self.assertEqual(code,0,stderr.getvalue())
        result=json.loads(path.read_bytes());self.assertEqual(result['supersession_effects']['supersession-stop-current-writers']['state'],'CONFIRMED')
        self.assertEqual(result['supersession_phase'],'WRITERS_STOPPED')
        self.assertEqual(result['supersession_effects']['supersession-stop-current-writers']['intent'],self.intent)
        self.assertEqual(ap.read_bytes(),raw);self.assertEqual(len(self.calls),1)
        # Subsequent replacement deliberately stops at a synthetic external
        # boundary. This test claims stop/resume wiring, not a full deployment.
        self.assertEqual(result['supersession_effects']['supersession-replace-writers']['state'],'UNKNOWN')

if __name__=='__main__':unittest.main()
