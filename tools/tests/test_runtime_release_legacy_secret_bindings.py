import copy,json,os,sys,tempfile,unittest,subprocess
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).parents[1]))
sys.path.insert(0,str(Path(__file__).parent))
from runtime_release import legacy,config,core
from test_runtime_release_default_actual import ApprovalFixture
from test_runtime_release_config import actual_values
from test_runtime_release_legacy_compat_ca import SYNTHETIC_CA_BUNDLE

class LegacySecretBindingTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.approved=self.root/'approved';self.old=self.root/'old'
        for p in (self.approved,self.old):p.write_bytes(b'synthetic-password');p.chmod(0o600)
        self.actual={'values':{'APP_DB_PASSWORD_FILE':str(self.approved)},'roles':{role:{'source':'SOURCE'} for role in config.RUNTIME_ROLE_NAMES},'sources':{'SOURCE':{}}}
        self.render={'services':{role:{'secrets':[]} for role in config.RUNTIME_ROLE_NAMES},'secrets':{'app_db_password':{'file':str(self.approved)}}}
        self.render['services']['api']['secrets']=[{'source':'app_db_password','target':'app_db_password'}]
        self.renders={'SOURCE':self.render}
    def read(self):return legacy.read_secret_file_bindings(self.actual,self.renders)
    def test_same_file_and_two_trusted_equal_copies(self):
        value=self.read();self.assertEqual(value['version'],1);self.assertEqual(value['bindings'][0]['relation'],'SAME_FILE')
        self.render['secrets']['app_db_password']['file']=str(self.old)
        value=self.read();self.assertEqual(value['bindings'][0]['relation'],'TRUSTED_COPY_EQUAL')
        self.assertNotEqual(value['bindings'][0]['source_identity']['ino'],value['bindings'][0]['approved_identity']['ino'])
        text=json.dumps(value);self.assertNotIn('synthetic-password',text);self.assertNotIn('sha256',text);self.assertNotIn('size',text)

    def test_receipt_preserves_both_original_lexical_references(self):
        approved=str(self.approved.parent)+os.sep+'.'+os.sep+self.approved.name
        source=str(self.old.parent)+os.sep+'.'+os.sep+self.old.name
        self.actual['values']['APP_DB_PASSWORD_FILE']=approved
        self.render['secrets']['app_db_password']['file']=source
        row=self.read()['bindings'][0]
        self.assertEqual(row['approved_path'],approved);self.assertEqual(row['source_path'],source)
    def test_different_copy_or_bad_use_target_key_rejected(self):
        self.render['secrets']['app_db_password']['file']=str(self.old);self.old.write_bytes(b'different');self.old.chmod(0o600)
        with self.assertRaises(core.ReleaseError):self.read()
        self.render['secrets']['app_db_password']['file']=str(self.approved)
        self.render['services']['api']['secrets'][0]['target']='wrong'
        with self.assertRaises(core.ReleaseError):self.read()
        self.render['services']['api']['secrets'][0]['target']='app_db_password';self.actual['values'].clear()
        with self.assertRaises(core.ReleaseError):self.read()
    @unittest.skipUnless(os.name=='posix','strict real parent symlink fixture requires Linux')
    def test_untrusted_alias_same_file_content_opens_only_approved(self):
        folder=self.root/'real';folder.mkdir();real=folder/'password';real.write_bytes(b'synthetic-password');real.chmod(0o600)
        link=self.root/'alias';link.symlink_to(folder,target_is_directory=True)
        self.actual['values']['APP_DB_PASSWORD_FILE']=str(real);self.render['secrets']['app_db_password']['file']=str(link/'password')
        opened=[];original=core.os.open
        def track(path,*args,**kw):opened.append(os.fspath(path));return original(path,*args,**kw)
        with patch.object(core.os,'open',side_effect=track):value=self.read()
        self.assertEqual(value['bindings'][0]['relation'],'SAME_FILE');self.assertIn(str(real),opened);self.assertNotIn(str(link/'password'),opened)

    @unittest.skipUnless(os.name=='posix','real alias rebind requires Linux')
    def test_same_file_alias_rebind_after_approved_read_rejected(self):
        folder=self.root/'first';folder.mkdir();real=folder/'password';real.write_bytes(b'synthetic-password');real.chmod(0o600)
        second=self.root/'second';second.mkdir();other=second/'password';other.write_bytes(b'synthetic-password');other.chmod(0o600)
        link=self.root/'alias';link.symlink_to(folder,target_is_directory=True)
        self.actual['values']['APP_DB_PASSWORD_FILE']=str(real);self.render['secrets']['app_db_password']['file']=str(link/'password')
        original=config.read_runtime_secret
        def rebind(path,**kw):
            value=original(path,**kw);link.unlink();link.symlink_to(second,target_is_directory=True);return value
        with patch.object(config,'read_runtime_secret',side_effect=rebind),self.assertRaisesRegex(core.ReleaseError,'LEGACY_SECRET_SOURCE_DRIFT'):self.read()

    def test_unknown_or_wrong_role_use_is_rejected_by_binding_helper(self):
        for logical in ('unknown','gateway_db_root_password'):
            self.render['services']['api']['secrets']=[logical]
            self.render['secrets'][logical]={'file':str(self.approved)}
            with self.subTest(logical=logical),self.assertRaisesRegex(core.ReleaseError,'LEGACY_SECRET_USE_INVALID'):self.read()
    def test_duplicate_target_or_missing_mandatory_binding_reject(self):
        self.render['services']['api']['secrets']*=2
        with self.assertRaises(core.ReleaseError):self.read()
        with self.assertRaises(core.ReleaseError):legacy.validate_secret_file_bindings({})

    def test_role_source_closure_and_target_type_reject(self):
        self.actual['sources']['unused']={};self.renders['unused']=self.render
        with self.assertRaises(core.ReleaseError):self.read()
        del self.actual['sources']['unused'];del self.renders['unused']
        self.render['services']['api']['secrets'][0]['target']=True
        with self.assertRaises(core.ReleaseError):self.read()

    def test_malformed_receipt_is_a_fixed_rejection(self):
        value=self.read()
        for field in ('role','logical','source','source_key','target','relation'):
            bad=copy.deepcopy(value);bad['bindings'][0][field]=[]
            with self.subTest(field=field),self.assertRaises(core.ReleaseError):
                legacy.validate_secret_file_bindings(bad)

    def test_copy_second_read_and_final_first_identity_drift_reject(self):
        self.render['secrets']['app_db_password']['file']=str(self.old)
        original=config.read_runtime_secret
        def change_before(path,**kw):
            if path==self.old:self.old.write_bytes(b'synthetic-password');self.old.chmod(0o600)
            return original(path,**kw)
        with patch.object(config,'read_runtime_secret',side_effect=change_before),self.assertRaises(core.ReleaseError):self.read()
        def change_after(path,**kw):
            data=original(path,**kw)
            if path==self.old:self.approved.write_bytes(b'changed');self.approved.chmod(0o600)
            return data
        with patch.object(config,'read_runtime_secret',side_effect=change_after),self.assertRaises(core.ReleaseError):self.read()

    @unittest.skipUnless(os.name=='posix','strict original lexical trust requires Linux')
    def test_unsafe_alias_cannot_enter_copy_branch_and_password_mode_stays_strict(self):
        link=self.root/'unsafe';link.symlink_to(self.old.parent,target_is_directory=True)
        self.render['secrets']['app_db_password']['file']=str(link/self.old.name)
        with self.assertRaises(core.ReleaseError):self.read()
        self.render['secrets']['app_db_password']['file']=str(self.old);self.old.chmod(0o640)
        with self.assertRaises(core.ReleaseError):self.read()


