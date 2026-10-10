"""Default actual-reader lifecycle counterexamples; only process replies vary."""
import copy
import json
import sys
import unittest
from tempfile import TemporaryDirectory
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).parents[1]))
from runtime_release.operations import LegacySubprocessActionAdapter
from runtime_release.operations import OperationEngine,FakeActionAdapter
from runtime_release.legacy import FirstMigration
from runtime_release.legacy import container_identity, MigrationRuntime
from runtime_release import legacy
from runtime_release.core import canonical_bytes,sha256


CID='1'*64
IMAGE='sha256:'+'2'*64
NETWORK='3'*64


def row(state='running',ip='192.0.2.8'):
    return {'Id':CID,'Image':IMAGE,'Config':{'Image':'synthetic/api:old',
        'Labels':{'com.docker.compose.project':'synthetic',
                  'com.docker.compose.service':'proxmox-refresh-worker',
                  'org.opencontainers.image.revision':'1ff539a5d7bf2404860ec3a9ddf094932f763e8a'},
        'Cmd':['python','-m','app.tasks.proxmox_refresh_scheduler'],
        'Env':['APP_PROXMOX_BACKGROUND_REFRESH_ENABLED=true'],'User':'0','Entrypoint':None},
        'State':{'Status':state,'Running':state=='running','Paused':state=='paused',
                 'Restarting':state=='restarting','Pid':18 if state=='running' else 0,
                 'Health':{'Status':'healthy'},'ExitCode':0,'OOMKilled':False},
        'Mounts':[{'Type':'volume','Name':'synthetic-data','Source':'/synthetic/data',
                   'Destination':'/data','RW':True}],
        'NetworkSettings':{'Networks':{'synthetic-net':{'NetworkID':NETWORK,'IPAddress':ip,
                                                       'Gateway':'192.0.2.1','EndpointID':'4'*64}}}}


