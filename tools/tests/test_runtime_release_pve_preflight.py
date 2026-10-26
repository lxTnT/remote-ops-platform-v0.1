"""Ordinary native host-rejection evidence and same-ID one-attempt recovery."""
from __future__ import annotations
import io,json,os,sys,time,unittest,subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import contextmanager
from unittest.mock import patch
from uuid import uuid4
sys.path[:0]=[str(Path(__file__).parents[1]),str(Path(__file__).parent)]
from runtime_release import application
from runtime_release.core import canonical_bytes,sha256,ReleaseError
from runtime_release.operations import FakeActionAdapter,ActionOutcome
from runtime_release.cli import main as cli_main
import test_runtime_release_preflight_resume as config_fixture

Pve=application._PveEnablePreflightResume

def put(path,value):
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    path.write_bytes(value if isinstance(value,bytes) else canonical_bytes(value));path.chmod(0o600)


def capture(top,journal,high,token,*,success):
    parent=json.loads(journal.read_bytes());material=Path(parent['version_root']);op=parent['operation_id']
    sdk=journal.parent/op/'native-control-captures'/token;sdk.mkdir(mode=0o700,parents=True)
    invocation=str(uuid4());native=top/'native'/invocation;native.mkdir(mode=0o700,parents=True)
    script=material/'scripts/proxmox-refresh-control.sh';clock=time.time_ns()
    fields={'RESULT':'PASS' if success else 'FAIL','CODE':'ENABLE_CONFIRMED' if success else 'CONTROL_HOST_PREFLIGHT_FAILED',
        'CONTROL_CODE':'CONTROL_CHANGED' if success else 'NOT_ATTEMPTED','FENCE_STATE':'CONFIRMED_TRUE' if success else 'UNKNOWN',
        'DRAIN_STATE':'NOT_ATTEMPTED','RESIDUAL_PRESENT':'false'}
    stdout=''.join(k+': '+v+'\n' for k,v in fields.items()).encode()
    sdk_intent={'argv':[str(script),'enable','--reason','ACTIVATION_BEGIN','--parent-fd',str(high.fd),'--parent-journal',str(journal)],
        'action':'enable','root':str(material),'actual_script':str(script),'actual_script_sha256':sha256(script.read_bytes()),
        'interpreter':None,'host_runtime':None,'exec_continuation':None,'native_controller_binding':'',
        'parent_journal':str(journal),'parent_sha256':sha256(journal.read_bytes()),'source_commit':None,
        'plan_sha256':sha256(canonical_bytes({})),'phase':parent['phase'],'high_lock_path':str(high.path),
        'control_lock_path':str(top/'control.lock'),'parent_fd':high.fd,'issued_at_ns':clock}
    put(sdk/'intent.json',sdk_intent);put(sdk/'stdout.private',stdout);put(sdk/'stderr.private',b'')
    prefix=['docker','compose','--project-name',parent['project'],'--project-directory',str(material),
            '--env-file',str(material/'.env'),'-f',str(material/'docker-compose.yml')]
    commands=[prefix+['--profile','admin','config','--format','json'],
        ['docker','image','inspect','--format','{{.Id}}','remote-ops/api:v2'],
        ['docker','image','inspect','--format','{{index .Config.Labels "org.opencontainers.image.revision"}}','remote-ops/api:v2'],
        prefix+['ps','-aq','proxmox-refresh-worker'],['docker','inspect','d'*64],['bash',str(material/'scripts/ubuntu-preflight.sh')]]
    if success:commands.append(['synthetic','normal-native-enable-effect'])
    children=[]
    for number,argv in enumerate(commands,1):
        ci={'argv':argv,'native_invocation_id':invocation,'action':'enable','material_root':str(material),
            'source_commit':parent['source_commit'],'phase':'enable','parent_phase':parent['phase'],
            'protocol_kind':'','protocol_mode':'','plan_sha256':sdk_intent['plan_sha256'],
            'parent_journal':str(journal),'parent_fd':high.fd,'high_lock_path':str(high.path),
            'control_lock_path':sdk_intent['control_lock_path'],'control_fd':9,'issued_at_ns':clock+number}
        body=b'{}\n'
        if number==4:body=('d'*64+'\n').encode()
        if number==5:body=canonical_bytes([{'Id':'d'*64,'State':{'Running':False}}])
        name='out.'+str(number)
        put(native/(name+'.intent.json'),ci);put(native/name,body);put(native/(name+'.stderr'),b'')
        cr={'exit':0 if success or number!=6 else 1,'timeout':False,'stdout':str(native/name),
            'stderr':str(native/(name+'.stderr')),'stdout_sha256':sha256(body),'stderr_sha256':sha256(b''),'ended_at_ns':clock+number+20}
        put(native/(name+'.result.json'),cr)
        files={}
        for kind,suffix in [('intent','.intent.json'),('result','.result.json'),('stdout',''),('stderr','.stderr')]:
            path=native/(name+suffix);raw=path.read_bytes();files[kind]={'name':path.name,'bytes':len(raw),'sha256':sha256(raw)}
        children.append({'sequence':number,'files':files})
    returned={'contract':'C2_NATIVE_CAPTURE_CHAIN_V1','children':children,'native_invocation_id':invocation,
        'operation_id':op,'action':'enable','result':fields['RESULT'],'code':fields['CODE'],'control_code':fields['CONTROL_CODE'],
        'fence_state':fields['FENCE_STATE'],'material_root':str(material),'source_commit':parent['source_commit'],
        'actual_script_path':str(script),'actual_script_sha256':sdk_intent['actual_script_sha256'],
        'binding_path':None,'binding_sha256':None,'controller_source':None,'plan_sha256':sdk_intent['plan_sha256'],
        'parent_sha256':sdk_intent['parent_sha256'],'parent_journal':str(journal)}
    put(native/'native-return.json',returned)
    put(sdk/'outcome.json',{'status':fields['RESULT'],'code':fields['CODE'],'fields':fields,'exit':0 if success else 1,
        'timeout':False,'stdout_sha256':sha256(stdout),'stderr_sha256':sha256(b''),'stdout_path':str(sdk/'stdout.private'),
        'stderr_path':str(sdk/'stderr.private'),'parent_journal':str(journal),'ended_at_ns':clock+100,
        'host_runtime':None,'interpreter':None,'exec_continuation':None})
    return native,sdk,ActionOutcome(fields['RESULT'],fields['CODE'],fields=fields)


