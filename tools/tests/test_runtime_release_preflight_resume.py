"""Bounded no-effect config replan, with real publisher and persisted lineage."""
from __future__ import annotations
import importlib
import io
import hashlib
import json
import os
import ssl
import subprocess
import sys
import unittest
from dataclasses import replace
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

OLD_CONSUMER = '--old-consumer' in sys.argv
if OLD_CONSUMER:
    scripts = Path(os.environ['PREFLIGHT_OLD_SDK_SCRIPTS'])
    old_binding=json.loads((scripts.parents[1]/'SDK-BINDING.json').read_bytes())
    assert old_binding['source']=='06b35a505c28a49b1d997049203a87f15d7fcce7'
    assert len(old_binding['files'])==27
    for row in old_binding['files']:
        raw=(scripts.parent/row['path']).read_bytes()
        assert hashlib.sha256(raw).hexdigest()==row['sha256']
        assert hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()==row['git_blob']
    sys.path.insert(0,str(scripts))
    for path in (scripts/'runtime_release').glob('*.py'):
        importlib.import_module('runtime_release' if path.stem=='__init__' else 'runtime_release.'+path.stem)
    sys.path.insert(0,str(Path(os.environ['PREFLIGHT_OLD_FIXTURES'])/'tools/tests'))
else:
    sys.path[:0] = [str(Path(__file__).parents[1]),str(Path(__file__).parent)]

from runtime_release import application, c2_producer
from runtime_release.config import ConfigRevision, RoleSnapshot, render_env, parse_env
from runtime_release.core import canonical_bytes, sha256, ReleaseError
from runtime_release.operations import FakeActionAdapter
from runtime_release.cli import main as cli_main
from runtime_release.c2_config import KEYS, role_environment
from test_runtime_release_browser_mode import browser_revision, seal_browser_material, ModeComposeRenderer, FIELDS
import test_runtime_release_application as app_fixtures
from test_runtime_release_config import Resolver

Preflight = getattr(application,'_ConfigPreflightResume',None)


class Reader:
    def __init__(self, top):
        self.top=Path(top);self.state=json.loads((self.top/'state.json').read_bytes())
        self.root=Path(self.state['version']);self.project='synthetic'

    def service(self, role):
        values=parse_env(self.root/'.env')
        environment={}
        if role=='api':
            environment={'APP_PROXMOX_API_BASE_URL':self.state['provider_values']['APP_PROXMOX_API_BASE_URL'],
                         'APP_PROXMOX_CA_CERT_FILE':'/run/secrets/proxmox_ca_bundle.crt'}
            environment.update({k:values[k] for k in ('APP_REGISTRATION_SOURCE_JSON','APP_REGISTRATION_ENABLED') if k in values})
        return {'Id':('a' if role=='api' else 'b')*64,'Image':'sha256:'+'c'*64,
                'Config':{'Env':[k+'='+v for k,v in environment.items()], 'Labels':{
                    'com.docker.compose.project.working_dir':str(self.root),
                    'org.opencontainers.image.revision':'a'*40}},'Mounts':[]}

    def bindings(self):
        api=self.service('api');api['c2_database_identity']={'server_uuid':'synthetic','database':'app_actual','user':'app_user'}
        return json.loads((self.top/'bindings.json').read_bytes()),api

    def loaded_catalog(self):
        return sha256((self.top/'catalog.properties').read_bytes()),{'id':'b'*64,'image_id':'sha256:'+'c'*64}


class Renderer(ModeComposeRenderer):
    def render_json(self, text, values, *, project_directory=None):
        result=super().render_json(text,values,project_directory=project_directory)
        for role,item in result['services'].items():
            item['environment']=role_environment(role,item['environment'],values)
            if role=='api' and 'APP_COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_ENABLED' in values:
                item['environment']['APP_COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_ENABLED']=values['APP_COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_ENABLED']
        return result


