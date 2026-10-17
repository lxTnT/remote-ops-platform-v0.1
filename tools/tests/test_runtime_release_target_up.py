"""Bounded tail tests. Authority/native-history seams are explicit here."""
import io
import ast
import hashlib
import json
import os
import stat
import sys
import tempfile
import threading
import time
import uuid
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0,str(Path(__file__).parents[1]))
from runtime_release.application import RuntimeApplication  # noqa: E402
from runtime_release.cli import main  # noqa: E402
from runtime_release.core import ReleaseError,canonical_bytes  # noqa: E402
from runtime_release.operations import OperationEngine,FakeActionAdapter,ActionOutcome  # noqa: E402


def formal_after_fields(plan):
    """Actual ordinary-after producer; material/H/full-role IO are explicit seams."""
    from runtime_release.operations import SubprocessActionAdapter
    from unittest.mock import patch
    adapter=SubprocessActionAdapter(root=plan.version_root,project=plan.project,
        control_script=Path(plan.version_root)/'scripts/proxmox-refresh-control.sh')
    def run(argv,**kwargs):
        role=kwargs['env']['FE012_21_HOST_ROLE']
        return SimpleNamespace(returncode=0,stdout=(
            'FE012_21_PREFLIGHT=PASS MODE=SERVICE SCOPE=HOST_SCHEMA ROLE='+role+'\n').encode())
    def read(path,**kwargs):return b'[]' if str(path).endswith('MANIFEST.json') else b'fixture'
    with patch('runtime_release.material.verify_release'),patch('runtime_release.operations.read_ordinary',side_effect=read),patch(
        'runtime_release.config.parse_env',return_value={}),patch('runtime_release.config.SubprocessComposeRenderer') as renderer,patch(
        'runtime_release.config.RUNTIME_ROLE_NAMES',()),patch('runtime_release.config.validate_rendered_runtime_secrets'),patch(
        'runtime_release.operations.subprocess.run',side_effect=run):
        renderer.return_value.render_json.return_value={'services':{},'volumes':{}}
        outcome=adapter.validate_deployment(plan,'after')
    assert outcome.status=='PASS' and outcome.fields['retained_data_verified'] is False
    return dict(outcome.fields)


