"""D-115 independent observation structure; real legacy public consumer."""
import copy,json,os,sys,tempfile,unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
sys.path[:0]=[str(Path(__file__).parents[1]),str(Path(__file__).parent)]
from runtime_release import application,config,core,material
import test_runtime_release_guac_projection as guac_tests

OFFICIAL='guacamole/guacamole:1.6.0'
IMAGE_ID='sha256:'+'6'*64
RATIO='APP_FILE_TRANSFER_VOLUME_LIMIT_RATIO'
CORS='APP_CORS_ORIGINS'
APPROVED='["https://approved.example.invalid"]'
OLD_WORKER='["https://worker.example.invalid"]'

class FloatReadbackTests(unittest.TestCase):
    def compare(self,expected,observed,key=RATIO):
        role=config.RoleSnapshot.from_mapping('api',{'environment':{key:expected},'command':[],'user':None,'ports':[],'networks':[],'volumes':[]})
        rendered={'services':{'api':{'environment':{key:observed}}}}
        return config._validate_role_render_projection(rendered,{'api':role})
    def test_independently_observed_float_texts_equal(self):self.compare('0.80','0.8')
    def test_distinct_close_nonfinite_and_other_types_stay_strict(self):
        for expected,observed in (('0.8','0.81'),('1.0000000000000002','1'),('NaN','NaN'),('0.8','inf'),('0.8','-inf'),('0.8','not-number'),('0.8',True)):
            with self.subTest(expected=expected,observed=observed),self.assertRaises(core.ReleaseError):self.compare(expected,observed)
        with self.assertRaises(core.ReleaseError):self.compare('080','80',key='APP_LOG_LEVEL')