class DefaultStateTests(unittest.TestCase):
    def adapter(self):
        return LegacySubprocessActionAdapter(root=Path.cwd(),project='synthetic',control_script=Path.cwd()/'synthetic-control')

    def project(self,state,*,failed=False,multiple=False,mutate=None):
        calls=[]
        def external(argv,**kwargs):
            calls.append(argv)
            if argv[1]=='ps':
                if failed:return CompletedProcess(argv,1,stdout='')
                if '-a' not in argv and '-aq' not in argv:return CompletedProcess(argv,0,stdout='')
                output='' if state=='NONE' else CID+'\n'+('5'*64+'\n' if multiple else '')
                return CompletedProcess(argv,0,stdout=output)
            value=row(state)
            if mutate:mutate(value)
            return CompletedProcess(argv,0,stdout=json.dumps([value]))
        with patch('runtime_release.operations.subprocess.run',side_effect=external):
            value=self.adapter()._docker_worker_projection(Path.cwd(),'synthetic')
        return value,calls

    def test_default_projection_all_states_and_query_failure(self):
        for state,expected in [('running','RUNNING'),('exited','STOPPED'),('created','STOPPED'),
                               ('NONE','NONE'),('paused',None),('restarting',None),('dead',None)]:
            with self.subTest(state=state):
                value,calls=self.project(state)
                self.assertEqual(value,expected)
                self.assertTrue('-a' in calls[0] or '-aq' in calls[0])
        self.assertIsNone(self.project('NONE',failed=True)[0])
        self.assertIsNone(self.project('exited',multiple=True)[0])

    def test_default_projection_rejects_source_command_env_project_and_cid_drift(self):
        changes=(lambda value:value.update(Id='f'*64),
            lambda value:value.update(Image='not-an-image-id'),
            lambda value:value['Config']['Labels'].update({'org.opencontainers.image.revision':'f'*40}),
            lambda value:value['Config']['Labels'].update({'com.docker.compose.project':'other'}),
            lambda value:value['Config']['Labels'].update({'com.docker.compose.service':'api'}),
            lambda value:value['Config'].update(Cmd=['sh','-c','sleep 10']),
            lambda value:value['Config'].update(Env=[]),
            lambda value:value['Config'].update(Env=['APP_PROXMOX_BACKGROUND_REFRESH_ENABLED']),
            lambda value:value.update(State=[]),
            lambda value:value['Config'].update(Env=['APP_PROXMOX_BACKGROUND_REFRESH_ENABLED=true',
                                                   'APP_PROXMOX_BACKGROUND_REFRESH_ENABLED=false']))
        for change in changes:
            with self.subTest(change=changes.index(change)):
                self.assertIsNone(self.project('running',mutate=change)[0])

    def test_identity_preserves_source_config_mount_and_network_not_running_ip(self):
        before=row()
        stopped=copy.deepcopy(before)
        stopped['State'].update(Status='exited',Running=False,Pid=0)
        stopped['NetworkSettings']['Networks']['synthetic-net'].update(IPAddress='',Gateway='',EndpointID='')
        self.assertEqual(container_identity(before),container_identity(stopped))
        for mutate in ('id','source','mount','network'):
            changed=copy.deepcopy(stopped)
            if mutate=='id':changed['Id']='5'*64
            elif mutate=='source':changed['Config']['Labels']['org.opencontainers.image.revision']='a'*40
            elif mutate=='mount':changed['Mounts'][0]['Name']='other-volume'
            else:changed['NetworkSettings']['Networks']['synthetic-net']['NetworkID']='6'*64
            with self.subTest(mutate=mutate):
                self.assertNotEqual(container_identity(before),container_identity(changed))

    def test_writer_normal_stop_clears_ip_and_rejects_paused(self):
        before=row()
        before['Config']['Labels']['com.docker.compose.service']='api'
        stopped=copy.deepcopy(before)
        stopped['State'].update(Status='exited',Running=False,Pid=0)
        stopped['NetworkSettings']['Networks']['synthetic-net']['IPAddress']=''
        runtime=MigrationRuntime.__new__(MigrationRuntime)
        runtime._row=lambda cid:stopped
        intent={'api':container_identity(before)}
        self.assertIsNotNone(runtime.confirm_stopped(intent))
        stopped['State'].update(Status='paused',Paused=True)
        self.assertIsNone(runtime.confirm_stopped(intent))

    def test_default_native_stop_all_seven_writers_clears_runtime_network_fields(self):
        rows={};intent={};calls=[]
        for index,role in enumerate(legacy.WRITERS):
            value=row();value['Id']=format(index+1,'064x')
            value['Config']['Labels']['com.docker.compose.service']=role
            rows[value['Id']]=value;intent[role]=container_identity(value)
        class Reader:
            def run(self,argv,**kwargs):
                calls.append(argv)
                if argv[1]=='inspect':return canonical_bytes([rows[argv[2]]])
                if argv[1]=='network':return canonical_bytes([{'Name':'synthetic-net','Id':NETWORK}])
                if argv[1]=='stop':
                    for cid in argv[4:]:
                        value=rows[cid]
                        value['State'].update(Status='exited',Running=False,Pid=0)
                        for network in value['NetworkSettings']['Networks'].values():
                            network.update(NetworkID='',IPAddress='',Gateway='',EndpointID='')
                    return b''
                raise AssertionError(argv)
        runtime=MigrationRuntime.__new__(MigrationRuntime);runtime.reader=Reader()
        self.assertEqual(runtime.stop_writers(intent).status,'PASS')
        receipt=runtime.confirm_stopped(intent)
        self.assertEqual(set(receipt),set(legacy.WRITERS))
        self.assertTrue(all(value['normal_exit'] for value in receipt.values()))
        runtime.assert_writers_stopped({'objects':intent})
        self.assertEqual([argv for argv in calls if argv[1]=='stop'],
            [['docker','stop','--time','60',*[intent[role]['id'] for role in legacy.WRITERS]]])
        # Independent physical inspection still rejects an identity change.
        rows[intent['api']['id']]['NetworkSettings']['Networks']['synthetic-net']['NetworkID']='f'*64
        self.assertIsNone(runtime.confirm_stopped(intent))