def write_native_protocol_fixture(plan, reservation, capture, native_root, roles, high, low, child=None, audit_time=None):
    """Synthetic native wire producer, NOT execution of the e036 algorithm.

    Tests may execute real SQL/FD/Compose outside this producer. These two
    protocol command records are deliberately modeled and labeled as a seam.
    """
    from runtime_release.core import sha256
    child=child or str(uuid.uuid4());directory=Path(native_root)/child;directory.mkdir(mode=0o700,parents=True)
    def save(path,value):path.write_bytes(canonical_bytes(value));path.chmod(0o600)
    parent_raw=(reservation/'enable-parent.json').read_bytes();outer=json.loads((capture/'intent.json').read_bytes())
    api=roles['api']['Image'];worker=roles['proxmox-refresh-worker']['Id'];script=Path(plan.version_root)/'scripts/proxmox-refresh-control.sh'
    request={'action':'enable','api_image_digest':api,'hash_version':'proxmox-refresh-control-request-v1',
        'reason':'ACTIVATION_BEGIN','requested_enabled':True,'source_commit':plan.source_commit,
        'worker_container_id':worker,'worker_env_state':'ENABLED'}
    digest=sha256(json.dumps(request,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode());children=[]
    prefix=['docker','compose','--project-name',plan.project,'--project-directory',plan.version_root,
        '--env-file',str(Path(plan.version_root)/'.env'),'-f',str(Path(plan.version_root)/'docker-compose.yml')]
    fingerprint='f'*64
    for sequence,phase in enumerate(('PREFLIGHT','APPLY'),1):
        proof=directory/f'proof.{sequence}';lock=Path(low).stat()
        attestation={'api_image_digest':api,'action':'enable','lock_inode':f'{lock.st_dev}:{lock.st_ino}',
            'lock_path':str(low),'operation_id':child,'reason':'ACTIVATION_BEGIN','request_hash':digest,
            'source_commit':plan.source_commit,'version':'proxmox-refresh-control-attestation-v2',
            'worker_container_id':worker,'worker_env_state':'ENABLED','phase':phase,'invocation_id':child,
            'input_fingerprint':fingerprint,'preflight_ok':phase=='APPLY','preflight_worker_id':worker}
        attestation['attestation_hash']=sha256(json.dumps(attestation,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode());save(proof,attestation)
        env={'ACTION':'enable','REASON':'ACTIVATION_BEGIN','OPERATION_ID':child,'REQUEST_HASH':digest,
            'SOURCE_COMMIT':plan.source_commit,'API_IMAGE_DIGEST':api,'WORKER_CONTAINER_ID':worker,
            'WORKER_ENV_STATE':'ENABLED','PHASE':phase,'INVOCATION_ID':child,'INPUT_FINGERPRINT':fingerprint,
            'PREFLIGHT_OK':str(phase=='APPLY').lower(),'PREFLIGHT_WORKER_ID':worker,
            'ATTESTATION_PATH':'/run/remote-ops/proxmox-refresh-control-attestation'}
        argv=prefix+['--profile','admin','run','--rm','--pull','never','--no-deps','-T','--name','remote-ops-p2-003-control-'+str(uuid.uuid4()),
            '--label','org.opencontainers.image.created_by=remote-ops-proxmox-refresh-control',
            '--label','org.opencontainers.image.invocation='+child]
        for key,value in env.items():argv+=['-e','REMOTE_OPS_CONTROL_'+key+'='+value]
        argv+=['--volume',str(proof)+':'+env['ATTESTATION_PATH']+':ro','--volume',str(low)+':'+str(low)+':ro',
            '--entrypoint','/usr/local/bin/remote-ops-runtime-env','admin-cli','python','-m','app.cli','proxmox-refresh-control']
        argv+=(['inspect','--mode','preflight'] if phase=='PREFLIGHT' else ['enable','--reason','ACTIVATION_BEGIN'])
        output=directory/f'out.{sequence}';error=directory/f'out.{sequence}.stderr'
        output.write_bytes(('RESULT: PASS\nCODE: '+('ACTIVATION_PREFLIGHT_OK' if phase=='PREFLIGHT' else 'CONTROL_CHANGED')+
            '\nFENCE_STATE: '+('CONFIRMED_FALSE' if phase=='PREFLIGHT' else 'CONFIRMED_TRUE')+'\nDRAIN_STATE: NOT_ATTEMPTED\n').encode());output.chmod(0o600)
        error.write_bytes(b'');error.chmod(0o600)
        audit_ns=int((time.time() if audit_time is None else audit_time)*1e9)
        intent={'argv':argv,'native_invocation_id':child,'action':'enable','material_root':plan.version_root,
            'source_commit':plan.source_commit,'phase':phase,'protocol_kind':'inspect' if phase=='PREFLIGHT' else 'apply',
            'protocol_mode':'preflight' if phase=='PREFLIGHT' else '', 'plan_sha256':sha256(canonical_bytes(plan.as_dict())),
                'parent_journal':outer['parent_journal'],'parent_fd':outer['parent_fd'],'high_lock_path':str(high),'control_lock_path':str(low),'control_fd':9,'issued_at_ns':audit_ns-1000}
        result={'exit':0,'timeout':False,'stdout':str(output),'stderr':str(error),'stdout_sha256':sha256(output.read_bytes()),'stderr_sha256':sha256(error.read_bytes()),'ended_at_ns':audit_ns+1000}
        save(directory/f'out.{sequence}.intent.json',intent);save(directory/f'out.{sequence}.result.json',result)
        files={}
        for key,suffix in {'intent':'.intent.json','result':'.result.json','stdout':'','stderr':'.stderr'}.items():
            path=directory/(f'out.{sequence}'+suffix);raw=path.read_bytes();files[key]={'name':path.name,'bytes':len(raw),'sha256':sha256(raw)}
        children.append({'sequence':sequence,'files':files})
        unlink_original_native_proof(proof)
    result={'contract':'C2_NATIVE_CAPTURE_CHAIN_V1','children':children,'native_invocation_id':child,
        'operation_id':plan.operation_id,'action':'enable','result':'PASS','code':'ENABLE_CONFIRMED','control_code':'CONTROL_CHANGED',
        'fence_state':'CONFIRMED_TRUE','material_root':plan.version_root,'source_commit':plan.source_commit,
        'actual_script_path':str(script),'actual_script_sha256':sha256(script.read_bytes()),'binding_path':None,
        'binding_sha256':None,'controller_source':None,'plan_sha256':sha256(canonical_bytes(plan.as_dict())),
        'parent_sha256':sha256(parent_raw),'parent_journal':outer['parent_journal']}
    save(directory/'native-return.json',result)
    summary={**request,'operation_id':child,'result':'SUCCESS','effective_enabled':True,'request_hash':digest}
    return summary


def unlink_original_native_proof(proof):
    """Execute only the immutable producer's actual unlink branch on a fixture."""
    native=Path(__file__).parents[2]/'deploy/p2-003/scripts/proxmox-refresh-control.sh'
    raw=native.read_bytes()
    assert hashlib.sha256(raw).hexdigest()=='e036ad4b6af595343d021f66cdb32c7e0014cd62b8ad132a4db52156a85ce34e'
    embedded=raw.decode().split("<<'PY'\n")[-1].rsplit('\nPY',1)[0]
    producer=next(n for n in ast.parse(embedded).body if isinstance(n,ast.FunctionDef) and n.name=='admin_command')
    branch=next(n for n in producer.body if isinstance(n,ast.If) and ast.unparse(n.test)=='proof is not None')
    assert Path(proof).is_file()
    exec(compile(ast.fix_missing_locations(ast.Module(body=[branch],type_ignores=[])),str(native),'exec'),
         {'proof':Path(proof),'os':os,'stat':stat})
    assert not Path(proof).exists()


@unittest.skipUnless(os.name=='posix','private native capture modes require POSIX')
class NativeConsumerTests(unittest.TestCase):
    def test_actual_unlink_then_durable_consumer_and_required_rejections(self):
        from runtime_release import source_material,locks
        from runtime_release.core import sha256
        from runtime_release.operations import OperationPlan
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);target=root/'target';(target/'scripts').mkdir(parents=True)
            # The actual immutable parser body is read and compiled by the consumer.
            producer=Path(__file__).parents[2]/'deploy/p2-003/scripts/proxmox-refresh-control.sh'
            source=producer.read_text(encoding='utf-8');embedded=source.split("<<'PY'\n")[-1].rsplit('\nPY',1)[0]
            parser=next(n for n in ast.parse(embedded).body if isinstance(n,ast.FunctionDef) and n.name=='parse_cli')
            script=target/'scripts/proxmox-refresh-control.sh';script.write_text("<<'PY'\n"+ast.get_source_segment(embedded,parser)+'\nPY\n',encoding='utf-8')
            plan=OperationPlan('11111111-1111-4111-8111-111111111111','deploy','synthetic','synthetic','new',version_root=str(target),source_commit='b'*40)
            journal=root/'journal';op=journal/plan.operation_id;reservation=op/'target-up-confirm-forward';reservation.mkdir(parents=True)
            capture=op/'native-control-captures'/str(uuid.uuid4());capture.mkdir(parents=True)
            low=root/'low.lock';low.write_bytes(b'');high=root/'high.lock'
            parent={'plan':plan.as_dict(),'phase':'ACTIVE_SELECTED','admission_before':True,'active_published':True}
            (reservation/'enable-parent.json').write_bytes(canonical_bytes(parent))
            (reservation/'enable-intent.json').write_bytes(canonical_bytes({'operation_id':plan.operation_id,'capture_id':capture.name,'parent_sha256':sha256(canonical_bytes(parent)),'issued_at_ns':1}))
            runtime={'path':'fixture','sha256':'c'*64,'identity':{}}
            outer={'argv':[str(script),'enable','--reason','ACTIVATION_BEGIN','--parent-fd','7','--parent-journal',str(journal/(plan.operation_id+'.json'))],
                'action':'enable','root':str(target),'parent_journal':str(journal/(plan.operation_id+'.json')),'parent_fd':7,
                'actual_script':str(script),'actual_script_sha256':sha256(script.read_bytes()),'parent_sha256':sha256(canonical_bytes(parent)),
                'plan_sha256':sha256(canonical_bytes(plan.as_dict())),'high_lock_path':str(high),'control_lock_path':str(low),'issued_at_ns':2,'host_runtime':runtime}
            (capture/'intent.json').write_bytes(canonical_bytes(outer))
            roles={'api':{'Image':'sha256:'+'a'*64},'proxmox-refresh-worker':{'Id':'d'*64}}
            native=root/'native';summary=write_native_protocol_fixture(plan,reservation,capture,native,roles,high,low,audit_time=3)
            for p in root.rglob('*'):
                p.chmod(0o700 if p.is_dir() else 0o600)
            approval={'plan_sha256':outer['plan_sha256'],'target_native_script':{'sha256':sha256(script.read_bytes())},'bindings':{'host_runtime':runtime}}
            scope={**source_material.RC4_TARGET_UP_SCOPE,'native_capture_root':str(native)}
            directory=native/summary['operation_id'];proofs=[directory/'proof.1',directory/'proof.2']
            self.assertFalse(any(p.exists() for p in proofs))
            original={p.name:p.read_bytes() for p in directory.iterdir() if p.is_file()}
            actual_open=Path.open;actual_stat=Path.stat;actual_lstat=Path.lstat
            def forbid(original_method):
                def checked(path,*args,**kwargs):
                    if path in proofs:raise AssertionError('deleted payload must not be read, statted or recreated')
                    return original_method(path,*args,**kwargs)
                return checked
            def consume(audit=summary):
                with patch.object(Path,'open',forbid(actual_open)),patch.object(Path,'stat',forbid(actual_stat)),patch.object(Path,'lstat',forbid(actual_lstat)),patch('subprocess.run') as controls:
                    try:return source_material.verify_ordinary_enable_chain(plan,reservation,capture,approval,(3,audit),roles)
                    finally:controls.assert_not_called()
            def rewrite(name,data):
                path=directory/name;path.write_bytes(data);path.chmod(0o600)
                graph=json.loads((directory/'native-return.json').read_bytes())
                for child in graph['children']:
                    for ref in child['files'].values():
                        if ref['name']==name:ref.update(bytes=len(data),sha256=sha256(data))
                (directory/'native-return.json').write_bytes(canonical_bytes(graph))
            with patch.object(source_material,'RC4_TARGET_UP_SCOPE',scope),patch.object(locks,'DEFAULT_HIGH_LOCK_PATH',high),patch.object(locks,'DEFAULT_CONTROL_LOCK_PATH',low):
                result=consume();self.assertTrue(result['actual_success_confirmed'])
                self.assertIs(result['deleted_payload_readback'],False)
                self.assertEqual(result['attestation_validation_basis'],'BOUND_NATIVE_API_PREFLIGHT_AND_LOCKED_APPLY_SUCCESS')
                cases=('native-return','child-raw','child-hash','preflight-code','preflight-fence',
                       'apply-code','apply-fence','argv','request-hash','fingerprint','audit','source')
                for fault in cases:
                    with self.subTest(fault=fault):
                        for name,data in original.items():
                            path=directory/name;path.write_bytes(data);path.chmod(0o600)
                        audit=dict(summary)
                        if fault=='native-return':(directory/'native-return.json').unlink()
                        elif fault=='child-raw':(directory/'out.2.stderr').unlink()
                        elif fault=='child-hash':(directory/'out.2').write_bytes(b'corrupt')
                        elif fault in {'preflight-code','preflight-fence','apply-code','apply-fence'}:
                            name='out.1' if fault.startswith('preflight') else 'out.2';data=(directory/name).read_bytes()
                            if fault=='preflight-code':data=data.replace(b'ACTIVATION_PREFLIGHT_OK',b'FENCE_READ_OK')
                            if fault=='preflight-fence':data=data.replace(b'CONFIRMED_FALSE',b'CONFIRMED_TRUE')
                            if fault=='apply-code':data=data.replace(b'CONTROL_CHANGED',b'CONTROL_NOOP')
                            if fault=='apply-fence':data=data.replace(b'CONFIRMED_TRUE',b'CONFIRMED_FALSE')
                            rewrite(name,data)
                        elif fault in {'argv','request-hash','fingerprint'}:
                            name='out.2.intent.json';value=json.loads((directory/name).read_bytes());argv=value['argv']
                            if fault=='argv':argv[3]='other-project'
                            else:
                                prefix='REMOTE_OPS_CONTROL_'+('REQUEST_HASH' if fault=='request-hash' else 'INPUT_FINGERPRINT')+'='
                                index=next(i for i,v in enumerate(argv) if v.startswith(prefix));argv[index]=prefix+'0'*64
                            rewrite(name,canonical_bytes(value))
                        elif fault=='audit':audit['operation_id']=str(uuid.uuid4())
                        elif fault=='source':audit['source_commit']='c'*40
                        with self.assertRaisesRegex(ReleaseError,'TARGET_UP_ENABLE_UNCONFIRMED'):consume(audit)
                        self.assertFalse(any(p.exists() for p in proofs))

    def test_actual_post_native_on_guard_rejects_incomplete_on_without_controls(self):
        # Run the unchanged actual caller guard, not a second copied predicate.
        from unittest.mock import patch
        from runtime_release.operations import ControlObservation
        source=Path(sys.modules[RuntimeApplication.__module__].__file__).read_text(encoding='utf-8')
        cls=next(n for n in ast.parse(source).body if isinstance(n,ast.ClassDef) and n.name=='RuntimeApplication')
        method=next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name=='_validate_rc4_target_up')
        branch=next(n for n in method.body if isinstance(n,ast.If) and isinstance(n.test,ast.Name) and n.test.id=='confirming')
        code=compile(ast.fix_missing_locations(ast.Module(body=[branch],type_ignores=[])),'actual-post-native-on-guard','exec')
        def fail(reason):raise ReleaseError(reason)
        good={'env_enabled':True,'db_enabled':True,'worker_state':'RUNNING','admission':True,'inflight':False}
        cases=[{}]+[{key:False if key!='worker_state' else 'STOPPED'} for key in good if key!='inflight']+[{'inflight':True}]
        with patch('subprocess.run') as controls:
            for drift in cases:
                with self.subTest(drift=drift):
                    observed=ControlObservation(**{**good,**drift})
                    namespace={'confirming':True,'target':SimpleNamespace(observe=lambda:observed),'context':{'effect_completed':False},'_fail':fail}
                    if drift:
                        with self.assertRaisesRegex(ReleaseError,'TARGET_UP_ON_UNCONFIRMED'):exec(code,namespace)
                    else:exec(code,namespace)
            controls.assert_not_called()