@contextmanager
def facade(top):
    top=Path(top);state=json.loads((top/'state.json').read_bytes())
    roles={k:RoleSnapshot.from_mapping(k,v) for k,v in state['initial_roles'].items()}
    adapter=FakeActionAdapter(db_enabled=False,env_enabled=state.get('capability',False))
    app=application.RuntimeApplication(Path(state['registry']),'synthetic',Path(state['version']),
        adapter=adapter,renderer=Renderer(roles),material_verifier=app_fixtures._layout_result)
    app.resolver=Resolver(state.get('capability',False))
    app.engine.high_lock_path=top/'high.lock';app.engine.control_lock_path=top/'control.lock'
    with patch.object(c2_producer,'DockerSourceReader',side_effect=lambda *a,**kw:Reader(top)):
        if Preflight is None:
            yield app
        else:
            with patch.object(Preflight,'_containers',return_value=json.loads((top/'containers.json').read_bytes())):
                yield app


def private(path,value):
    path.write_bytes(value if isinstance(value,bytes) else canonical_bytes(value));path.chmod(0o600)


def prepare(top, *, capability=False, native_material=False):
    top=Path(top);registry,version=app_fixtures.RuntimeApplicationTests()._fixture(top)
    template=version/'templates/docker-compose.yml'
    template.write_text('services:\n  api:\n    environment:\n      APP_LOG_LEVEL: ${APP_LOG_LEVEL:-INFO}\n  p2-003e-readiness:\n    environment:\n      SYNTHETIC: fixed\n  p2-003e-readiness-gate:\n    environment:\n      SYNTHETIC: fixed\n')
    entries=dict(line.split('  ',1)[::-1] for line in (version/'MANIFEST-SHA256.txt').read_text().splitlines())
    entries['templates/docker-compose.yml']=sha256(template.read_bytes())
    (version/'MANIFEST-SHA256.txt').write_text(''.join(v+'  '+k+'\n' for k,v in entries.items()))
    source=seal_browser_material(version)
    if native_material:
        record=json.loads((version/'VERSION.json').read_bytes());record['image_tag']='v2'
        private(version/'VERSION.json',record)
        for name in ('proxmox-refresh-control.sh','ubuntu-preflight.sh'):
            (version/'scripts'/name).write_bytes((Path(__file__).parents[2]/'deploy/p2-003/scripts'/name).read_bytes())
            (version/'scripts'/name).chmod(0o755)
        entries=dict(line.split('  ',1)[::-1] for line in (version/'MANIFEST-SHA256.txt').read_text().splitlines())
        for name in ('VERSION.json','scripts/proxmox-refresh-control.sh','scripts/ubuntu-preflight.sh'):
            entries[name]=sha256((version/name).read_bytes())
        (version/'MANIFEST-SHA256.txt').write_text(''.join(value+'  '+key+'\n' for key,value in entries.items()))
        source=replace(source,material_digest=sha256(canonical_bytes(record)))
    initial=browser_revision(source,'base','http')
    private(top/'token',b'synthetic-token')
    ca=Path(ssl.get_default_verify_paths().cafile).read_bytes();(top/'public-ca.pem').write_bytes(ca)
    (top/'public-ca.pem').chmod(0o644)
    private(top/'catalog.properties',''.join('connection.c'+str(i)+'.'+k+'='+v+'\n'
        for i in range(10) for k,v in {'protocol':'rdp','parameter.hostname':'synthetic.invalid',
        'parameter.port':'3389','parameter.username':'synthetic','parameter.password':'synthetic-password',
        'parameter.security':'nla','parameter.ignore-cert':'true'}.items()).encode())
    values={**initial.values,'COMPOSE_PROJECT_NAME':'synthetic','PROXMOX_API_TOKEN_FILE':str(top/'token'),
        'PROXMOX_CA_CERT_HOST_PATH':str(top/'public-ca.pem'),
        'GUACAMOLE_CONNECTION_CATALOG_HOST_PATH':str(top/'catalog.properties')}
    state={'registry':str(registry),'version':str(version),'provider_values':values,'capability':capability,
           'initial_roles':{k:v.to_mapping() for k,v in initial.role_values.items()}}
    private(top/'state.json',state)
    private(top/'bindings.json',[{'proxmox_node':'synthetic-node','proxmox_vm_id':i,
        'guacamole_connection_id':'c'+str(i)} for i in range(8)])
    private(top/'containers.json',{'all_ids':['a'*64,'b'*64],'running_ids':['a'*64],'sha256':'c'*64})
    def produced(name,indices):
        declarations=[{'provider':'primary','proxmox_node':'synthetic-node','proxmox_vm_id':i,
            'connection_id':'c'+str(i),'certificate_policy':'TEST_DEDICATED_EXCEPTION'} for i in indices]
        private(top/(name+'-approval.json'),{'version':1,'approval':'EXPLICIT_HOST_C2','declarations':declarations})
        result=c2_producer.produce(reader=Reader(top),catalog_path=top/'catalog.properties',
            declarations_path=top/(name+'-approval.json'),output=top/name,environment='synthetic',
            version_root=version,source_commit=source.source_commit,state='ACTIVE',provider_values=values)
        return json.loads(Path(result['output_path']).read_bytes())
    # No C2 projection is present yet; the fake DB/provider boundary is real
    # producer input, not a replacement for validate_proof or role validation.
    first=produced('d2',range(8,10))
    base=ConfigRevision.from_values('base','synthetic',source,{**values,**first},
        role_values=initial.role_values,capability_rules=initial.capability_rules)
    state['initial_roles']={k:v.to_mapping() for k,v in base.role_values.items()};private(top/'state.json',state)
    with facade(top) as app:
        app.store.bootstrap(base);private(version/'.env',render_env(base,capability_resolver=Resolver(capability)).encode())
        app.store.write_active_selection({'environment_ref':'synthetic','project':'synthetic',
            'version_root':str(version),'source_commit':source.source_commit,
            'config_revision_at_selection':'base','previous_version_root':None,'operation_id':str(uuid4())})
        owner=app.registry_root/'owner';owner.mkdir(mode=0o700)
        private(owner/'current.json',{'key':'APP_PROXMOX_BACKGROUND_REFRESH_ENABLED','value':capability,
            'raw_hex':(version/'.env').read_bytes().hex(),'version_root':str(version),
            'source_commit':source.source_commit,'config_revision':'base','trusted':True,'completed':True,
            'producer':'initial_import','accepted':True,'owner_uid':0})
        desired=browser_revision(source,'desired','https',roles=base.role_values)
        def imported(name,addition):
            private(top/(name+'.json'),{'environment':'synthetic','source':source.to_mapping(),
                'values':{**base.values,**{k:desired.values[k] for k in FIELDS},**addition,
                          'APP_PROXMOX_BACKGROUND_REFRESH_ENABLED':'true' if capability else 'false'},
                'role_values':{k:v.to_mapping() for k,v in base.role_values.items()}})
            app.config_import(snapshot=top/(name+'.json'),revision=name)
        imported('old-target',{})
        plan=app.configplan(base_revision='base',target_revision='old-target',allowed_fields=FIELDS)
        private(top/'bindings.json',[])  # Mirrors B0 after initialization.
        result=app.apply(plan);assert result['status']=='UNKNOWN',result
        operation=plan['operation_plan']['operation_id'];raw=(app.registry_root/'journal'/(operation+'.json')).read_bytes()
        assert json.loads(raw)['detail']=='FILES_STAGE_UNKNOWN'
        repaired=produced('d10',range(10));imported('new-target',repaired)
        target=app.store.read_revision('new-target')
        request=Preflight(app,operation,top/'approval.json')
        approval={'version':1,'contract':Preflight.CONTRACT,'approved_by':'PM','operation_id':operation,
            'environment':'synthetic','project':'synthetic','source':source.to_mapping(),
            'base_revision':'base','target_revision':'new-target','target_fingerprint':target.fingerprint,
            'allowed_fields':sorted((*FIELDS,*KEYS)),
            'original_journal':request._reference(app.engine._journal_path(operation),raw),
            'original_plan_sha256':sha256(canonical_bytes(json.loads(raw)['plan'])),
            'baseline':request.baseline('synthetic')}
        private(top/'approval.json',approval);state['operation']=operation;private(top/'state.json',state)
    return operation