class Adapter(FakeActionAdapter):
    child_acquires_control_lock=True
    def __init__(self,top):
        self.top=Path(top)
        enabled=json.loads((self.top/'control-state.json').read_bytes())['enabled'] if (self.top/'control-state.json').exists() else False
        super().__init__(db_enabled=enabled,env_enabled=True);self.success=False;self.mode='return'
    def enable(self,*,reason,parent_lock,journal_path):
        self.calls.append('enable')
        token=getattr(self,'native_capture_id',str(uuid4()))
        with parent_lock.control(self.top/'control.lock'):
            native,sdk,outcome=capture(self.top,journal_path,parent_lock,token,success=self.success)
        self.last_native,self.last_sdk=native,sdk
        if self.success:
            self.db_enabled=True;self.admission=True;self.worker_state='RUNNING'
            put(self.top/'control-state.json',{'enabled':True})
        if self.mode=='lost-return':raise Lost()
        if self.mode=='unknown':
            value=json.loads((sdk/'outcome.json').read_bytes());value.update(status='UNKNOWN',timeout=True)
            put(sdk/'outcome.json',value)
            return ActionOutcome('UNKNOWN','CONTROL_COMMIT_UNKNOWN')
        return outcome

class Lost(BaseException):pass

@contextmanager
def app_context(top):
    with config_fixture.facade(top) as app:
        adapter=Adapter(top);app.adapter=app._injected_adapter=app.engine.adapter=adapter
        with patch.object(Pve,'NATIVE_BASE',Path(top)/'native'), \
             patch.object(Pve,'_containers',return_value=json.loads((Path(top)/'containers.json').read_bytes())), \
             patch.object(Pve,'_activity',return_value={}),patch.object(Pve,'_host_preflight'):
            yield app

def prepare(top):
    top=Path(top);config_op=config_fixture.prepare(top,capability=True,native_material=True)
    with config_fixture.facade(top) as app:
        result=config_fixture.Preflight(app,config_op,top/'approval.json').run();assert result.status=='COMMITTED'
    with app_context(top) as app:
        result=app.engine.pve('enable');assert result.status=='FAIL'
        journal=max((app.registry_root/'journal').glob('*.json'),key=lambda x:x.stat().st_mtime_ns)
        old=json.loads(journal.read_bytes());op=old['operation_id'];native,sdk=app.adapter.last_native,app.adapter.last_sdk
        request=Pve(app,op,top/'pve-approval.json');records,parent=Pve.failure_evidence(app.engine,old,native,sdk)
        revision=app.store.read_revision(app.store.current().revision)
        approval={'version':1,'contract':Pve.CONTRACT,'approved_by':'PM','operation_id':op,
            'original_journal':request._reference(journal,journal.read_bytes()),'environment':'synthetic','project':'synthetic',
            'source':revision.source.to_mapping(),'current_revision':revision.revision,'revision_fingerprint':revision.fingerprint,
            'native_capture':str(native),'sdk_capture':str(sdk),
            'evidence':{k:request._reference(path,raw) for k,(path,raw) in records.items()},'baseline':request.baseline('synthetic')}
        put(top/'pve-approval.json',approval)
        state=json.loads((top/'state.json').read_bytes());state.update(pve_operation=op,pve_native=str(native),pve_sdk=str(sdk));put(top/'state.json',state)
    return op