class CliTests(unittest.TestCase):
    def test_prepared_adapter_cache_is_same_plan_same_live_high_only(self):
        from runtime_release.operations import OperationPlan
        app=object.__new__(RuntimeApplication);app._injected_adapter=None;app.owner_controller=None
        app._validate_target_layout=lambda *a:None
        app.store=SimpleNamespace(read_revision=lambda key:SimpleNamespace())
        calls=[];lock=SimpleNamespace(active=True,assert_valid=lambda:calls.append('lock'))
        app.engine=SimpleNamespace(_held_high=lock)
        plan=OperationPlan('11111111-1111-4111-8111-111111111111','deploy','synthetic','synthetic','new',
            version_root='/fixture/target',source_commit='b'*40,metadata={'profile':'ordinary'})
        prepared=SimpleNamespace(project='synthetic')
        app._target_up_adapter_cache=(plan.as_dict(),lock,prepared)
        def build(root):calls.append('build');return SimpleNamespace(project='synthetic'),'synthetic'
        app._build_adapter=build
        self.assertIs(app._target_adapter(plan),prepared);self.assertEqual(calls,['lock'])
        lock.active=False
        self.assertIsNot(app._target_adapter(plan),prepared)
        lock.active=True;app.engine._held_high=SimpleNamespace(active=True)
        self.assertIsNot(app._target_adapter(plan),prepared)
        app.engine._held_high=lock
        changed=OperationPlan.from_value({**plan.as_dict(),'target_revision':'other'})
        self.assertIsNot(app._target_adapter(changed),prepared)
        self.assertEqual(calls.count('build'),3)

    def test_flag_and_conflicting_authorities(self):
        calls=[]
        factory=lambda **kw:SimpleNamespace(execute=lambda request:calls.append(request) or {'status':'UNKNOWN'})
        self.assertEqual(main(['--environment','synthetic','deploy','resume','--operation-id',
            '11111111-1111-4111-8111-111111111111','--target-up-approval','/fixture/approval'],
            application_factory=factory,stdout=io.StringIO()),0)
        self.assertEqual(calls[0]['target_up_approval'],Path('/fixture/approval'))
        app=object.__new__(RuntimeApplication);app._ensure_runtime=lambda:None
        for key in ('restore_source','pre_effect_deploy_approval','maintenance_approval',
                    'native_controller_binding','enable_forward_approval','enable_exec_continuation'):
            with self.subTest(key=key),self.assertRaisesRegex(ReleaseError,'TARGET_UP_OPTION_CONFLICT'):
                app.resume('11111111-1111-4111-8111-111111111111',target_up_approval=Path('/fixture/approval'),
                    **{key:True if key=='restore_source' else Path('/fixture/other')})