class LegacyRoleReadbackTests(unittest.TestCase):
    def setUp(self):
        self.fixture=guac_tests.GuacProjectionTests();self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)
        f=self.fixture;self.roles=copy.deepcopy(f.roles);self.base=dict(f.values)
        self.base[CORS]=APPROVED
        for name in ('api','revoke-worker'):
            self.roles[name]=replace(self.roles[name],environment={**self.roles[name].environment,RATIO:'0.80'})
        self.roles['api']=replace(self.roles['api'],environment={**self.roles['api'].environment,CORS:APPROVED})
        self.roles['sync-worker']=replace(self.roles['sync-worker'],environment={**self.roles['sync-worker'].environment,CORS:OLD_WORKER})
        self.roles['guacamole']=replace(self.roles['guacamole'],image=IMAGE_ID)
        archive=f.target/'offline-images/official-guac.tar';f.write(archive,b'synthetic immutable official image archive')
        row={'image':OFFICIAL,'image_id':IMAGE_ID,'source_commit':'a'*40,'platform':'linux/amd64','archive':archive.name,'sha256':core.sha256(archive.read_bytes())}
        self.manifest=f.target/'offline-images/MANIFEST.json';f.write(self.manifest,core.canonical_bytes([row]));self.row=row
        version=json.loads((f.target/'VERSION.json').read_bytes());version['image_manifest']={'path':'offline-images/MANIFEST.json','sha256':core.sha256(self.manifest.read_bytes()),'count':8};f.write(f.target/'VERSION.json',core.canonical_bytes(version))
        names=[p for p in f.target.rglob('*') if p.is_file() and p not in {f.target/'.env',f.target/'docker-compose.yml',f.target/'MANIFEST-SHA256.txt'}]
        f.write(f.target/'MANIFEST-SHA256.txt',''.join(core.sha256(p.read_bytes())+'  '+p.relative_to(f.target).as_posix()+'\n' for p in sorted(names)).encode())
        layout=application.resolve_layout(f.target)
        self.verified=material.ReleaseResult('MATERIAL_READY',f.target,layout,layout.version_record,layout.manifest)
        self.target_values={**self.base,**application.RuntimeApplication._material_config_fields(None,layout.version_record,f.target)}
    def normalized(self):
        f=self.fixture
        return application._legacy_target_role_expectations(actual_roles=self.roles,base_values=self.base,target_values=self.target_values,legacy_layout=f.layout,verified_material=self.verified)
    def project(self,roles):
        f=self.fixture;basis=application._legacy_guac_projection_base_values(actual_roles=self.roles,base_values=self.base,legacy_layout=f.layout,target_root=f.target)
        return config.project_generated_material_role_expectations(roles,base_values=basis,target_values=self.target_values,base_source=replace(f.baseline.source,version_root=str(f.runtime)),target_source=f.target_source)
    def test_four_independent_observations_and_normalization(self):
        # Literal observation structure is independent of computed target roles.
        observation={'api':{RATIO:'0.8'},'revoke-worker':{RATIO:'0.8'},'sync-worker':{CORS:APPROVED},'guacamole':{'image':OFFICIAL}}
        before=copy.deepcopy(self.roles);base=copy.deepcopy(self.base)
        projected=self.project(self.normalized())
        for name in ('api','revoke-worker'):
            role=replace(projected[name],environment={RATIO:projected[name].environment[RATIO]},volumes=(),bind_refs=(),secret_refs=(),allowed_secrets=(),ports=(),networks=(),command=(),user=None,image=None,database_client=None)
            config._validate_role_render_projection({'services':{name:{'environment':observation[name]}}},{name:role})
        self.assertEqual(projected['sync-worker'].environment[CORS],observation['sync-worker'][CORS]);self.assertEqual(projected['guacamole'].image,observation['guacamole']['image'])
        self.assertNotEqual(self.roles['sync-worker'].environment[CORS],APPROVED);self.assertEqual(self.roles,before);self.assertEqual(self.base,base)
        self.assertEqual(projected['api'].environment[CORS],before['api'].environment[CORS])
    def test_wrong_guac_reference_source_manifest_and_archive_reject(self):
        old=self.roles['guacamole']
        for image in ('sha256:'+'7'*64,'arbitrary/guacamole:1.6.0'):
            self.roles['guacamole']=replace(old,image=image)
            with self.subTest(image=image),self.assertRaises(core.ReleaseError):self.normalized()
        self.roles['guacamole']=old
        self.verified=replace(self.verified,version_record={**self.verified.version_record,'source_commit':'b'*40})
        with self.assertRaises(core.ReleaseError):self.normalized()
    def test_cors_prerequisites_and_other_key_are_preserved(self):
        original=copy.deepcopy(self.roles)
        for command,ports in ((('python','-m','app.main'),()),(original['sync-worker'].command,(config.PortReference.from_value('127.0.0.1:8000:8000'),))):
            self.roles['sync-worker']=replace(original['sync-worker'],command=command,ports=ports)
            with self.assertRaises(core.ReleaseError):self.normalized()
        self.roles=original
        for approved in ('not-json','[]','["https://one.example.invalid","https://two.example.invalid"]','["https://user:secret@one.example.invalid"]','["https://one.example.invalid/path"]'):
            self.base[CORS]=approved;self.target_values[CORS]=approved
            with self.subTest(approved=approved),self.assertRaises(core.ReleaseError):self.normalized()
        self.base[CORS]=APPROVED;self.target_values[CORS]=APPROVED
        self.roles['api']=replace(original['api'],environment={**original['api'].environment,CORS:OLD_WORKER})
        with self.assertRaises(core.ReleaseError):self.normalized()
    def test_real_public_legacy_consumer_uses_shared_target_helper(self):
        f=self.fixture;payload=json.loads(f.snapshot.read_bytes());payload['values']=self.base;payload['role_values']={k:v.to_mapping() for k,v in self.roles.items()};f.write(f.snapshot,core.canonical_bytes(payload))
        f.app.material_verifier=lambda root,**kw:self.verified
        baseline=f.app.store.revisions/'accepted.json';before=baseline.read_bytes();snapshot=f.snapshot.read_bytes()
        helper=getattr(application,'_legacy_target_role_expectations',None)
        with patch.object(application,'_legacy_target_role_expectations',wraps=helper) as shared:
            result=f.app.config_import(snapshot=f.snapshot,revision='readback-normalized');self.assertEqual(result['status'],'IMPORTED');self.assertEqual(shared.call_count,1)
        actual=f.app.store.read_revision('readback-normalized');self.assertEqual(actual.role_values['guacamole'].image,OFFICIAL);self.assertEqual(actual.role_values['sync-worker'].environment[CORS],APPROVED)
        self.assertEqual(baseline.read_bytes(),before);self.assertEqual(f.snapshot.read_bytes(),snapshot)
    def test_manifest_missing_duplicate_or_drift_and_archive_drift_reject(self):
        original=self.manifest.read_bytes();original_verified=self.verified
        for rows in ([],[self.row,self.row],[{**self.row,'source_commit':'b'*40}]):
            self.fixture.write(self.manifest,core.canonical_bytes(rows));digest=core.sha256(self.manifest.read_bytes())
            self.verified=replace(original_verified,manifest={**original_verified.manifest,'offline-images/MANIFEST.json':digest},version_record={**original_verified.version_record,'image_manifest':{'sha256':digest}})
            with self.subTest(rows=rows),self.assertRaises(core.ReleaseError):self.normalized()
        self.verified=original_verified;self.fixture.write(self.manifest,original+b' ')
        with self.assertRaises(core.ReleaseError):self.normalized()
        self.fixture.write(self.manifest,original);archive=self.fixture.target/'offline-images'/self.row['archive'];self.fixture.write(archive,b'changed archive')
        with self.assertRaises(core.ReleaseError):self.normalized()
    def test_cors_missing_keys_target_change_other_keys_and_modern_stay_strict(self):
        before=copy.deepcopy(self.roles)
        for name in ('api','sync-worker'):
            env=dict(before[name].environment);del env[CORS];self.roles={**before,name:replace(before[name],environment=env)}
            with self.subTest(role=name),self.assertRaises(core.ReleaseError):self.normalized()
        self.roles=before;self.target_values[CORS]=OLD_WORKER
        with self.assertRaises(core.ReleaseError):self.normalized()
        self.target_values[CORS]=APPROVED;result=self.normalized()
        for name,role in before.items():
            if name=='sync-worker':self.assertEqual({k:v for k,v in result[name].environment.items() if k!=CORS},{k:v for k,v in role.environment.items() if k!=CORS})
            else:self.assertEqual(result[name].environment,role.environment)
        with self.assertRaises(core.ReleaseError):application._legacy_target_role_expectations(actual_roles=self.roles,base_values=self.base,target_values=self.target_values,legacy_layout=replace(self.fixture.layout,source_commit='b'*40),verified_material=self.verified)
        # Ordinary modern generic projection has no B/C authorization.
        modern=self.project(self.roles)
        self.assertEqual(modern['guacamole'].image,IMAGE_ID);self.assertEqual(modern['sync-worker'].environment[CORS],OLD_WORKER)
    def test_real_modern_consumer_has_no_legacy_B_C_adjustments(self):
        f=self.fixture;payload=json.loads(f.snapshot.read_bytes());payload['source']=f.target_source.to_mapping();payload['values']=self.base;payload['role_values']={k:v.to_mapping() for k,v in self.roles.items()}
        payload['values']={**self.base,'GUACAMOLE_ENTRYPOINT_HOST_PATH':str(f.observed)}
        f.write(f.snapshot,core.canonical_bytes(payload));f.app.material_verifier=lambda root,**kw:self.verified
        with patch.object(application,'_legacy_target_role_expectations',wraps=application._legacy_target_role_expectations) as shared:
            self.assertEqual(f.app.config_import(snapshot=f.snapshot,revision='modern-no-normalize')['status'],'IMPORTED');shared.assert_not_called()
        result=f.app.store.read_revision('modern-no-normalize');self.assertEqual(result.role_values['guacamole'].image,IMAGE_ID);self.assertEqual(result.role_values['sync-worker'].environment[CORS],OLD_WORKER)
    def set_uniform_origin(self,origin):
        value=json.dumps([origin]);self.base[CORS]=value;self.target_values[CORS]=value
        self.roles['api']=replace(self.roles['api'],environment={**self.roles['api'].environment,CORS:value})
    def test_c01_real_helper_rejects_empty_userinfo_and_bad_hostname(self):
        for origin in ('https://@approved.example.invalid','https://bad host.example.invalid'):
            self.set_uniform_origin(origin)
            with self.subTest(origin=origin),self.assertRaisesRegex(core.ReleaseError,'LEGACY_SYNC_CORS_PRECONDITION_INVALID'):self.normalized()
    def test_c01_real_public_rejects_both_without_new_revision(self):
        f=self.fixture;baseline=f.app.store.revisions/'accepted.json';before=baseline.read_bytes()
        f.app.material_verifier=lambda root,**kw:self.verified
        for index,origin in enumerate(('https://@approved.example.invalid','https://bad host.example.invalid')):
            self.set_uniform_origin(origin);payload=json.loads(f.snapshot.read_bytes());payload['values']=self.base;payload['role_values']={k:v.to_mapping() for k,v in self.roles.items()};f.write(f.snapshot,core.canonical_bytes(payload))
            revision='reject-c01-'+str(index)
            with self.subTest(origin=origin):
                with self.assertRaisesRegex(core.ReleaseError,'LEGACY_SYNC_CORS_PRECONDITION_INVALID'):f.app.config_import(snapshot=f.snapshot,revision=revision)
                self.assertFalse((f.app.store.revisions/(revision+'.json')).exists());self.assertEqual(baseline.read_bytes(),before)
    def test_c01_valid_DNS_IP_and_adjacent_origin_guards(self):
        for origin in ('https://approved.example.invalid','https://127.0.0.1:8443','https://[2001:db8::1]:8443'):
            self.set_uniform_origin(origin);result=self.normalized()
            self.assertEqual(json.loads(result['sync-worker'].environment[CORS]),[origin])
        for origin in ('https://:@approved.example.invalid','https://bad\x01host.example.invalid','https://bad\x7fhost.example.invalid','https://bad\u00a0host.example.invalid','https://bad\thost.example.invalid','https://approved.example.invalid/path','https://approved.example.invalid?query=1','https://approved.example.invalid#fragment','https://approved.example.invalid:0'):
            self.set_uniform_origin(origin)
            with self.subTest(origin=origin),self.assertRaisesRegex(core.ReleaseError,'LEGACY_SYNC_CORS_PRECONDITION_INVALID'):self.normalized()
    def test_c01_real_public_valid_origin_control(self):
        self.set_uniform_origin('https://approved.example.invalid');f=self.fixture;payload=json.loads(f.snapshot.read_bytes());payload['values']=self.base;payload['role_values']={k:v.to_mapping() for k,v in self.roles.items()};f.write(f.snapshot,core.canonical_bytes(payload))
        f.app.material_verifier=lambda root,**kw:self.verified
        self.assertEqual(f.app.config_import(snapshot=f.snapshot,revision='valid-c01')['status'],'IMPORTED')
        self.assertTrue((f.app.store.revisions/'valid-c01.json').is_file())

if __name__=='__main__':unittest.main(verbosity=2)