class ConditionalStopTests(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.root=Path(temp.name).resolve()
        self.op='11111111-1111-1111-1111-111111111111'
        self.rows={};self.intent={};self.refs={}
        for index,role in enumerate((*legacy.WRITERS,'app-mysql','gateway-db')):
            value=row('exited','');value['Id']=format(index+1,'064x')
            value['Config']['Labels']['com.docker.compose.service']=role
            value['Config']['Cmd']=['synthetic-pid1',role]
            self.rows[value['Id']]=value
            if role in legacy.WRITERS:self.intent[role]=container_identity(value)
        for role in ('gateway-worker','revoke-worker','sync-worker'):
            self.rows[self.intent[role]['id']]['State']['ExitCode']=137
        self.runtime=MigrationRuntime.__new__(MigrationRuntime)
        self.runtime.registry=self.root
        self.runtime.plan=SimpleNamespace(operation_id=self.op,environment='synthetic',project='synthetic',
            source_commit='a'*40,version_root=str(self.root/'target'),
            metadata={'previous_version_root':str(self.root/'old')})
        self.runtime.values={'APP_MYSQL_DATABASE':'synthetic_app','GATEWAY_MYSQL_DATABASE':'synthetic_gateway'}
        self.now=datetime.now(timezone.utc)
        window={'status':'APPROVED','contract':'GOV04','exclusive':True,
            'environment':'synthetic','operation_id':self.op,'project':'synthetic',
            'source_commit':legacy.LEGACY_SOURCE,'version_root':str(self.root/'old'),
            'target_source_commit':'a'*40,'target_version_root':str(self.root/'target'),
            'opens_at':(self.now-timedelta(minutes=5)).isoformat(),
            'expires_at':(self.now+timedelta(minutes=5)).isoformat()}
        window_path=self.root/'legacy-maintenance-window.json'
        window_path.write_bytes(canonical_bytes(window));window_path.chmod(0o600)
        self.context={'operation_id':self.op,'migration_baseline':{'objects':{
            role:container_identity(next(item for item in self.rows.values()
                if item['Config']['Labels']['com.docker.compose.service']==role)) for role in ('app-mysql','gateway-db')}},
            'migration_effects':{'stop-writers':{'state':'UNKNOWN','issued_at':(self.now-timedelta(seconds=70)).isoformat()}}}
        self.runtime.operation_context=self.context
        self.calls=[];self.live_busy=False
        parent=self
        class Reader:
            def run(self,argv,**kwargs):
                parent.calls.append(argv)
                if argv[1]=='inspect':return canonical_bytes([parent.rows[argv[2]]])
                if argv[1]=='network':return canonical_bytes([{'Name':'synthetic-net','Id':NETWORK}])
                if 'remoteops-conditional-recheck' in argv:
                    prefix=b'1\n' if parent.live_busy else b'0\n'
                    if '--database=synthetic_app' in argv:return prefix+b'0\n'*5+b'0\t0\t0\n20261003_0024\n'
                    return prefix+b'0\n0003_fe01221_event_contract\n'
                self.fail('no mutation may be issued during receipt consumption')
        self.runtime.reader=Reader()

    def evidence(self,name,value):
        path=self.root/(name+'.json');path.write_bytes(canonical_bytes(value));path.chmod(0o600)
        return {'path':str(path),'sha256':sha256(path.read_bytes()),'identity':legacy.file_identity(path)}

    def approve(self,role):
        identity=self.intent[role];value=self.rows[identity['id']]
        now=self.now
        required={'maintenance_active':True,'idle_before':True,'queues_idle_before':True,'sync_idle_before':True,
            'pve_off':True,'native_stop_finished':True,'transactions_finished':True,'sync_running_zero':True,
            'revoke_inflight_zero':True,'undelivered_outbox_zero':True,'schema_head_unchanged':True,
            'unknown_stop_exec':False,'active_business':False}
        receipt={'contract':'DEF-014','type':'IDLE_WORKER_FORCED_STOP_CONFIRMED','approved_by':'PM',
            'pm_task_ref':'synthetic-20261003-card','decision_ref':'synthetic-DEF014-decision',
            'operation_id':self.op,'effect':'stop-writers','role':role,'cid':identity['id'],
            'source_commit':identity['source_commit'],'pid1_command':value['Config']['Cmd'],
            'stop_intent_sha256':sha256(canonical_bytes(self.intent)),
            'native_argv':['docker','stop','--time','60',*[self.intent[name]['id'] for name in legacy.WRITERS]],
            'request_at':(now-timedelta(seconds=69)).isoformat(),'finished_at':now.isoformat(),
            'expires_at':(now+timedelta(minutes=5)).isoformat(),'facts':required,'exit_code':137,'oom_killed':False,
            'evidence':{
                'events':self.evidence(role+'-events',{'cid':identity['id'],'signals':[15,9],'grace_seconds':60,
                    'sig15_at':(now-timedelta(seconds=65)).isoformat(),'sig9_at':(now-timedelta(seconds=3)).isoformat()}),
                'pid1':self.evidence(role+'-pid1',{'cid':identity['id'],'command':value['Config']['Cmd'],
                                                 'pid':1,'observed_before_stop':True}),
                'transactions':self.evidence(role+'-transactions',{'unfinished_application_transactions':0,
                                                                'measurement':'APPLICATION_TRANSACTION_BOUNDARY'}),
                'queues':self.evidence(role+'-queues',{'sync_running':0,'revoke_inflight':0,'undelivered_outbox':0}),
                'schema':self.evidence(role+'-schema',{'unchanged':True}),
                'maintenance':self.evidence(role+'-maintenance',{'active':True,'pve_off':True}),
                'current_conditions':self.evidence(role+'-current',{'operation_id':self.op,'active_business':False,
                    'unknown_stop_exec':False,'unfinished_application_transactions':0,
                    'sync_running':0,'revoke_inflight':0,'undelivered_outbox':0})}}
        path=self.root/'conditional-stop-approvals'/self.op/(role+'.json')
        path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        path.write_bytes(canonical_bytes(receipt));path.chmod(0o600)
        return path,receipt

    def test_three_roles_conditional_only_after_bound_pm_receipts_and_live_readback(self):
        self.assertIsNone(self.runtime.confirm_stopped(self.intent))
        for role in ('gateway-worker','revoke-worker','sync-worker'):self.approve(role)
        result=self.runtime.confirm_stopped(self.intent)
        self.assertIsNotNone(result)
        for role in ('gateway-worker','revoke-worker','sync-worker'):
            self.assertTrue(result[role]['conditional_accepted'])
            self.assertFalse(result[role]['normal_exit']);self.assertFalse(result[role]['graceful'])
            self.assertEqual(result[role]['defect_status'],'OPEN')
        self.assertTrue(any('information_schema.innodb_trx' in value for call in self.calls for value in call))
        self.assertFalse(any(call[1] in ('stop','start','kill','compose') for call in self.calls))

    def test_invalid_receipts_roles_oom_events_and_transaction_proof_rejected(self):
        role='sync-worker';identity=self.intent[role];value=self.rows[identity['id']]
        for mutation in ('uuid','cid','oom','transaction','events','role','expired','live-busy'):
            with self.subTest(mutation=mutation):
                path,receipt=self.approve(role)
                if mutation=='uuid':receipt['operation_id']='22222222-2222-2222-2222-222222222222'
                elif mutation=='cid':receipt['cid']='f'*64
                elif mutation=='oom':receipt['oom_killed']=True
                elif mutation=='transaction':receipt['evidence'].pop('transactions')
                elif mutation=='events':receipt['evidence'].pop('events')
                elif mutation=='role':receipt['role']='api'
                elif mutation=='expired':receipt['expires_at']=(self.now-timedelta(seconds=1)).isoformat()
                else:self.live_busy=True
                path.write_bytes(canonical_bytes(receipt))
                self.assertIsNone(self.runtime._conditional_stop_receipt(role,identity,value,self.intent))
                self.live_busy=False
        self.rows[self.intent['api']['id']]['State']['ExitCode']=137
        self.assertIsNone(self.runtime._conditional_stop_receipt('api',self.intent['api'],self.rows[self.intent['api']['id']],self.intent))

    def test_expired_live_maintenance_window_cannot_consume_conditional_receipt(self):
        for role in ('gateway-worker','revoke-worker','sync-worker'):self.approve(role)
        path=self.root/'legacy-maintenance-window.json'
        window=legacy.read_private_json(path)
        window['expires_at']=(self.now-timedelta(seconds=1)).isoformat()
        path.write_bytes(canonical_bytes(window))
        self.assertIsNone(self.runtime.confirm_stopped(self.intent))

    def test_fresh_same_uuid_effect_observes_pm_receipt_without_reissuing_stop(self):
        from runtime_release.core import ReleaseError
        from test_runtime_release_first_migration import _WindowsLock
        import os
        engine=OperationEngine(root=self.root,environment='synthetic',project='synthetic',adapter=FakeActionAdapter(),
            journal_dir=self.root/'journal',high_lock_path=self.root/'high.lock',control_lock_path=self.root/'low.lock')
        self.context.update(kind='deploy',status='UNKNOWN',phase='UNKNOWN',
            migration_phase='OLD_DRAINED',high_lock_path=str(engine.high_lock_path))
        self.context['migration_effects']['stop-writers'].update(intent=self.intent)
        patches=[]
        if os.name!='posix':
            patches=[patch('runtime_release.operations.HighMutex',_WindowsLock),
                     patch('runtime_release.core.fsync_directory',lambda path:None)]
        for item in patches:item.start();self.addCleanup(item.stop)
        def forbidden():self.fail('UNKNOWN stop must never replay')
        with engine._operation_lock() as high:
            with self.assertRaisesRegex(ReleaseError,'LEGACY_EXTERNAL_EFFECT_UNKNOWN'):
                FirstMigration(engine)._effect(self.context,high,'stop-writers',self.intent,forbidden,
                                              self.runtime.confirm_stopped)
        original=(engine.journal_dir/self.op/'UNKNOWN-stop-writers.json').read_bytes()
        for role in ('gateway-worker','revoke-worker','sync-worker'):self.approve(role)
        persisted=legacy.read_private_json(engine.journal_dir/(self.op+'.json'))
        self.runtime.operation_context=persisted
        with engine._operation_lock() as high:
            confirmed=FirstMigration(engine)._effect(persisted,high,'stop-writers',self.intent,forbidden,
                                                    self.runtime.confirm_stopped)
        self.assertTrue(confirmed['sync-worker']['conditional_accepted'])
        self.assertEqual(persisted['migration_effects']['stop-writers']['state'],'CONDITIONAL_CONFIRMED')
        self.assertEqual((engine.journal_dir/self.op/'UNKNOWN-stop-writers.json').read_bytes(),original)