@unittest.skipUnless(os.name=='posix','durable reservations and flock require POSIX')
class TailTests(unittest.TestCase):
    def test_original_normal_on_and_off_use_unchanged_shared_tail(self):
        for enabled in (True,False):
            with self.subTest(enabled=enabled),tempfile.TemporaryDirectory() as temp:
                root=Path(temp);adapter=FakeActionAdapter(db_enabled=enabled,env_enabled=enabled,
                    worker_state='RUNNING' if enabled else 'STOPPED')
                engine=OperationEngine(root=root,environment='synthetic',project='synthetic',adapter=adapter,
                    high_lock_path=root/'high.lock',control_lock_path=root/'low.lock')
                plan=engine.plan_deployment(target_revision='new',version_root=str(root/'target'),source_commit='b'*40,
                    services=('api','proxmox-refresh-worker'),need_drain=('pve',),metadata={'profile':'ordinary'})
                fields=formal_after_fields(plan)
                adapter.validate_deployment=lambda *a:ActionOutcome('PASS','FORMAL_SHAPE',fields=fields)
                self.assertEqual(engine.apply(plan).status,'COMPLETE')
                self.assertEqual((adapter.calls.count('disable'),adapter.calls.count('up'),adapter.calls.count('enable')),
                    (1,1,1 if enabled else 0))
                self.assertNotIn('target_up_forward',engine._read_journal(engine._journal_path(plan.operation_id)))

    def fixture(self, root):
        class Adapter(FakeActionAdapter):
            lost_up=True
            lost_enable=False
            def up(self,*args,**kwargs):
                result=super().up(*args,**kwargs);self.worker_state='RUNNING'
                return ActionOutcome('UNKNOWN','SERVICE_ACTION_UNKNOWN') if self.lost_up else result
            def enable(self,**kwargs):
                result=super().enable(**kwargs)
                if self.lost_enable:raise SystemExit('fixture caller lost after effect')
                return result
        adapter=Adapter(db_enabled=True,env_enabled=True);guard_calls=[]
        def guard(context,path,high,*,confirming):
            high.assert_valid();guard_calls.append(confirming)
            if confirming:self.assertEqual(adapter.calls.count('enable'),1)
            else:self.assertEqual(context['detail'],'SERVICE_ACTION_UNKNOWN')
            return {'approval_sha256':'c'*64,'formal_after':fields,'target_projection':{'fixture':True},
                'native_enable_confirmed':confirming,'up_return_reconstructed':False}
        engine=OperationEngine(root=root,environment='synthetic',project='synthetic',adapter=adapter,
            high_lock_path=root/'high.lock',control_lock_path=root/'low.lock',target_up_validator=guard)
        plan=engine.plan_deployment(target_revision='new',version_root=str(root/'target'),source_commit='b'*40,
            base_revision='old',services=('api','proxmox-refresh-worker'),need_drain=('pve',),metadata={'profile':'ordinary'})
        # Actual formal producer fields, including ordinary False; external
        # material/H/transport are the pre-existing explicit narrow fixture.
        fields=formal_after_fields(plan)
        adapter.validate_deployment=lambda *a:ActionOutcome('PASS','FORMAL_SHAPE',fields=fields)
        first=engine.apply(plan);self.assertEqual(first.status,'UNKNOWN')
        original=engine._journal_path(plan.operation_id).read_bytes()
        # The real post-up object already owns the pre-effect reservation and
        # native capture parent. FakeActionAdapter creates neither directory.
        (engine.journal_dir/plan.operation_id).mkdir(mode=0o700)
        self.assertEqual((adapter.calls.count('disable'),adapter.calls.count('up'),adapter.calls.count('enable')),(1,1,0))
        return engine,adapter,plan,original,guard_calls

    def test_official_cli_tail_once_and_default_no_retry(self):
        with tempfile.TemporaryDirectory() as temp:
            engine,adapter,plan,original,calls=self.fixture(Path(temp))
            app=object.__new__(RuntimeApplication);app._ensure_runtime=lambda:None;app.engine=engine
            output=io.StringIO()
            self.assertEqual(main(['--environment','synthetic','deploy','resume','--operation-id',plan.operation_id,
                '--target-up-approval','/fixture/approval'],application_factory=lambda **kw:app,stdout=output),0)
            self.assertEqual(json.loads(output.getvalue())['status'],'COMPLETE')
            directory=engine.journal_dir/plan.operation_id/'target-up-confirm-forward'
            self.assertEqual((directory/'original-post-up-unknown.json').read_bytes(),original)
            self.assertEqual(json.loads((directory/'target-confirmed.json').read_bytes())['confirmation'],'TARGET_UP_CONFIRMED_BY_ACTUAL_PLAN')
            engine.resume(plan.operation_id)
            engine.resume(plan.operation_id,target_up_approval=Path('/fixture/approval'))
            self.assertEqual((adapter.calls.count('disable'),adapter.calls.count('up'),adapter.calls.count('enable')),(1,1,1))
            self.assertEqual(calls,[False,True,True])

    def test_enable_effect_then_caller_loss_is_confirm_only(self):
        with tempfile.TemporaryDirectory() as temp:
            engine,adapter,plan,original,calls=self.fixture(Path(temp));adapter.lost_enable=True
            with self.assertRaises(SystemExit):engine.resume(plan.operation_id,target_up_approval=Path('/fixture/approval'))
            engine.resume(plan.operation_id)  # default cannot finalize this explicit contract
            adapter.lost_enable=False
            self.assertEqual(engine.resume(plan.operation_id,target_up_approval=Path('/fixture/approval')).status,'COMPLETE')
            self.assertEqual((adapter.calls.count('disable'),adapter.calls.count('up'),adapter.calls.count('enable')),(1,1,1))

    def test_half_or_consumed_without_enable_never_enters(self):
        for names in ([],['original-post-up-unknown.json','approval-consumed.json','intent.json','target-confirmed.json']):
            with self.subTest(names=names),tempfile.TemporaryDirectory() as temp:
                engine,adapter,plan,original,calls=self.fixture(Path(temp))
                directory=engine.journal_dir/plan.operation_id/'target-up-confirm-forward';directory.mkdir(parents=True,mode=0o700)
                for name in names:(directory/name).write_bytes(b'{}')
                with self.assertRaisesRegex(ReleaseError,'TARGET_UP_RESERVED'):
                    engine.resume(plan.operation_id,target_up_approval=Path('/fixture/approval'))
                self.assertEqual(calls,[]);self.assertEqual(adapter.calls.count('enable'),0)

    def test_guard_rejects_without_consuming(self):
        for reason in ('TARGET_UP_DISABLE_INVALID','TARGET_UP_ROLE_DRIFT','TARGET_UP_DATA_DRIFT',
                       'TARGET_UP_POINTER_DRIFT','TARGET_UP_AUDIT_CONFLICT','TARGET_UP_AFTER_UNVERIFIED'):
            with self.subTest(reason=reason),tempfile.TemporaryDirectory() as temp:
                engine,adapter,plan,original,calls=self.fixture(Path(temp))
                def reject(*a,**kw):raise ReleaseError(reason)
                engine.target_up_validator=reject
                with self.assertRaisesRegex(ReleaseError,reason):engine.resume(plan.operation_id,target_up_approval=Path('/fixture/approval'))
                self.assertEqual(engine._journal_path(plan.operation_id).read_bytes(),original)
                self.assertFalse((engine.journal_dir/plan.operation_id/'target-up-confirm-forward').exists())
                self.assertEqual(adapter.calls.count('enable'),0)

    def test_incomplete_enable_proof_does_not_repeat(self):
        with tempfile.TemporaryDirectory() as temp:
            engine,adapter,plan,original,calls=self.fixture(Path(temp));guard=engine.target_up_validator
            def reject_after(*a,confirming,**kw):
                if confirming:raise ReleaseError('TARGET_UP_ENABLE_UNCONFIRMED')
                return guard(*a,confirming=False,**kw)
            engine.target_up_validator=reject_after
            self.assertEqual(engine.resume(plan.operation_id,target_up_approval=Path('/fixture/approval')).status,'UNKNOWN')
            self.assertEqual(engine.resume(plan.operation_id,target_up_approval=Path('/fixture/approval')).status,'UNKNOWN')
            engine.resume(plan.operation_id);self.assertEqual(adapter.calls.count('enable'),1)

    def test_two_callers_only_one_enable(self):
        with tempfile.TemporaryDirectory() as temp:
            engine,adapter,plan,original,calls=self.fixture(Path(temp));entered=threading.Event();release=threading.Event();enable=adapter.enable
            def slow(**kw):entered.set();self.assertTrue(release.wait(5));return enable(**kw)
            adapter.enable=slow
            def run():
                try:return engine.resume(plan.operation_id,target_up_approval=Path('/fixture/approval')).status
                except ReleaseError as exc:return exc.code
            with ThreadPoolExecutor(max_workers=2) as pool:
                first=pool.submit(run);self.assertTrue(entered.wait(5));second=pool.submit(run)
                try:self.assertNotEqual(second.result(2),'COMPLETE')
                finally:release.set()
                self.assertEqual(first.result(5),'COMPLETE')
            self.assertEqual(adapter.calls.count('enable'),1)


if __name__=='__main__':unittest.main()