@unittest.skipUnless(os.name=='posix' and getattr(os,'geteuid',lambda:1)()==0,
                     'actual Bash metadata and POSIX alias producer require isolated Linux root')
class DefaultSecretBindingConsumerTests(unittest.TestCase):
    """Real G7 consumers; synthetic process replies and admit's target package gate."""
    def setUp(self):
        self.f=f=ApprovalFixture();self.addCleanup(f.close)
        f.actual_values=actual_values();f.actual_values['COMPOSE_PROJECT_NAME']='synthetic'
        self.definitions={b.compose_name:b for b in config.SECRET_BINDINGS}
        approved=f.root/'approved-secrets';approved.mkdir(mode=0o700)
        for binding in config.SECRET_BINDINGS:
            path=approved/binding.source_key
            if not path.exists():
                path.write_bytes(SYNTHETIC_CA_BUNDLE if binding.compose_name=='proxmox_ca_bundle.crt' else b'synthetic-password')
                path.chmod(0o644 if binding.compose_name=='proxmox_ca_bundle.crt' else 0o600)
            f.actual_values[binding.source_key]=str(path)
        f._write_values()
        static={'SOURCE-COMMIT.txt':(legacy.LEGACY_SOURCE+'\n').encode(),'deploy/p2-003/docker-compose.yml':b'services: {}\n'}
        for name in ('proxmox-refresh-control.sh','proxmox-refresh-env.py','runtime-env.sh','fe012-21-contract-preflight.sh'):
            static['deploy/p2-003/scripts/'+name]=b'# synthetic process interface\n'
        for name,data in static.items():f._write_private(f.package/name,data)
        manifest=''.join(core.sha256(data)+'  '+name+'\n' for name,data in sorted(static.items())).encode()
        f._write_private(f.package/'MANIFEST-SHA256.txt',manifest);f.payload['manifest_sha256']=core.sha256(manifest)
        self.groups={}
        for name in ('SOURCE01','SOURCE02','SOURCE03','SOURCE04'):
            root=f.root/name;root.mkdir(mode=0o700);f._write_source(root,'synthetic_db','synthetic-secret')
            self.groups[name]=f._source_descriptor(root)
        selected={'SOURCE01':['proxmox-refresh-worker'],'SOURCE02':['api','gateway','gateway-worker','revoke-worker','sync-worker'],
                  'SOURCE03':['frontend','guacamole'],'SOURCE04':['app-mysql','gateway-db','guac-db','guacd']}
        self.roles={role:{'source':source,'cid':f.payload['container_ids'][role]} for source,names in selected.items() for role in names}
        approval=f._approval();approval.update(sources=self.groups,roles=self.roles);f._write_approval(approval)
        alias=f.root/'alias';alias.symlink_to(approved,target_is_directory=True)
        copies=f.root/'copies';copies.mkdir(mode=0o700)
        uses={
            'api':['app_db_password','app_gateway_key','app_control_key','app_event_key','api_tls_cert','api_tls_key','gateway_tls_ca','proxmox_api_token','proxmox_ca_bundle.crt'],
            'gateway':['gateway_db_password','gateway_key','control_key','event_key','extension_key','api_tls_ca','gateway_tls_cert','gateway_tls_key'],
            'gateway-worker':['gateway_db_password','gateway_key','control_key','event_key','api_tls_ca'],
            'revoke-worker':['app_db_password','app_gateway_key','gateway_tls_ca','proxmox_api_token','proxmox_ca_bundle.crt'],
            'sync-worker':['app_db_password','feishu_app_secret','feishu_base_app_token'],
            'proxmox-refresh-worker':['app_db_password','proxmox_api_token','proxmox_ca_bundle.crt'],
            'guacamole':['guac_db_password','extension_key','gateway_tls_ca','guac_connection_catalog'],
            'app-mysql':['app_db_password','app_db_root_password'],'gateway-db':['gateway_db_password','gateway_db_root_password'],
            'guac-db':['guac_db_password','guac_db_root_password']}
        self.renders={name:{'services':{},'secrets':{},'volumes':{},'networks':{}} for name in self.groups}
        self.rows={};self.images={};self.records=[]
        for i,role in enumerate(config.RUNTIME_ROLE_NAMES):
            source=self.roles[role]['source'];render=self.renders[source]
            command=['python','-m','app.tasks.proxmox_refresh_scheduler'] if role=='proxmox-refresh-worker' else ['/bin/synthetic-interface',role]
            env={'APP_PROXMOX_BACKGROUND_REFRESH_ENABLED':'true'} if role=='proxmox-refresh-worker' else {}
            key='API_IMAGE' if role in {'api','sync-worker','revoke-worker','proxmox-refresh-worker'} else 'GATEWAY_IMAGE' if role in {'gateway','gateway-worker'} else 'FRONTEND_IMAGE' if role=='frontend' else None
            tag=f.actual_values[key] if key else 'synthetic/'+role+':fixed'
            image='sha256:'+core.sha256(tag.encode());cid=f.payload['container_ids'][role]
            service={'image':tag,'entrypoint':[],'command':command,'environment':env,'user':'0','networks':{},'volumes':[],'ports':[],'secrets':uses.get(role,[])}
            render['services'][role]=service;mounts=[]
            for logical in uses.get(role,[]):
                binding=self.definitions[logical];path=Path(f.actual_values[binding.source_key])
                if source=='SOURCE02' and logical!='proxmox_ca_bundle.crt':path=alias/path.name
                elif source=='SOURCE04':
                    path=copies/logical;path.write_bytes(b'synthetic-password');path.chmod(0o600)
                render['secrets'][logical]={'file':str(path)}
                mounts.append({'Type':'bind','Source':str(path),'Destination':'/run/secrets/'+logical,'RW':False})
            self.images[tag]={'Id':image,'Config':{'Entrypoint':[],'Cmd':None,'Env':[],'User':'0','Labels':{'org.opencontainers.image.revision':legacy.LEGACY_SOURCE}}}
            desc=self.groups[source]
            self.rows[cid]={'Id':cid,'Image':image,'Config':{'Image':tag,'Entrypoint':[],'Cmd':command,'Env':[k+'='+v for k,v in env.items()],'User':'0','Labels':{'com.docker.compose.project':'synthetic','com.docker.compose.service':role,'com.docker.compose.project.working_dir':desc['env']['resolve_root'],'com.docker.compose.project.config_files':desc['compose']['path'],'org.opencontainers.image.revision':legacy.LEGACY_SOURCE}},'State':{'Status':'running','Running':True,'Pid':i+10,'Paused':False,'Restarting':False,'Health':{'Status':'healthy'}},'Mounts':mounts,'HostConfig':{'PortBindings':{}},'NetworkSettings':{'Networks':{}}}
        # Bad unassigned service/unused definition must not enter selected projection.
        self.renders['SOURCE01']['services']['api']={'secrets':['unknown-unused']}
        self.renders['SOURCE01']['secrets']['unknown-unused']={'file':str(alias/'missing')}
        self.input=f.root/'input.json';f._write_private(self.input,core.canonical_bytes(f.payload))
        self.registry=f.root/'registry'/'synthetic';self.registry.mkdir(mode=0o700)
    def external(self,argv,**kw):
        self.records.append(list(argv))
        if argv[0]=='/usr/bin/bash':
            text='RESULT:PASS\nCODE:STATUS_OK\nFENCE_STATE:CONFIRMED_TRUE\nRESIDUAL_PRESENT:false\n' if argv[-1]=='status' else 'FE012_21_PREFLIGHT=PASS MODE=SERVICE SCOPE=HOST_SCHEMA ROLE='+kw['env']['FE012_21_HOST_ROLE']+'\n'
        elif argv[1]=='compose':
            source=Path(argv[argv.index('--project-directory')+1]).name
            text=json.dumps(self.renders[source])
        elif argv[1]=='ps':
            role=next(x.split('=',2)[2] for x in argv if x.startswith('label=com.docker.compose.service='));text=self.f.payload['container_ids'][role]+'\n'
        elif argv[1]=='inspect':text=json.dumps([copy.deepcopy(self.rows[argv[2]])])
        elif argv[1:3]==['image','inspect']:text=json.dumps([self.images[argv[3]]])
        elif argv[1]=='exec':text='synthetic_db\tsynthetic_uuid\n1\n' if 'remoteops-db-read' in argv else 'guacamole_synthetic_schema\n8.0.46\n'
        else:raise AssertionError('unexpected synthetic external interface')
        return subprocess.CompletedProcess(argv,0,stdout=text if kw.get('text') else text.encode(),stderr='' if kw.get('text') else b'')
    def sample(self):
        with patch.object(subprocess,'run',side_effect=self.external):
            return legacy.LegacyRuntimeReader(self.f.payload,self.f.layout,approval_root=self.f.approval_root).sample(self.f.payload,self.f.layout)
    def registration(self):
        return legacy.LegacyRegistration(self.registry.parent,environment='synthetic',high_lock_path=self.f.root/'high.lock',control_lock_path=self.f.root/'low.lock')
    def register(self):
        with patch.object(subprocess,'run',side_effect=self.external):return self.registration().register(self.input,self.f.payload['operation_id'])
    def test_actual_sample_28_aliases_six_copies_stable_and_lexical_mounts(self):
        opened=[];original=core.os.open
        def track(path,*args,**kw):opened.append(os.fspath(path));return original(path,*args,**kw)
        with patch.object(core.os,'open',side_effect=track):sample=self.sample()
        receipt=sample['secret_file_bindings'];self.assertEqual(len(receipt['bindings']),43)
        self.assertEqual(sum(row['relation']=='TRUSTED_COPY_EQUAL' for row in receipt['bindings']),6)
        aliases=[row for row in receipt['bindings'] if '/alias/' in row['source_path']];self.assertEqual(len(aliases),28)
        self.assertTrue(all(row['source_path'] not in opened for row in aliases))
        for source in ('SOURCE01','SOURCE02'):
            with self.subTest(strict_general_source=source),self.assertRaises(core.ReleaseError):config.validate_rendered_runtime_secrets(self.renders[source])
        self.assertEqual(sample,self.sample())
        for binding in config.SECRET_BINDINGS:self.assertEqual(sample['values'][binding.source_key],self.f.actual_values[binding.source_key])
        cid=self.f.payload['container_ids']['api'];self.rows[cid]['Mounts'][0]['Source']=self.f.actual_values['APP_DB_PASSWORD_FILE']
        with self.assertRaisesRegex(core.ReleaseError,'LEGACY_OBJECT_CONFIG_INVALID'):self.sample()
    def test_registration_targets_resume_re_read_and_no_private_revision(self):
        self.assertEqual(self.register()['status'],'REGISTERED')
        receipt=json.loads((self.registry/'legacy-acceptance.json').read_bytes())['sample']['secret_file_bindings']
        self.assertEqual(len(receipt['bindings']),43)
        store=config.CurrentConfigStore(self.registry,environment='synthetic');revisions=list(store.revisions.glob('*.json'))
        self.assertEqual(len(revisions),1);revision=json.loads(revisions[0].read_bytes())
        self.assertNotIn('secret_file_bindings',json.dumps(revision));self.assertNotIn('/alias/',json.dumps(revision))
        before=len(self.records)
        with patch.object(subprocess,'run',side_effect=self.external):self.registration().resume(self.f.payload['operation_id'])
        self.assertGreater(len(self.records),before)
        path=Path(self.f.actual_values['APP_DB_PASSWORD_FILE']);path.write_bytes(b'changed');path.chmod(0o600)
        with patch.object(subprocess,'run',side_effect=self.external),self.assertRaises(core.ReleaseError):self.registration().resume(self.f.payload['operation_id'])
    def test_resume_missing_or_changed_accepted_binding_rejects(self):
        self.register();path=self.registry/'journal'/(self.f.payload['operation_id']+'.json');saved=json.loads(path.read_bytes())
        for change in ('missing','identity','purpose','incomplete'):
            journal=copy.deepcopy(saved)
            if change=='missing':del journal['sample']['secret_file_bindings']
            elif change=='identity':
                row=journal['sample']['secret_file_bindings']['bindings'][0];row['approved_identity']['ino']+=1;row['source_identity']['ino']+=1
            elif change=='purpose':journal['sample']['secret_file_bindings']['bindings'][0]['source_key']='wrong'
            else:journal['sample']['secret_file_bindings']['bindings'].pop()
            self.f._write_private(path,core.canonical_bytes(journal))
            with self.subTest(change=change),patch.object(subprocess,'run',side_effect=self.external),self.assertRaises(core.ReleaseError):self.registration().resume(self.f.payload['operation_id'])
    def test_admit_real_consumer_re_reads_and_checks_bindings(self):
        # Synthetic target inputs isolate G7 from the unchanged package gate.
        self.register();target=self.f.root/'target';target.mkdir(mode=0o700);source='a'*40
        self.f._write_private(target/'.env',b'COMPOSE_PROJECT_NAME=synthetic\n')
        self.f._write_private(target/'docker-compose.yml',b'services: {}\n')
        self.f._write_private(target/'offline-images'/'MANIFEST.json',b'[]\n')
        # Target verification is a pre-existing material gate, separately covered;
        # consumer body and default old sample remain real.
        plan=SimpleNamespace(environment='synthetic',project='synthetic',operation_id=self.f.payload['operation_id'],source_commit=source,version_root=str(target),metadata={'previous_version_root':str(self.f.package),'target_env_sha256':core.sha256((target/'.env').read_bytes()),'target_compose_sha256':core.sha256((target/'docker-compose.yml').read_bytes())})
        window={**self.f.payload['window'],'target_source_commit':source,'target_version_root':str(target)}
        self.f._write_private(self.registry/'legacy-maintenance-window.json',core.canonical_bytes(window))
        runtime=legacy.MigrationRuntime.__new__(legacy.MigrationRuntime);runtime.root=target;runtime.registry=self.registry;runtime._rendered={'services':{},'secrets':{},'networks':{},'volumes':{}}
        runtime.values=self.f.actual_values;runtime.reader=legacy.LegacyRuntimeReader.__new__(legacy.LegacyRuntimeReader);runtime.reader.env={}
        with patch('runtime_release.material.verify_release'),patch.object(subprocess,'run',side_effect=self.external):
            sample=runtime.admit(plan);self.assertEqual(len(sample['secret_file_bindings']['bindings']),43)
            path=self.registry/'legacy-acceptance.json';saved=json.loads(path.read_bytes())
            for change in ('missing','identity','purpose','incomplete'):
                record=copy.deepcopy(saved)
                if change=='missing':del record['sample']['secret_file_bindings']
                elif change=='identity':
                    row=record['sample']['secret_file_bindings']['bindings'][0];row['approved_identity']['ino']+=1;row['source_identity']['ino']+=1
                elif change=='purpose':record['sample']['secret_file_bindings']['bindings'][0]['target']='/run/secrets/other'
                else:record['sample']['secret_file_bindings']['bindings'].pop()
                self.f._write_private(path,core.canonical_bytes(record))
                with self.subTest(change=change),self.assertRaises(core.ReleaseError):runtime.admit(plan)
            self.f._write_private(path,core.canonical_bytes(saved))
            secret=Path(self.f.actual_values['APP_DB_PASSWORD_FILE']);replacement=secret.with_suffix('.new');replacement.write_bytes(secret.read_bytes());replacement.chmod(0o600);replacement.replace(secret)
            with self.assertRaises(core.ReleaseError):runtime.admit(plan)

    def test_actual_sample_wrong_use_copy_bytes_and_strict_approved_path_reject(self):
        render=self.renders['SOURCE02'];saved=copy.deepcopy(render)
        for kind in ('unknown','role','target'):
            self.renders['SOURCE02']=copy.deepcopy(saved);render=self.renders['SOURCE02']
            logical='app_db_password'
            if kind=='unknown':render['services']['api']['secrets'][0]='unknown'
            elif kind=='role':render['services']['api']['secrets'][0]='gateway_db_root_password';render['secrets']['gateway_db_root_password']={'file':self.f.actual_values['GATEWAY_DB_ROOT_PASSWORD_FILE']}
            elif kind=='target':render['services']['api']['secrets'][0]={'source':logical,'target':'wrong'}
            with self.subTest(kind=kind),self.assertRaises(core.ReleaseError):self.sample()
        self.renders['SOURCE02']=saved
        copied=Path(self.renders['SOURCE04']['secrets']['app_db_password']['file']);copied.write_bytes(b'different');copied.chmod(0o600)
        with self.assertRaisesRegex(core.ReleaseError,'LEGACY_SECRET_COPY_DIFFERS'):self.sample()
        copied.write_bytes(b'synthetic-password');copied.chmod(0o600)
        approved=Path(self.f.actual_values['APP_DB_PASSWORD_FILE']);approved.chmod(0o640)
        with self.assertRaisesRegex(core.ReleaseError,'UNSAFE_PRIVATE_MODE'):self.sample()
        approved.chmod(0o600)
        parent=approved.parent;parent.chmod(0o770)
        with self.assertRaisesRegex(core.ReleaseError,'RUNTIME_SECRET_FILE_INVALID'):self.sample()
        parent.chmod(0o700)
        other=approved.with_suffix('.other');approved.rename(other);approved.symlink_to(other)
        with self.assertRaisesRegex(core.ReleaseError,'RUNTIME_SECRET_FILE_INVALID'):self.sample()

    def test_actual_approval_missing_secret_key_is_rejected(self):
        del self.f.actual_values['APP_DB_PASSWORD_FILE'];self.f._write_values()
        self.f.rewrite_approval(lambda approval:approval.update(values=self.f._descriptor(self.f.values_path,resolve_root=self.f.values_root,private=True)))
        with self.assertRaises(core.ReleaseError):self.sample()

if __name__=='__main__':unittest.main(verbosity=2)