@unittest.skipUnless(os.name=='posix' and os.geteuid()==0,'POSIX root native evidence')
class PveTests(unittest.TestCase):
    def child(self,top):
        result=subprocess.run([sys.executable,'-B',str(Path(__file__).resolve()),'--resume',str(top)],capture_output=True,text=True,timeout=40)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        return json.loads(result.stdout)

    def test_complete_original_failure_chain_then_one_normal_enable_owner(self):
        with TemporaryDirectory() as directory:
            top=Path(directory);op=prepare(top)
            with app_context(top) as app:
                original=app.engine._journal_path(op).read_bytes();app.adapter.success=True
                out,err=io.StringIO(),io.StringIO()
                code=cli_main(['--registry-root',str(app.registry_root.parent),'--environment','synthetic',
                    '--version-directory',str(app.version_root),'deploy','resume','--operation-id',op,
                    '--pve-preflight-approval',str(top/'pve-approval.json')],
                    application_factory=lambda **kwargs:app,stdout=out,stderr=err)
                self.assertEqual(code,0,err.getvalue());result=json.loads(out.getvalue())
                self.assertEqual(result['status'],'PASS',result);self.assertEqual(result['phase'],'COMPLETE')
                self.assertEqual(app.adapter.calls.count('enable'),1)
                self.assertEqual((app.registry_root/'journal'/op/'pve-enable-preflight/original-journal.json').read_bytes(),original)
                self.assertNotEqual(app.adapter.last_native,Path(json.loads((top/'state.json').read_bytes())['pve_native']))
                calls=list(app.adapter.calls)
                self.assertEqual(Pve(app,op,top/'pve-approval.json').run().status,'PASS')
                self.assertEqual(app.adapter.calls,calls)
                scripts=os.environ['PREFLIGHT_OLD_SDK_SCRIPTS']
                code="""import sys,json
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from runtime_release.operations import OperationEngine,FakeActionAdapter
top=Path(sys.argv[2]);state=json.loads((top/'state.json').read_bytes());adapter=FakeActionAdapter(db_enabled=True,env_enabled=True)
engine=OperationEngine(root=Path(state['version']),environment='synthetic',project='synthetic',adapter=adapter,
 journal_dir=Path(state['registry'])/'synthetic/journal',high_lock_path=top/'high.lock',control_lock_path=top/'control.lock')
result=engine.resume(state['pve_operation'])
assert result.status=='PASS' and result.phase=='COMPLETE' and 'enable' not in adapter.calls
assert all(Path(m.__file__).is_relative_to(Path(sys.argv[1])) for name,m in sys.modules.items() if name.startswith('runtime_release'))
print('OLD_SDK_PASS_NO_ACTION')
"""
                old=subprocess.run([sys.executable,'-B','-c',code,scripts,str(top)],capture_output=True,text=True,timeout=30)
                self.assertEqual(old.returncode,0,old.stdout+old.stderr)
            continued=self.child(top)
            self.assertEqual(continued['status'],'PASS');self.assertEqual(continued['enable_calls'],0)

    def test_missing_drift_mixed_or_not_no_effect_chain_refused(self):
        for change in ('missing','drift','timeout','child-extra','parent','issued','unknown','scope','stage'):
            with self.subTest(change=change),TemporaryDirectory() as directory:
                top=Path(directory);op=prepare(top);a=json.loads((top/'pve-approval.json').read_bytes())
                native=Path(a['native_capture']);sdk=Path(a['sdk_capture'])
                if change=='missing':(native/'out.1').unlink()
                if change=='drift':put(native/'out.1',b'other')
                if change=='child-extra':put(native/'out.7',b'extra')
                if change=='timeout':
                    value=json.loads((sdk/'outcome.json').read_bytes());value['timeout']=True;put(sdk/'outcome.json',value)
                if change=='parent':
                    value=json.loads((sdk/'intent.json').read_bytes());value['parent_sha256']='f'*64;put(sdk/'intent.json',value)
                if change=='issued':
                    value=json.loads((native/'native-return.json').read_bytes());value['control_code']='CONTROL_CHANGED';put(native/'native-return.json',value)
                if change=='unknown':
                    value=json.loads((sdk/'outcome.json').read_bytes());value['status']='UNKNOWN';put(sdk/'outcome.json',value)
                if change=='scope':a['source']['source_commit']='b'*40;put(top/'pve-approval.json',a)
                if change=='stage':
                    value=json.loads((native/'out.6.intent.json').read_bytes());value['protocol_kind']='apply';put(native/'out.6.intent.json',value)
                with app_context(top) as app:
                    app.adapter.success=True
                    with self.assertRaises(ReleaseError):Pve(app,op,top/'pve-approval.json').run()
                    self.assertNotIn('enable',app.adapter.calls)

    def test_record_prefixes_before_binding_are_restartable_without_effect(self):
        for point in ('original-journal.json','approval.json','evidence-index.json','lineage.json'):
            with self.subTest(point=point),TemporaryDirectory() as directory:
                top=Path(directory);op=prepare(top)
                with app_context(top) as app:
                    original=app.engine._journal_path(op).read_bytes();persist=Pve._persist
                    def interrupt(obj,name,raw):
                        persist(obj,name,raw)
                        if name==point:raise Lost()
                    with patch.object(Pve,'_persist',new=interrupt):
                        with self.assertRaises(Lost):Pve(app,op,top/'pve-approval.json').run()
                    self.assertEqual(app.engine._journal_path(op).read_bytes(),original)
                    self.assertNotIn('enable',app.adapter.calls)
                continued=self.child(top)
                self.assertEqual(continued['status'],'PASS');self.assertEqual(continued['enable_calls'],1)

    def test_bound_and_attempt_write_points_never_dispatch_on_restart(self):
        for point in ('PVE_PREFLIGHT_BOUND','attempt.json','PVE_PREFLIGHT_ISSUING'):
            with self.subTest(point=point),TemporaryDirectory() as directory:
                top=Path(directory);op=prepare(top)
                with app_context(top) as app:
                    write=app.engine._write_journal;persist=Pve._persist
                    def interrupt_write(context):
                        write(context)
                        if context.get('phase')==point:raise Lost()
                    def interrupt_file(obj,name,raw):
                        persist(obj,name,raw)
                        if name==point:raise Lost()
                    with patch.object(app.engine,'_write_journal',side_effect=interrupt_write),patch.object(Pve,'_persist',new=interrupt_file):
                        with self.assertRaises(Lost):Pve(app,op,top/'pve-approval.json').run()
                    self.assertNotIn('enable',app.adapter.calls)
                continued=self.child(top)
                self.assertEqual(continued['status'],'UNKNOWN');self.assertEqual(continued['enable_calls'],0)
                again=self.child(top);self.assertEqual(again['enable_calls'],0)

    def test_returned_pass_recovers_only_owner_metadata_after_process_loss(self):
        with TemporaryDirectory() as directory:
            top=Path(directory);op=prepare(top)
            with app_context(top) as app:
                app.adapter.success=True;app.adapter.mode='lost-return'
                with self.assertRaises(Lost):Pve(app,op,top/'pve-approval.json').run()
                self.assertEqual(app.adapter.calls.count('enable'),1)
            continued=self.child(top)
            self.assertEqual(continued['status'],'PASS');self.assertEqual(continued['enable_calls'],0)

    def test_unknown_attempt_is_not_retried(self):
        with TemporaryDirectory() as directory:
            top=Path(directory);op=prepare(top)
            with app_context(top) as app:
                app.adapter.success=True;app.adapter.mode='unknown'
                result=Pve(app,op,top/'pve-approval.json').run();self.assertEqual(result.status,'UNKNOWN')
            continued=self.child(top)
            self.assertEqual(continued['status'],'UNKNOWN');self.assertEqual(continued['enable_calls'],0)

    def test_changed_success_capture_cannot_finalize_or_redispatch(self):
        for change in ('script','child'):
            with self.subTest(change=change),TemporaryDirectory() as directory:
                top=Path(directory);op=prepare(top)
                with app_context(top) as app:
                    app.adapter.success=True;app.adapter.mode='lost-return'
                    with self.assertRaises(Lost):Pve(app,op,top/'pve-approval.json').run()
                    if change=='script':
                        path=app.adapter.last_sdk/'intent.json';value=json.loads(path.read_bytes())
                        value['actual_script']='/other/script';put(path,value)
                    else:put(app.adapter.last_native/'out.1',b'changed')
                continued=self.child(top)
                self.assertEqual(continued['status'],'UNKNOWN');self.assertEqual(continued['enable_calls'],0)

    def test_terminal_history_rejects_retained_capture_drift(self):
        with TemporaryDirectory() as directory:
            top=Path(directory);op=prepare(top)
            with app_context(top) as app:
                app.adapter.success=True
                self.assertEqual(Pve(app,op,top/'pve-approval.json').run().status,'PASS')
                put(app.adapter.last_native/'out.1',b'changed')
                calls=list(app.adapter.calls)
                with self.assertRaises(ReleaseError):app.engine.resume(op)
                self.assertEqual(app.adapter.calls,calls)

    def test_metadata_failure_only_retries_common_tail(self):
        with TemporaryDirectory() as directory:
            top=Path(directory);op=prepare(top)
            with app_context(top) as app:
                app.adapter.success=True
                with patch.object(app.engine,'control_completion_publisher',return_value=ActionOutcome('UNKNOWN','CONTROL_COMPLETION_UNKNOWN')):
                    result=Pve(app,op,top/'pve-approval.json').run()
                    self.assertEqual(result.status,'FINALIZATION_PENDING')
                self.assertEqual(app.adapter.calls.count('enable'),1)
            continued=self.child(top)
            self.assertEqual(continued['status'],'PASS');self.assertEqual(continued['enable_calls'],0)

    def test_other_pending_baseline_and_original_id_do_not_get_exemptions(self):
        for change in ('other','env','current','not-pm','disable'):
            with self.subTest(change=change),TemporaryDirectory() as directory:
                top=Path(directory);op=prepare(top);a=json.loads((top/'pve-approval.json').read_bytes())
                if change=='not-pm':a['approved_by']='not-PM';put(top/'pve-approval.json',a)
                with app_context(top) as app:
                    if change=='other':
                        other=str(uuid4());put(app.registry_root/'journal'/(other+'.json'),{'operation_id':other,'kind':'pve','status':'UNKNOWN'})
                    if change=='env':
                        path=app.version_root/'.env';put(path,path.read_bytes()+b'\n')
                    if change=='current':a['revision_fingerprint']='f'*64;put(top/'pve-approval.json',a)
                    if change=='disable':
                        path=app.engine._journal_path(op);value=json.loads(path.read_bytes());value['action']='disable';put(path,value)
                        a['original_journal']=Pve._reference(path,path.read_bytes());put(top/'pve-approval.json',a)
                    with self.assertRaises(ReleaseError):Pve(app,op,top/'pve-approval.json').run()
                    self.assertNotIn('enable',app.adapter.calls)

    def test_host_and_activity_rejections_precede_any_attempt_marker(self):
        for where in ('host','activity'):
            with self.subTest(where=where),TemporaryDirectory() as directory:
                top=Path(directory);op=prepare(top)
                with app_context(top) as app:
                    method='_host_preflight' if where=='host' else '_activity'
                    with patch.object(Pve,method,side_effect=ReleaseError('SYNTHETIC_PREFLIGHT_REJECTED')):
                        with self.assertRaises(ReleaseError):Pve(app,op,top/'pve-approval.json').run()
                    self.assertNotIn('enable',app.adapter.calls)
                    self.assertFalse((app.registry_root/'journal'/op/'pve-enable-preflight').exists())

    def test_ordinary_pve_enable_disable_keep_common_owner_tail(self):
        with TemporaryDirectory() as directory:
            top=Path(directory);config_op=config_fixture.prepare(top,capability=True,native_material=True)
            with config_fixture.facade(top) as app:
                self.assertEqual(config_fixture.Preflight(app,config_op,top/'approval.json').run().status,'COMMITTED')
            with app_context(top) as app:
                app.adapter.success=True
                self.assertEqual(app.engine.pve('enable').status,'PASS')
                self.assertEqual(app.engine.pve('disable').status,'PASS')
                self.assertEqual(app.adapter.calls.count('enable'),1)
                self.assertEqual(app.adapter.calls.count('disable'),1)

def child(top):
    top=Path(top);state=json.loads((top/'state.json').read_bytes());op=state['pve_operation']
    with app_context(top) as app:
        app.adapter.success=True
        result=Pve(app,op,top/'pve-approval.json').run()
        print(json.dumps({'status':result.status,'phase':result.phase,'enable_calls':app.adapter.calls.count('enable')}))

if __name__=='__main__':
    if len(sys.argv)>1 and sys.argv[1]=='--resume':child(sys.argv[2])
    else:unittest.main()