@unittest.skipUnless(os.name=='posix' and os.geteuid()==0,'Real private publication requires POSIX root')
class PreflightTests(unittest.TestCase):
    def child(self, mode, top):
        p=subprocess.run([sys.executable,'-B',str(Path(__file__).resolve()),mode,str(top)],
            capture_output=True,text=True,timeout=45)
        self.assertEqual(p.returncode,0,p.stderr+p.stdout)
        return json.loads(p.stdout)

    def test_normal_replan_publishes_same_id_with_real_terminal(self):
        with TemporaryDirectory() as directory:
            top=Path(directory);operation=prepare(top)
            with facade(top) as app:
                original=app.engine._journal_path(operation).read_bytes()
                read_live = c2_producer.verify_live_proof

                def require_selected_runtime(proof, values, *, runtime_root, **kwargs):
                    self.assertEqual(runtime_root, app.version_root)
                    return read_live(proof, values, runtime_root=runtime_root, **kwargs)

                with patch.object(c2_producer, 'verify_live_proof', require_selected_runtime):
                    result=Preflight(app,operation,top/'approval.json').run()
                self.assertEqual(result.status,'COMMITTED',result)
                journal=app.engine._read_journal(app.engine._journal_path(operation))
                self.assertTrue(journal['effect_completed']);self.assertTrue(journal['external_effects_confirmed'])
                self.assertEqual((app.registry_root/'journal'/operation/'preflight-resume/original-journal.json').read_bytes(),original)
                self.assertEqual(app.store.current().revision,'new-target')
                self.assertEqual(parse_env(app.version_root/'.env')['BROWSER_TRANSPORT_MODE'],'https')
                self.assertEqual(app.adapter.calls.count('up'),1)
            history=self.child('--history',top)
            self.assertEqual(history['status'],'COMMITTED');self.assertEqual(history['mutating_calls'],0)
            old=self.child('--old-consumer',top)
            self.assertTrue(old['old_sdk_only']);self.assertTrue(old['followup_stage'])

    def test_crash_prefixes_resume_in_new_process_before_one_way_bind(self):
        class Crash(BaseException): pass
        for point in ('original-journal.json','original-plan.json','approval.json','plan.json','lineage.json'):
            with self.subTest(point=point),TemporaryDirectory() as directory:
                top=Path(directory);operation=prepare(top)
                with facade(top) as app:
                    original=app.engine._journal_path(operation).read_bytes()
                    persist=Preflight._persist
                    def interrupt(obj,name,raw):
                        persist(obj,name,raw)
                        if name==point:raise Crash()
                    with patch.object(Preflight,'_persist',new=interrupt):
                        with self.assertRaises(Crash):Preflight(app,operation,top/'approval.json').run()
                    self.assertEqual(app.engine._journal_path(operation).read_bytes(),original)
                    self.assertNotIn('up',app.adapter.calls)
                result=self.child('--resume',top)
                self.assertEqual(result['status'],'COMMITTED')
                self.assertEqual(result['mutating_calls'],1)

    def test_bound_or_stage_write_cannot_be_requalified_after_process_loss(self):
        class Crash(BaseException): pass
        for point in ('PREFLIGHT_REPLAN_BOUND','FILES_STAGED','stage-written'):
            with self.subTest(point=point),TemporaryDirectory() as directory:
                top=Path(directory);operation=prepare(top)
                with facade(top) as app:
                    write=app.engine._write_journal
                    publisher=app._publish_config_files
                    def interrupt_write(context):
                        write(context)
                        if context.get('phase')==point:raise Crash()
                    def interrupt_stage(plan,phase):
                        result=publisher(plan,phase)
                        if point=='stage-written' and phase=='stage':raise Crash()
                        return result
                    with patch.object(app.engine,'_write_journal',side_effect=interrupt_write), \
                         patch.object(app.engine,'file_publisher',side_effect=interrupt_stage):
                        with self.assertRaises(Crash):Preflight(app,operation,top/'approval.json').run()
                    self.assertNotIn('up',app.adapter.calls)
                result=self.child('--resume',top)
                self.assertEqual(result['status'],'UNKNOWN');self.assertEqual(result['mutating_calls'],0)
                again=self.child('--resume',top)
                self.assertEqual(again['status'],'UNKNOWN');self.assertEqual(again['mutating_calls'],0)

    def test_guard_set_and_normal_pending_arbitration_remain_closed(self):
        changes=('original-bytes','effects','effect-zero','external','receipt','intent','stage','other-pending',
                 'env','containers','current','target','source','fields','not-pm')
        for change in changes:
            with self.subTest(change=change),TemporaryDirectory() as directory:
                top=Path(directory);operation=prepare(top)
                approval=json.loads((top/'approval.json').read_bytes())
                state=json.loads((top/'state.json').read_bytes());journal=Path(state['registry'])/'synthetic/journal'/(operation+'.json')
                context=json.loads(journal.read_bytes())
                if change=='original-bytes':private(journal,canonical_bytes(context)+b'\n')
                elif change in {'effects','effect-zero','external','receipt','intent'}:
                    if change=='effects':context['effect_completed']=True
                    if change=='effect-zero':context['effect_completed']=0
                    if change=='external':context['external_effects_confirmed']=True
                    if change=='receipt':context['effect_receipt']={}
                    if change=='intent':context['resume_action']='files_publish'
                    private(journal,context)
                    approval['original_journal']=Preflight._reference(journal,journal.read_bytes())
                elif change=='stage':(journal.parent/operation/'files').mkdir(parents=True)
                elif change=='other-pending':
                    other=str(uuid4());private(journal.parent/(other+'.json'),{**context,'operation_id':other})
                elif change=='env':
                    env=Path(state['version'])/'.env';env.write_bytes(env.read_bytes()+b'\n')
                elif change=='containers':
                    value=json.loads((top/'containers.json').read_bytes());value['sha256']='f'*64;private(top/'containers.json',value)
                elif change=='current':
                    pointer=Path(state['registry'])/'synthetic/current-config.json';value=json.loads(pointer.read_bytes())
                    target=json.loads((pointer.parent/'revisions/new-target.json').read_bytes())
                    value.update(revision='new-target',config_digest=target['config_digest']);private(pointer,value)
                elif change=='target':approval['target_fingerprint']='f'*64
                elif change=='source':approval['source']={**approval['source'],'source_commit':'b'*40}
                elif change=='fields':approval['allowed_fields'].remove('APP_CORS_ORIGINS')
                elif change=='not-pm':approval['approved_by']='not-PM'
                private(top/'approval.json',approval)
                with facade(top) as app:
                    with self.assertRaises(ReleaseError):Preflight(app,operation,top/'approval.json').run()
                    self.assertNotIn('up',app.adapter.calls)
                    self.assertNotIn('enable',app.adapter.calls);self.assertNotIn('disable',app.adapter.calls)
        with TemporaryDirectory() as directory:
            top=Path(directory);operation=prepare(top)
            with facade(top) as app:
                with self.assertRaisesRegex(ReleaseError,'OPERATION_IN_PROGRESS'):
                    app.configplan(base_revision='base',target_revision='new-target',allowed_fields=(*FIELDS,*KEYS))
                with self.assertRaisesRegex(ReleaseError,'OPERATION_IN_PROGRESS'):
                    app.engine.plan_config(target_revision='new-target',version_root=str(app.version_root),
                        source_commit='a'*40,metadata={'preflight_replan':{'exclude':operation}})
                config=app._make_config_plan(base_revision='base',target_revision='new-target',allowed_fields=(*FIELDS,*KEYS),plan_id=None)
                with self.assertRaisesRegex(ReleaseError,'CONFIG_PREFLIGHT_APPROVAL_INVALID'):
                    app.engine.plan_config(config_plan=config,_preflight_permit={'operation_id':operation})

    def test_unknown_service_effect_is_not_reissued(self):
        with TemporaryDirectory() as directory:
            top=Path(directory);operation=prepare(top)
            with facade(top) as app:
                app.adapter.fail_unknown_on_service=True
                result=Preflight(app,operation,top/'approval.json').run()
                self.assertEqual(result.status,'UNKNOWN');self.assertEqual(app.adapter.calls.count('up'),1)
            continued=self.child('--resume',top)
            self.assertEqual(continued['status'],'UNKNOWN');self.assertEqual(continued['mutating_calls'],0)

    def test_normal_metadata_resume_after_effects_uses_new_process(self):
        class Crash(BaseException): pass
        with TemporaryDirectory() as directory:
            top=Path(directory);operation=prepare(top)
            with facade(top) as app:
                write=app.engine._write_journal
                def interrupt(context):
                    write(context)
                    if context.get('phase')=='FEATURES_RESTORED' and context.get('external_effects_confirmed') is True:
                        raise Crash()
                with patch.object(app.engine,'_write_journal',side_effect=interrupt):
                    with self.assertRaises(Crash):Preflight(app,operation,top/'approval.json').run()
                self.assertEqual(app.adapter.calls.count('up'),1)
            continued=self.child('--resume',top)
            self.assertEqual(continued['status'],'COMMITTED');self.assertEqual(continued['mutating_calls'],0)

    def test_public_cli_is_wired_to_approved_same_id_path(self):
        with TemporaryDirectory() as directory:
            top=Path(directory);operation=prepare(top)
            with facade(top) as app:
                out,err=io.StringIO(),io.StringIO()
                code=cli_main(['--registry-root',str(app.registry_root.parent),'--environment','synthetic',
                    '--version-directory',str(app.version_root),'config','resume-preflight',
                    '--operation-id',operation,'--approval',str(top/'approval.json')],
                    application_factory=lambda **kwargs:app,stdout=out,stderr=err)
                self.assertEqual(code,0,err.getvalue())
                self.assertEqual(json.loads(out.getvalue())['status'],'COMMITTED')

    def test_terminal_history_is_read_only_even_with_another_pending(self):
        with TemporaryDirectory() as directory:
            top=Path(directory);operation=prepare(top)
            with facade(top) as app:
                result=Preflight(app,operation,top/'approval.json').run();self.assertEqual(result.status,'COMMITTED')
                other=str(uuid4());private(app.registry_root/'journal'/(other+'.json'),{
                    'operation_id':other,'kind':'pve','status':'UNKNOWN','phase':'UNKNOWN'})
                calls=list(app.adapter.calls);raw=app.engine._journal_path(operation).read_bytes()
                self.assertEqual(Preflight(app,operation,top/'approval.json').run().status,'COMMITTED')
                self.assertEqual(app.adapter.calls,calls);self.assertEqual(app.engine._journal_path(operation).read_bytes(),raw)
                with self.assertRaisesRegex(ReleaseError,'OPERATION_IN_PROGRESS'):
                    app.engine.plan_config(target_revision='unused',version_root=str(app.version_root),source_commit='a'*40)

    def test_container_projection_requires_complete_fixed_daemon_observations(self):
        from types import SimpleNamespace
        with TemporaryDirectory() as directory:
            top=Path(directory);operation=prepare(top)
            with facade(top) as app:
                request=Preflight(app,operation,top/'approval.json')
                app.renderer.executable='/synthetic/docker';app.renderer.command_path=('/synthetic/bin',)
                ids=['a'*64,'b'*64]
                rows=[{'Id':identifier,'Image':'sha256:'+'c'*64,
                    'State':{'Running':index==0,'Status':'running' if index==0 else 'exited',
                             'Pid':100 if index==0 else 0,'StartedAt':'synthetic-start','FinishedAt':'synthetic-end',
                             'Paused':False,'Restarting':False,'OOMKilled':False,'Dead':False,'ExitCode':0},
                    'RestartCount':0,
                    'Config':{'Labels':{'com.docker.compose.project':'synthetic'},'Env':['FIXED=value']},
                    'HostConfig':{},'Mounts':[],'NetworkSettings':{'Networks':{}}}
                    for index,identifier in enumerate(ids)]
                def run(args,**kwargs):
                    self.assertNotIn('DOCKER_HOST',kwargs['env'])
                    self.assertEqual(kwargs['env']['PATH'],'/synthetic/bin')
                    output=(ids[0]+'\n' if '-q' in args else '\n'.join(ids)+'\n') if args[1]=='ps' else json.dumps(rows)
                    return SimpleNamespace(returncode=0,stdout=output.encode())
                with patch.object(application.subprocess,'run',side_effect=run):
                    # The normal fixture patches the IO seam; call its original
                    # method here to test projection parsing and daemon env.
                    actual=CONTAINER_READER(request,'synthetic')
                    self.assertEqual(actual['all_ids'],ids)
                    self.assertEqual(actual['running_ids'],ids[:1])
                    rows[0]['RestartCount']=1
                    self.assertNotEqual(CONTAINER_READER(request,'synthetic')['sha256'],actual['sha256'])
                    rows.pop()
                    with self.assertRaisesRegex(ReleaseError,'CONFIG_PREFLIGHT_BASELINE_UNAVAILABLE'):
                        CONTAINER_READER(request,'synthetic')

    def test_lineage_readers_reject_record_drift_and_false_terminal(self):
        for change in ('record','unproven-terminal'):
            with self.subTest(change=change),TemporaryDirectory() as directory:
                top=Path(directory);operation=prepare(top)
                with facade(top) as app:
                    result=Preflight(app,operation,top/'approval.json').run();self.assertEqual(result.status,'COMMITTED')
                    if change=='record':
                        path=app.registry_root/'journal'/operation/'preflight-resume/original-journal.json'
                        private(path,path.read_bytes()+b' ')
                    else:
                        path=app.engine._journal_path(operation);context=json.loads(path.read_bytes());context['effect_completed']=False;private(path,context)
                    with self.assertRaisesRegex(ReleaseError,'CONFIG_PREFLIGHT_RECORD_CHANGED'):
                        app.engine.resume(operation)
                    with self.assertRaises(ReleaseError):Preflight(app,operation,top/'approval.json').run()


