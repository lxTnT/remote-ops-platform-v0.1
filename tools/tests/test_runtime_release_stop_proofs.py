"""Durable normal-stop evidence and bounded UNKNOWN adoption; no Docker/SQL."""
import copy,json,os,sys,time,unittest
from datetime import datetime,timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).parents[1]))
from runtime_release import legacy
from runtime_release.core import canonical_bytes,file_identity,sha256
from runtime_release.locks import HighMutex
import test_runtime_release_failed_start as failed
from test_runtime_release_failed_start import CHILD,ROOT,SOURCE

class StopProofTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        failed.FailedStartTests.setUpClass();cls.script=failed.FailedStartTests.script

    def setUp(self):
        failed.FailedStartTests.setUp(self)
        self.empty_frontend=False;self.bad_events=False;self.event_reads=[]
        for role,sig in [('frontend','SIGQUIT'),('guacamole',None)]:
            self.rows[role]['Config']['StopSignal']=sig
            self.rows[role]['Image']='sha256:'+('c' if role=='frontend' else 'd')*64
            self.state(role,'running',500)
        self.approval['current']['writers']={r:legacy.container_identity(self.rows[r]) for r in legacy.WRITERS}
        self.approval['current']['writer_states']={r:self.ext._writer_state(self.rows[r]) for r in legacy.WRITERS}
        for r in legacy.D122_STARTUP_FAILURE_ROLES:
            self.approval['startup_boundary']['roles'][r]['before_state']=self.approval['current']['writer_states'][r]
        self.intent={'objects':self.approval['current']['writers'],'states':self.approval['current']['writer_states'],'version_root':ROOT,'source_commit':SOURCE}
        self.context['approval_sha256']=sha256(canonical_bytes(self.approval))
        self.context['supersession_effects']['supersession-stop-current-writers']['intent']=copy.deepcopy(self.intent)
        self.ext.reader.run=self.read

    def state(self,*args):return failed.FailedStartTests.state(self,*args)

    def read(self,argv,**kwargs):
        if argv[:3]==['docker','image','inspect']:
            row=next(x for x in self.rows.values() if x['Image']==argv[3])
            return canonical_bytes([{'Id':row['Image'],'Config':{'StopSignal':row['Config'].get('StopSignal')}}])
        if argv[:2]==['docker','stop']:
            self.calls.append(argv);time.sleep(0.002)
            for role,row in self.rows.items():
                if row['Id'] in argv[4:]:
                    self.state(role,'exited');row['State']['ExitCode']=143 if role=='guacamole' else 0 if role=='frontend' else 1;row['State']['FinishedAt']=datetime.now(timezone.utc).isoformat()
            return b'synthetic checked stop output\n'
        if argv[:2]==['docker','events']:
            cid=next(x for x in argv if x.startswith('container=')).split('=',1)[1]
            role=next(r for r,x in self.rows.items() if x['Id']==cid);self.event_reads.append(role)
            if role=='frontend' and self.empty_frontend:return b''
            row=self.rows[role];nano=int(datetime.fromisoformat(row['State']['FinishedAt']).timestamp()*10**9)
            values=[]
            for action in ('kill','die','stop'):
                attrs={'signal':str(3 if role=='frontend' else 15)} if action=='kill' else {'exitCode':str(row['State']['ExitCode'])} if action=='die' else {}
                if self.bad_events and action=='kill':attrs['signal']='9'
                values.append({'Type':'container','Action':action,'Actor':{'ID':cid,'Attributes':attrs},'time':nano//10**9,'timeNano':nano})
            return b''.join(canonical_bytes(x) for x in values)
        return failed.FailedStartTests.read(self,argv,**kwargs)

    def test_sigquit_and_default_sigterm_durable_confirmation(self):
        result=self.ext.stop_partial_writers(self.intent)
        self.assertEqual(result.status,'PASS')
        self.assertEqual(result.fields['events']['frontend']['signals'],[3])
        self.assertEqual(result.fields['events']['guacamole']['signals'],[15])
        self.assertFalse(result.fields['events']['guacamole']['normal_exit'])
        self.assertTrue(result.fields['events']['guacamole']['expected_sigterm'])
        self.assertFalse(result.fields['events']['guacamole']['graceful_shutdown_verified'])
        self.assertEqual(result.fields['events']['guacamole']['event_trace'],'VERIFIED')
        self.ext.reader.run=lambda argv,**kw: b'' if argv[:2]==['docker','events'] else self.read(argv,**kw)
        receipt=self.ext.confirm_partial_writers_stopped(self.intent)
        self.assertTrue(receipt['stopped']);self.assertTrue(receipt['events']['frontend']['graceful_shutdown_verified'])

    def test_empty_first_actor_still_preserves_second_and_command_return(self):
        self.empty_frontend=True
        self.assertEqual(self.ext.stop_partial_writers(self.intent).status,'UNKNOWN')
        directory=self.ext._stop_proof_directory()
        self.assertEqual(self.event_reads,['frontend','guacamole'])
        self.assertEqual((directory/'frontend.events.raw').read_bytes(),b'')
        self.assertTrue((directory/'guacamole.events.raw').read_bytes())
        self.assertEqual(json.loads((directory/'command-return.json').read_bytes())['returncode'],0)
        self.assertIsNone(self.ext.confirm_partial_writers_stopped(self.intent))

    def test_sigkill_oom_and_raw_tamper_rejected(self):
        self.bad_events=True;self.assertEqual(self.ext.stop_partial_writers(self.intent).status,'UNKNOWN')
        self.assertIsNone(self.ext.confirm_partial_writers_stopped(self.intent))
        self.setUp();self.ext.stop_partial_writers(self.intent)
        self.rows['frontend']['State']['OOMKilled']=True;self.assertIsNone(self.ext.confirm_partial_writers_stopped(self.intent))
        self.rows['frontend']['State']['OOMKilled']=False
        (self.ext._stop_proof_directory()/'frontend.events.raw').write_bytes(b'changed')
        self.assertIsNone(self.ext.confirm_partial_writers_stopped(self.intent))

    def adoption_fixture(self):
        # Fixed input pins are substituted for a synthetic controller/call;
        # hashing, private file/FD reads and the real adoption consumer run.
        for role in legacy.WRITERS:
            if role in ('revoke-worker','gateway-worker'):continue
            self.state(role,'exited');self.rows[role]['State']['ExitCode']=0 if role=='frontend' else 143 if role=='guacamole' else 1
            self.rows[role]['State']['FinishedAt']='2026-10-13T11:17:12.004553609Z' if role=='frontend' else '2026-10-13T11:17:12.016595225Z'
        for role in ('revoke-worker','gateway-worker'):self.rows[role]['State']['FinishedAt']='0001-01-01T00:00:00Z'
        effect=self.context['supersession_effects']['supersession-stop-current-writers']
        effect.update(state='UNKNOWN',issued_at='2026-10-13T11:17:10.278278+00:00',returned_at='2026-10-13T11:17:12.292030+00:00',returned={'status':'UNKNOWN','code':'SUPERSESSION_NORMAL_STOP_EVENTS_UNVERIFIED','fields':{}})
        self.context.update(status='UNKNOWN',approval_path=str(self.directory/'approval.json'))
        def store(name,value,raw=False):
            p=self.directory/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(value if raw else canonical_bytes(value));p.chmod(0o600);return self.ext._stop_file_reference(p)
        ap=store('approval.json',self.approval);self.context['approval_identity']=ap['identity']
        old=store('old.json',{'synthetic_old':True});self.approval['old']={'journal_sha256':old['sha256'],'journal_identity':old['identity']}
        ap=store('approval.json',self.approval);self.context.update(approval_sha256=ap['sha256'],approval_identity=ap['identity'])
        link=store('journal/'+legacy.D122_OPERATION_ID+'/supersession-link.json',{'old_operation_id':legacy.D122_OPERATION_ID,'child_operation_id':CHILD,'approval_sha256':ap['sha256']})
        unknown=store('unknown.json',self.context)
        controller_root=self.directory/'controller';names=['tools/remoteops.py']+['tools/runtime_release/'+n+'.py' for n in ('__init__','core','layout','material','config','locks','owner','operations','application','legacy','cli')]
        files={}
        for name in names:
            p=controller_root/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(b'synthetic frozen import input\n');p.chmod(0o600);files[name]=self.ext._stop_file_reference(p)
        controller={'source_commit':'3a09fd50af54af1883f94de24131eca349a955f7','root':str(controller_root),'files':files}
        publish=store('controller.json',{'controller':controller})
        call=store('call.json',{'controller':controller,'target_artifact_source':SOURCE,'child':CHILD})
        stdout=store('execution.stdout',b'synthetic CLI UNKNOWN\n',raw=True)
        execution=store('execution.json',{'exit':0,'journal':copy.deepcopy(self.context),'stdout_sha256':stdout['sha256']})
        authority=store('authority.md','当前已发停止的确认与证据缺口裁定 本次可以按受限综合证明确认已停止 graceful_shutdown_verified=false'.encode(),raw=True)
        site=store('site.txt',b'synthetic maintenance\n',raw=True);binding=store('site-binding.json',{'site':site['path'],'maintenance_sha256':site['sha256']})
        writers=store('writers.json',{r:{'object':legacy.container_identity(x),'state':self.ext._writer_state(x),'exit_code':x['State']['ExitCode'],'finished_at':x['State']['FinishedAt']} for r,x in self.rows.items() if r in legacy.WRITERS})
        images=store('images.json',{r:{'Id':self.rows[r]['Image'],'Config':{'StopSignal':self.rows[r]['Config'].get('StopSignal')}} for r in ('frontend','guacamole')})
        record={'contract':'GOV-V2-04K-RC5-STOP-ADOPTION-v1','status':'APPROVED','approved_by':'PM','operation_id':legacy.D122_OPERATION_ID,'child_operation_id':CHILD,'target_source_commit':SOURCE,'target_version_root':ROOT,'event_trace':'EVENT_TRACE_UNAVAILABLE','graceful_shutdown_verified':False,'effect':{k:effect[k] for k in ('intent','issued_at','returned_at','returned')},'references':{'authority':authority,'approval':ap,'link':link,'unknown':unknown,'old_journal':old,'actual_call':call,'execution_result':execution,'execution_stdout':stdout,'controller':publish,'site_binding':binding,'site_current':site,'writers':writers,'images':images}}
        record['original_stop_query_persisted']=False
        record['references'].update(event_query_summary=store('queries.json',{r:{'event_count':0,'events':[]} for r in ('frontend','guacamole')}),clock_query_summary=store('clock-queries.json',{'roles':{r:{'event_count':0} for r in ('frontend','guacamole')}}),event_raw_frontend=store('frontend-empty-events.raw',b'',raw=True),event_raw_guacamole=store('guacamole-empty-events.raw',b'',raw=True))
        inputs=patch.dict(legacy.RC5_STOP_ADOPTION_INPUTS,{'call_sha256':call['sha256'],'controller_root':str(controller_root),'closure_sha256':sha256(canonical_bytes({n:ref['sha256'] for n,ref in files.items()}))})
        inputs.start();self.addCleanup(inputs.stop)
        path=self.ext._stop_proof_directory()/'PM-STOP-ADOPTION.json';path.write_bytes(canonical_bytes(record));path.chmod(0o600)
        mutex=HighMutex(self.directory/'isolated-high.lock');high=mutex.acquire();self.ext.operation_high=high;self.addCleanup(high.release)
        return record,path,effect

    def test_unknown_adoption_confirm_only_stable_receipt_and_strict_replace(self):
        record,path,effect=self.adoption_fixture();original=copy.deepcopy(effect)
        engine=SimpleNamespace(_write_journal=lambda value:None)
        runner=legacy.SupersessionMigration(engine,self.approval,{})
        def forbidden_stop():raise AssertionError('UNKNOWN replayed stop')
        receipt=runner._effect(self.context,self.ext.operation_high,'supersession-stop-current-writers',self.intent,forbidden_stop,lambda intent:self.ext.confirm_partial_writers_stopped(intent,effect))
        self.assertTrue(receipt['stopped']);self.assertEqual(self.calls,[])
        for key in ('intent','issued_at','returned_at','returned'):self.assertEqual(effect[key],original[key])
        self.assertFalse(receipt['events']['frontend']['graceful_shutdown_verified'])
        self.assertIsNone(receipt['events']['frontend']['signals'])
        effect.update(state='CONFIRMED',receipt=receipt);self.context['supersession_phase']='WRITERS_STOPPED'
        self.ext.assert_partial_writers_stopped(receipt)
        self.assertEqual(self.ext.confirm_partial_writers_stopped(self.intent,effect),receipt)
        self.state('frontend','running',700)
        self.assertIsNone(self.ext.confirm_partial_writers_stopped(self.intent,effect))

    def test_adoption_wrong_binding_or_entity_rejects(self):
        for change in ('effect','time','finished','exit','data','approval','record_entity'):
            with self.subTest(change=change):
                self.setUp();record,path,effect=self.adoption_fixture()
                if change=='effect':record['effect']['returned']['code']='WRONG'
                elif change=='time':record['effect']['issued_at']='2026-10-13T11:17:00+00:00'
                elif change=='finished':self.rows['frontend']['State']['FinishedAt']='2026-10-13T11:18:00Z'
                elif change=='exit':self.rows['guacamole']['State']['ExitCode']=137
                elif change=='data':self.context['data_receipt']={'wrong':True}
                elif change=='approval':record['references']['approval']['sha256']='f'*64
                else:
                    receipt=self.ext.confirm_partial_writers_stopped(self.intent,effect);effect.update(receipt=receipt,state='CONFIRMED');old=path.read_bytes();path.unlink();path.write_bytes(old);path.chmod(0o600)
                if change in ('effect','time','approval'):path.write_bytes(canonical_bytes(record));path.chmod(0o600)
                self.assertIsNone(self.ext.confirm_partial_writers_stopped(self.intent,effect));self.assertEqual(self.calls,[])

if __name__=='__main__':unittest.main()
