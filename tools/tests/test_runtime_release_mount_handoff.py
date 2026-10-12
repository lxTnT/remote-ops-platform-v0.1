"""D-120: actual confirmation, G7 producer, files and FD; daemon/SQL synthetic."""
import copy,json,os,sys,unittest
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).parents[1]))
from runtime_release import legacy,config,core
from runtime_release.operations import OperationEngine,OperationPlan,FakeActionAdapter
from test_runtime_release_first_migration import _WindowsLock

class _WindowsHigh(_WindowsLock):
    """Only Windows' missing POSIX high-lock seam; no Linux substitution."""
    def __init__(self,*args):
        self.kind='high';self.order=1;self.active=True;self.path=Path(args[0])


class MountHandoffTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory();self.addCleanup(tmp.cleanup);self.root=Path(tmp.name).resolve();self.root.chmod(0o700)
        self.target=self.root/'target';self.target.mkdir(mode=0o700);self.registry=self.root/'registry';self.registry.mkdir(mode=0o700)
        self.op='11111111-1111-1111-1111-111111111111';self.registration='22222222-2222-2222-2222-222222222222'
        self.engine=OperationEngine(root=self.target,environment='synthetic',project='synthetic',adapter=FakeActionAdapter(),
            journal_dir=self.registry/'journal',high_lock_path=self.root/'high.lock',control_lock_path=self.root/'low.lock')
        if os.name!='posix':
            for item in (patch('runtime_release.operations.HighMutex',_WindowsHigh),patch('runtime_release.core.fsync_directory',lambda path:None)):
                item.start();self.addCleanup(item.stop)
        self.plan=OperationPlan(self.op,'deploy','synthetic','synthetic','target',str(self.target),'a'*40,
            services=legacy.MIGRATION_ROLES,need_drain=('pve',),metadata={'profile':'legacy-migrate','previous_source_commit':legacy.LEGACY_SOURCE,'previous_version_root':str(self.root/'old')})
        roles={role:{'source':'SOURCE'} for role in config.RUNTIME_ROLE_NAMES}
        self.old_render={'services':{role:{'secrets':[]} for role in roles},'secrets':{}}
        self.actual={'roles':roles,'sources':{'SOURCE':{}},'values':{}}
        uses={'app-mysql':['app_db_password','app_db_root_password'],'gateway-db':['gateway_db_password','gateway_db_root_password'],
              'guac-db':['guac_db_password','guac_db_root_password'],'proxmox-refresh-worker':['app_db_password']}
        self.secret_paths={}
        definitions={v.compose_name:v for v in config.SECRET_BINDINGS}
        for logical in {v for items in uses.values() for v in items}:
            old=self.root/('old-'+logical);approved=self.root/('approved-'+logical)
            for path in (old,approved):path.write_bytes(b'synthetic-private-value');path.chmod(0o600)
            self.secret_paths[logical]=(old,approved);self.actual['values'][definitions[logical].source_key]=str(approved)
            self.old_render['secrets'][logical]={'file':str(old)}
        for role,names in uses.items():self.old_render['services'][role]['secrets']=names
        self.g7=legacy.read_secret_file_bindings(self.actual,{'SOURCE':self.old_render})
        self.render={'services':{},'secrets':{name:{'file':str(paths[1])} for name,paths in self.secret_paths.items()},
                     'networks':{'default':{'name':'synthetic-net'}},'volumes':{'data':{'name':'synthetic-volume'}}}
        self.rows={};self.images={};self.baseline={};self.calls=[]
        for index,role in enumerate((*legacy.DATA_ROLES,'proxmox-refresh-worker')):
            image='synthetic/'+role;image_id='sha256:'+format(index+1,'064x');service={'image':image,'command':['synthetic-process'],
                'environment':{},'networks':{'default':{}},'secrets':uses.get(role,[]),
                'volumes':[{'type':'volume','source':'data','target':'/var/lib/synthetic','read_only':False}]}
            self.render['services'][role]=service;self.images[image]={'Id':image_id,'Config':{'Cmd':None,'Entrypoint':None,'Env':[]}}
            mounts=[{'Type':'volume','Name':'synthetic-volume','Source':'/synthetic/data','Destination':'/var/lib/synthetic','RW':True}]
            mounts += [{'Type':'bind','Source':str(self.secret_paths[name][1]),'Destination':'/run/secrets/'+name,'RW':False} for name in uses.get(role,[])]
            row={'Id':format(index+10,'064x'),'Image':image_id,'Config':{'Image':image,'Cmd':['synthetic-process'],'Entrypoint':None,'Env':[],'User':'',
                'Labels':{'com.docker.compose.project':'synthetic','com.docker.compose.service':role,'org.opencontainers.image.revision':'a'*40,
                    'com.docker.compose.project.working_dir':str(self.target),'com.docker.compose.project.config_files':str(self.target/'docker-compose.yml')}},
                'State':{'Status':'running','Running':True,'Pid':18,'Health':{'Status':'healthy'},'Paused':False,'Restarting':False,'OOMKilled':False},
                'HostConfig':{'PortBindings':{}},'Mounts':mounts,'NetworkSettings':{'Networks':{'synthetic-net':{'NetworkID':'f'*64,'IPAddress':'192.0.2.8'}}}}
            self.rows[role]=row;old=copy.deepcopy(row);old['Id']=format(index+1,'064x')
            for mount in old['Mounts']:
                if mount['Type']=='bind':mount['Source']=str(self.secret_paths[mount['Destination'].split('/')[-1]][0])
            self.baseline[role]=legacy.container_identity(old)
        folder=self.target/'offline-images';folder.mkdir(mode=0o700);(folder/'MANIFEST.json').write_bytes(core.canonical_bytes([{'image':key,'image_id':value['Id']} for key,value in self.images.items()]));(folder/'MANIFEST.json').chmod(0o644)
        self.runtime=legacy.MigrationRuntime.__new__(legacy.MigrationRuntime);self.runtime.root=self.target;self.runtime.plan=self.plan;self.runtime.registry=self.registry
        self.runtime._rendered=self.render;self.runtime.values={**self.actual['values'],'APP_MYSQL_USER':'synthetic','APP_MYSQL_DATABASE':'synthetic','GATEWAY_MYSQL_USER':'synthetic','GATEWAY_MYSQL_DATABASE':'synthetic'}
        self.runtime.reader=SimpleNamespace(run=self.daemon)
        self.context={'operation_id':self.op,'kind':'deploy','status':'UNKNOWN','phase':'UNKNOWN','migration_phase':'WRITERS_STOPPED',
            'plan':self.plan.as_dict(),'high_lock_path':str(self.engine.high_lock_path),'migration_baseline':{'objects':self.baseline,'secret_file_bindings':self.g7},
            'migration_effects':{'recreate-data':{'state':'UNKNOWN','intent':{'objects':{role:self.baseline[role] for role in legacy.DATA_ROLES}},'returned':{'status':'UNKNOWN','code':'LEGACY_EXTERNAL_ACTION_UNKNOWN'}}}}
        self.runtime.operation_context=self.context;self.write_authority()

    def write_authority(self):
        sample={'secret_file_bindings':self.g7};accepted={'operation_id':self.registration,'status':'ACCEPTED','source_commit':legacy.LEGACY_SOURCE,'version_root':str(self.root/'old'),'sample':sample}
        path=self.registry/'legacy-acceptance.json';path.write_bytes(core.canonical_bytes(accepted));path.chmod(0o600)
        self.accepted=accepted;folder=self.registry/'journal';folder.mkdir(mode=0o700,exist_ok=True)
        value={'operation_id':self.registration,'kind':'legacy-register','status':'COMMITTED','phase':'REGISTERED','environment':'synthetic','project':'synthetic','version_root':str(self.root/'old'),
            'sample':sample,'targets':{'legacy-acceptance.json':accepted},'published_identities':{'legacy-acceptance.json':legacy.file_identity(path)}}
        path=folder/(self.registration+'.json');path.write_bytes(core.canonical_bytes(value));path.chmod(0o600)

    def daemon(self,argv,**kwargs):
        self.calls.append(list(argv))
        if argv[:3]==['docker','ps','-aq']:
            role=next((v.split('=',2)[-1] for v in argv if v.startswith('label=com.docker.compose.service=')),None)
            return (self.rows[role]['Id']+'\n').encode() if role else b''
        if argv[:2]==['docker','inspect']:return core.canonical_bytes([next(row for row in self.rows.values() if row['Id']==argv[2])])
        if argv[:3]==['docker','image','inspect']:return core.canonical_bytes([self.images[argv[3]]])
        if argv[:3]==['docker','network','inspect']:return core.canonical_bytes([{'Name':'synthetic-net','Id':'f'*64}])
        if argv[:2]==['docker','exec']:
            return b'0\t0\t1\t1\t1\n' if 'remoteops-control-read' in argv else b'synthetic\tuuid\n7\n'
        raise AssertionError('unexpected mutation or query')

    @contextmanager
    def held(self):
        with self.engine._operation_lock() as high:
            if os.name!='posix':high.kind='high';high.active=True;high.path=self.engine.high_lock_path
            self.runtime.operation_high=high;self.engine._write_journal(self.context)
            yield high

    def test_six_copies_confirm_existing_data_with_real_target_configuration(self):
        with self.held():result=self.runtime.confirm_data(self.context['migration_effects']['recreate-data']['intent'])
        self.assertIsNotNone(result)
        self.assertEqual(len(result['secret_handoffs']),6)
        for role in legacy.DATA_ROLES:self.assertEqual(result['objects'][role]['mounts'],legacy.container_identity(self.rows[role])['mounts'])
        self.assertFalse(any('up' in call or 'stop' in call for call in self.calls))

    def fresh(self):
        value=MountHandoffTests('test_six_copies_confirm_existing_data_with_real_target_configuration');value.setUp();self.addCleanup(value.doCleanups);return value

    def test_equal_mounts_do_not_read_any_secret_or_require_handoff_authority(self):
        mounts=copy.deepcopy(self.baseline['guacd']['mounts'])
        with patch.object(config,'read_runtime_secret',side_effect=AssertionError('unnecessary Secret read')):
            self.assertEqual(self.runtime._old_target_mount_handoff('guacd',mounts,mounts),[])
        tmpfs={'type':'tmpfs','source':'','target':'/tmp','rw':True}
        self.assertEqual(self.runtime._old_target_mount_handoff('guacd',[tmpfs],[tmpfs]),[])

    def test_mount_shape_volume_unapproved_target_type_rw_and_network_reject(self):
        cases=('volume','target','type','rw','extra','missing','duplicate','unknown_field','unapproved','network','role','source_key','caller_receipt','accepted_receipt','high')
        for case in cases:
            with self.subTest(case=case):
                f=self.fresh();mounts=f.rows['app-mysql']['Mounts'];secret=next(v for v in mounts if v['Type']=='bind')
                if case=='volume':mounts[0]['Name']='different-volume'
                elif case=='target':secret['Destination']='/run/secrets/wrong'
                elif case=='type':secret['Type']='volume';secret['Name']='different'
                elif case=='rw':secret['RW']=True
                elif case=='extra':mounts.append({'Type':'bind','Source':secret['Source'],'Destination':'/extra','RW':False})
                elif case=='missing':mounts.remove(secret)
                elif case=='duplicate':mounts.append(copy.deepcopy(secret))
                elif case=='network':f.rows['app-mysql']['NetworkSettings']['Networks']['synthetic-net']['NetworkID']='e'*64
                elif case=='unapproved':secret['Source']=str(f.root/'not-approved')
                elif case=='source_key':f.runtime.values['APP_DB_PASSWORD_FILE']='wrong'
                elif case=='caller_receipt':f.context['migration_baseline']['secret_file_bindings']['bindings'][0]['relation']='wrong'
                elif case=='accepted_receipt':f.accepted['sample']['secret_file_bindings']['bindings'].clear();f.registry.joinpath('legacy-acceptance.json').write_bytes(core.canonical_bytes(f.accepted))
                elif case=='role':f.g7['bindings'][0]['role']='frontend'
                elif case=='unknown_field':f.baseline['app-mysql']['mounts'][0]['unknown']='value'
                with f.held():
                    if case=='high':f.runtime.operation_high.kind='control'
                    self.assertIsNone(f.runtime.confirm_data(f.context['migration_effects']['recreate-data']['intent']))

    def test_file_identity_bytes_and_bound_read_races_are_rejected(self):
        for case in ('source_replace','approved_replace','contents','during_read'):
            with self.subTest(case=case):
                f=self.fresh();source,approved=f.secret_paths['app_db_password']
                if case.endswith('replace'):
                    path=source if case=='source_replace' else approved;other=path.with_suffix('.new');other.write_bytes(path.read_bytes());other.chmod(0o600);os.replace(other,path)
                elif case=='contents':source.write_bytes(b'changed-private-value')
                original=config.read_runtime_secret
                def change(path,**kwargs):
                    value=original(path,**kwargs)
                    if case=='during_read':
                        replacement=approved.with_suffix('.race');replacement.write_bytes(approved.read_bytes());replacement.chmod(0o600);os.replace(replacement,approved)
                    return value
                with f.held(),patch.object(config,'read_runtime_secret',side_effect=change):
                    self.assertIsNone(f.runtime.confirm_data(f.context['migration_effects']['recreate-data']['intent']))

    @unittest.skipUnless(os.name=='posix','real strict permissions and alias metadata require isolated Linux')
    def test_permissions_and_same_file_alias_content_only_approved(self):
        for case in ('source_mode','approved_mode','alias','alias_rebind'):
            with self.subTest(case=case):
                f=self.fresh();source,approved=f.secret_paths['app_db_password']
                if case.endswith('mode'):(source if case=='source_mode' else approved).chmod(0o644)
                else:
                    alias=f.root/'alias';alias.symlink_to(approved.parent,target_is_directory=True);alias_path=alias/approved.name
                    f.old_render['secrets']['app_db_password']['file']=str(alias_path)
                    f.g7=legacy.read_secret_file_bindings(f.actual,{'SOURCE':f.old_render});f.context['migration_baseline']['secret_file_bindings']=f.g7
                    for role in ('app-mysql','proxmox-refresh-worker'):
                        for item in f.baseline[role]['mounts']:
                            if item['target']=='/run/secrets/app_db_password':item['source']=str(alias_path)
                    f.write_authority()
                opened=[];original=core.os.open;secret_reader=config.read_runtime_secret
                def track(path,*args,**kwargs):opened.append(os.fspath(path));return original(path,*args,**kwargs)
                def rebind(path,**kwargs):
                    value=secret_reader(path,**kwargs)
                    if case=='alias_rebind' and path==approved:
                        alternate=f.root/'alternate';alternate.mkdir();other=alternate/approved.name;other.write_bytes(approved.read_bytes());other.chmod(0o600);alias.unlink();alias.symlink_to(alternate,target_is_directory=True)
                    return value
                with f.held(),patch.object(core.os,'open',side_effect=track),patch.object(config,'read_runtime_secret',side_effect=rebind):
                    result=f.runtime.confirm_data(f.context['migration_effects']['recreate-data']['intent'])
                if case=='alias':
                    self.assertIsNotNone(result);self.assertIn(str(approved),opened);self.assertNotIn(str(alias_path),opened)
                    self.assertTrue(any(v['relation']=='SAME_FILE' for v in result['secret_handoffs']))
                else:self.assertIsNone(result)

    def test_worker_handoff_receipt_keeps_real_new_mounts_and_new_to_new_is_strict(self):
        row=self.rows['proxmox-refresh-worker'];row['State'].update(Status='created',Running=False,Pid=0,StartedAt='0001-01-01T00:00:00Z');row['RestartCount']=0
        with self.held() as high:
            data=self.runtime.confirm_data(self.context['migration_effects']['recreate-data']['intent'])
            intent={'previous':self.baseline['proxmox-refresh-worker'],'control_lock_path':str(self.engine.control_lock_path),'data_receipt':data}
            if os.name!='posix':
                from runtime_release.locks import HeldLock
                fd=os.open(self.engine.control_lock_path,os.O_RDWR|os.O_CREAT,0o600);self.addCleanup(os.close,fd)
                low=HeldLock(self.engine.control_lock_path,fd,'control',2)
                manager=__import__('contextlib').nullcontext(low)
            else:manager=high.control(self.engine.control_lock_path)
            with manager as low:
                result=self.runtime.confirm_worker(intent,low)
                self.assertIsNotNone(result);self.assertEqual(result['object']['mounts'],legacy.container_identity(row)['mounts'])
                self.assertEqual(len(result['secret_handoffs']),1)
                secret=next(v for v in row['Mounts'] if v['Type']=='bind');secret['Source']=str(self.secret_paths['app_db_password'][0])
                with self.assertRaises(core.ReleaseError):self.runtime.assert_staged_worker(result,low)

    def test_assert_data_remains_exact_new_object_not_old_normalized_receipt(self):
        with self.held():result=self.runtime.confirm_data(self.context['migration_effects']['recreate-data']['intent'])
        self.runtime.assert_data(result)
        row=self.rows['app-mysql'];secret=next(v for v in row['Mounts'] if v['Type']=='bind');secret['Source']=str(self.secret_paths[secret['Destination'].split('/')[-1]][0])
        with self.assertRaises(core.ReleaseError):self.runtime.assert_data(result)

    def test_fresh_unknown_existing_data_confirms_and_enters_config_resolved_gate(self):
        """Real stage engine/data consumer; unchanged resolver/H are declared seams."""
        self.plan.metadata.update(target_env_sha256='b'*64,target_compose_sha256='c'*64)
        self.context['plan']=self.plan.as_dict()
        self.context['migration_effects']['stop-writers']={'state':'CONDITIONAL_CONFIRMED','receipt':{'accepted':True}}
        self.context['migration_effects']['recreate-data']['intent'].update(version_root=self.plan.version_root,
            source_commit=self.plan.source_commit,env_sha256='b'*64,compose_sha256='c'*64)
        first=core.canonical_bytes(self.context);trace=[]
        with self.held():pass
        unknown=self.registry/'journal'/self.op/'UNKNOWN-recreate-data.json';unknown.parent.mkdir(mode=0o700)
        unknown.write_bytes(first);unknown.chmod(0o600)
        # A fresh runtime is used; there is no already-cached confirmation.
        runtime=legacy.MigrationRuntime.__new__(legacy.MigrationRuntime)
        runtime.__dict__.update(self.runtime.__dict__)
        def forbidden(*args):self.fail('existing UNKNOWN action must never be replayed')
        runtime.recreate_data=forbidden;runtime.stop_writers=forbidden
        runtime.assert_writers_stopped=lambda baseline:trace.append('already_confirmed_writers_stay_stopped')
        def resolver(plan,context,high):
            self.assertTrue(high.active)
            self.assertEqual(len(context['data_receipt']['secret_handoffs']),6)
            trace.append('resolver_called_after_real_data_confirmation')
        def gates(plan,data,baseline):
            trace.append('database_gate_entered')
            # This fixture deliberately ends at the unchanged next gate.
            return {'backend_h':False,'gateway_h':True,'guac_auth':True,'guac_schema':True}
        runtime.database_gates=gates
        self.engine.migration_resolver=resolver;self.engine.adapter.migration_runtime=runtime
        before_stop=copy.deepcopy(self.context['migration_effects']['stop-writers'])
        result=self.engine.resume(self.op)
        persisted=json.loads((self.registry/'journal'/(self.op+'.json')).read_bytes())
        self.assertEqual(result.status,'UNKNOWN');self.assertEqual(persisted['migration_phase'],'CONFIG_RESOLVED')
        self.assertEqual(persisted['detail'],'LEGACY_DATABASE_GATES_FAILED')
        self.assertEqual(persisted['migration_effects']['recreate-data']['state'],'CONFIRMED')
        self.assertEqual(persisted['migration_effects']['recreate-data']['returned']['status'],'UNKNOWN')
        self.assertEqual(persisted['migration_effects']['stop-writers'],before_stop)
        self.assertEqual(unknown.read_bytes(),first)
        self.assertIn('resolver_called_after_real_data_confirmation',trace);self.assertIn('database_gate_entered',trace)
        self.assertFalse(any('up' in call or 'stop' in call for call in self.calls))


if __name__=='__main__':unittest.main()