CONTAINER_READER=Preflight._containers if Preflight is not None else None


def child(mode, top):
    top=Path(top);state=json.loads((top/'state.json').read_bytes());operation=state['operation']
    with facade(top) as app:
        if mode=='--old-consumer':
            modules=[module for name,module in sys.modules.items() if name.startswith('runtime_release')]
            assert all(Path(module.__file__).is_relative_to(Path(os.environ['PREFLIGHT_OLD_SDK_SCRIPTS'])) for module in modules)
            journal=app.engine._read_journal(app.engine._journal_path(operation))
            assert journal['status']=='COMMITTED' and journal['effect_completed'] is True and journal['external_effects_confirmed'] is True
            app.engine._assert_no_pending()
            current=app.store.read_revision(app.store.current().revision)
            app.renderer.roles=app._roles_for_revision(current)
            private(top/'old-followup.json',{'environment':'synthetic','source':current.source.to_mapping(),
                'values':{**current.values,'APP_LOG_LEVEL':'DEBUG','APP_PROXMOX_BACKGROUND_REFRESH_ENABLED':'false'},
                'role_values':{k:v.to_mapping() for k,v in current.role_values.items()}})
            app.config_import(snapshot=top/'old-followup.json',revision='old-followup')
            plan=app.configplan(base_revision=current.revision,target_revision='old-followup',allowed_fields=('APP_LOG_LEVEL',))
            from runtime_release.operations import OperationPlan
            result=app._publish_config_files(OperationPlan.from_value(plan['operation_plan']),'stage')
            assert result.status=='PASS'
            env=parse_env(app.registry_root/'journal'/plan['operation_plan']['operation_id']/'files/.env')
            assert all(env[k]==current.values[k] for k in FIELDS)
            print(json.dumps({'old_sdk_only':True,'followup_stage':True,'loaded_modules':len(modules)}));return
        result=Preflight(app,operation,top/'approval.json').run()
        print(json.dumps({'status':result.status,'mutating_calls':sum(x in {'up','enable','disable'} for x in app.adapter.calls)}))


if __name__=='__main__':
    if len(sys.argv)>1 and sys.argv[1] in {'--history','--resume','--old-consumer'}:
        child(sys.argv[1],sys.argv[2])
    else:unittest.main()
