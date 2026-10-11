"""Frozen Guac static-script basis: actual public consumer and strict fake files."""
import copy,json,os,sys,tempfile,unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
sys.path[:0]=[str(Path(__file__).parents[1]),str(Path(__file__).parent)]
from runtime_release import application,config,core,material
from runtime_release.layout import resolve_layout
import test_runtime_release_application as application_tests
from test_runtime_release_config import actual_values,role_snapshots

FIELD='GUACAMOLE_ENTRYPOINT_HOST_PATH'
TARGET='/run/remote-ops/guacamole-entrypoint.sh'
JAR_TARGET='/etc/guacamole/extensions/remote-ops-guacamole.jar'
SCRIPT=b'#!/bin/sh\n# synthetic immutable script, never executed\n'

class GuacProjectionTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup);self.root=Path(temporary.name).resolve()
        base,self.target=application_tests.RuntimeApplicationTests()._fixture(self.root);self.registry=base/'synthetic'
        self.package=self.root/'old';self.runtime=self.package/'deploy/p2-003';self.scripts=self.runtime/'scripts';self.scripts.mkdir(parents=True)
        self.approved=self.root/'approved.sh';self.observed=self.root/'observed.sh';self.original=self.scripts/'guacamole-entrypoint.sh';self.new=self.target/'scripts/guacamole-entrypoint.sh'
        for path in (self.approved,self.observed,self.original,self.new):self.write(path,SCRIPT)
        self.oldjar=self.package/'extensions/remote-ops-guacamole.jar';self.newjar=self.target/'extensions/remote-ops-guacamole.jar'
        self.write(self.oldjar,b'synthetic old JAR');self.write(self.newjar,b'synthetic new JAR')
        static={'SOURCE-COMMIT.txt':(application.LEGACY_SOURCE_COMMIT+'\n').encode(),'deploy/p2-003/docker-compose.yml':b'services: {}\n'}
        for name in ('proxmox-refresh-control.sh','proxmox-refresh-env.py','runtime-env.sh'):
            static['deploy/p2-003/scripts/'+name]=b'# synthetic never executed\n'
        static['deploy/p2-003/scripts/guacamole-entrypoint.sh']=SCRIPT
        for name,data in static.items():self.write(self.package/name,data)
        self.write(self.package/'MANIFEST-SHA256.txt',''.join(core.sha256(data)+'  '+name+'\n' for name,data in sorted(static.items())).encode())
        self.write(self.runtime/'.env',b'COMPOSE_PROJECT_NAME=synthetic\nAPP_PROXMOX_BACKGROUND_REFRESH_ENABLED=true\n')
        self.layout=resolve_layout(self.runtime,allow_legacy=True,expected_source=application.LEGACY_SOURCE_COMMIT)
        self.values=actual_values();self.values[FIELD]=str(self.approved);self.values['GUACAMOLE_EXTENSION_JAR_HOST_PATH']=str(self.oldjar)
        self.values['FE012_21_IMAGE_REVISION']=application.LEGACY_SOURCE_COMMIT
        self.values['APP_CORS_ORIGINS']='["https://synthetic.example.invalid"]'
        self.roles=role_snapshots(actual=True)
        for role in self.roles:
            key='API_IMAGE' if role in {'api','sync-worker','revoke-worker','proxmox-refresh-worker'} else 'GATEWAY_IMAGE' if role in {'gateway','gateway-worker'} else 'FRONTEND_IMAGE' if role=='frontend' else None
            self.roles[role]=replace(self.roles[role],image=self.values[key] if key else 'synthetic/db:fixed')
        self.roles['guacamole']=replace(self.roles['guacamole'],image='guacamole/guacamole:1.6.0',volumes=(config.VolumeReference(str(self.observed),TARGET,True,'bind'),config.VolumeReference(str(self.oldjar),JAR_TARGET,True,'bind')),bind_refs=())
        for role in ('api','sync-worker'):
            self.roles[role]=replace(self.roles[role],environment={**self.roles[role].environment,'APP_CORS_ORIGINS':self.values['APP_CORS_ORIGINS']})
        source=config.SourceIdentity(str(self.package),application.LEGACY_SOURCE_COMMIT,core.sha256((self.package/'MANIFEST-SHA256.txt').read_bytes()))
        draft=config.import_actual(self.values,environment='synthetic',source=source,role_values=self.roles)
        self.baseline=config.ConfigRevision.from_draft('accepted',draft)
        self.snapshot=self.root/'snapshot.json';self.write(self.snapshot,core.canonical_bytes({'environment':'synthetic','source':source.to_mapping(),'values':self.values,'role_values':{k:v.to_mapping() for k,v in self.roles.items()}}))
        version=json.loads((self.target/'VERSION.json').read_bytes());version.update(image_tag='synthetic-next',jar={'path':'extensions/remote-ops-guacamole.jar','sha256':core.sha256(self.newjar.read_bytes())})
        image_archive=self.target/'offline-images/guac-image.tar';self.write(image_archive,b'synthetic fixed official archive')
        image_manifest=self.target/'offline-images/MANIFEST.json';self.write(image_manifest,core.canonical_bytes([{'image':'guacamole/guacamole:1.6.0','image_id':'sha256:'+'6'*64,'source_commit':'a'*40,'archive':image_archive.name,'sha256':core.sha256(image_archive.read_bytes())}]))
        version['image_manifest']={'path':'offline-images/MANIFEST.json','sha256':core.sha256(image_manifest.read_bytes()),'count':8}
        self.write(self.target/'VERSION.json',core.canonical_bytes(version))
        material_files=[self.target/'SOURCE-COMMIT.txt',self.target/'VERSION.json',self.target/'scripts/marker.txt',self.target/'templates/docker-compose.yml',self.new,self.newjar,image_manifest,image_archive]
        self.write(self.target/'MANIFEST-SHA256.txt',''.join(core.sha256(p.read_bytes())+'  '+p.relative_to(self.target).as_posix()+'\n' for p in sorted(material_files)).encode())
        self.target_source=config.SourceIdentity(str(self.target),'a'*40)
        self.target_values={**self.values,**application.RuntimeApplication._material_config_fields(None,version,self.target)}
        if os.name!='posix':
            patched=patch('runtime_release.core.fsync_directory',lambda path:None);patched.start();self.addCleanup(patched.stop)
        store=config.CurrentConfigStore(self.registry,environment='synthetic');store.bootstrap(self.baseline)
        self.write(self.registry/'legacy-acceptance.json',core.canonical_bytes({'status':'ACCEPTED','source_commit':application.LEGACY_SOURCE_COMMIT,'version_root':str(self.package),'manifest_sha256':source.material_digest}))
        self.write(self.registry/'journal/11111111-1111-1111-1111-111111111111.json',core.canonical_bytes({'kind':'legacy-register','status':'COMMITTED'}))
        def verified_prefix(root,**kwargs):
            result=application_tests._layout_result(root,**kwargs)
            return material.ReleaseResult('MATERIAL_READY',result.root,result.layout,result.version_record,result.layout.manifest)
        self.app=application.RuntimeApplication(base,'synthetic',self.target,material_verifier=verified_prefix)
        # Existing material-prefix seam verifies real synthetic layout manifest;
        # the affected import/projection/baseline/legacy gates execute normally.
        self.app._complete_material_required=True
    def write(self,path,data):path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(data);path.chmod(0o600)
    def basis(self):
        return application._legacy_guac_projection_base_values(actual_roles=self.roles,base_values=self.values,legacy_layout=self.layout,target_root=self.target)
    def project(self,basis):
        return config.project_generated_material_role_expectations(self.roles,base_values=basis,target_values=self.target_values,base_source=replace(self.baseline.source,version_root=str(self.runtime)),target_source=self.target_source)
    def test_reproduction_and_shared_basis_only_rebinds_fixed_slot(self):
        with self.assertRaisesRegex(core.ReleaseError,'CONFIG_ROLE_REFERENCE_UNEXPRESSED'):self.project(self.values)
        before=copy.deepcopy(self.values);facts=copy.deepcopy(self.roles)
        self.assertNotEqual(self.approved.stat().st_ino,self.observed.stat().st_ino)
        basis=self.basis();self.assertEqual(basis[FIELD],str(self.observed));self.assertEqual(self.values,before);self.assertEqual(self.roles,facts)
        projected=self.project(basis)
        self.assertEqual(projected['guacamole'].volumes[0].source,str(self.new));self.assertEqual(projected['guacamole'].volumes[1].source,str(self.newjar))
        self.assertNotEqual(self.oldjar.read_bytes(),self.newjar.read_bytes())
        self.assertEqual(projected['api'].volumes,self.roles['api'].volumes)
    def test_real_public_config_import_legacy_uses_shared_helper_and_preserves_baseline(self):
        baseline_path=self.app.store.revisions/'accepted.json';baseline_bytes=baseline_path.read_bytes();snapshot_bytes=self.snapshot.read_bytes();before=copy.deepcopy(self.roles)
        helper=getattr(application,'_legacy_guac_projection_base_values',None)
        with patch.object(application,'_legacy_guac_projection_base_values',wraps=helper) as shared:
            result=self.app.config_import(snapshot=self.snapshot,revision='projected');self.assertEqual(result['status'],'IMPORTED');self.assertEqual(shared.call_count,1)
        projected=self.app.store.read_revision('projected')
        self.assertEqual(projected.values[FIELD],str(self.new));self.assertEqual(projected.role_values['guacamole'].volumes[0].source,str(self.new))
        self.assertEqual(projected.role_values['guacamole'].volumes[1].source,str(self.newjar))
        self.assertEqual(baseline_path.read_bytes(),baseline_bytes);self.assertEqual(self.snapshot.read_bytes(),snapshot_bytes);self.assertEqual(self.roles,before)
    def test_four_script_content_mismatch_rejected(self):
        for path in (self.observed,self.approved,self.original,self.new):
            self.write(path,b'different')
            with self.subTest(side=path.name),self.assertRaisesRegex(core.ReleaseError,'LEGACY_GUAC_ENTRYPOINT_DRIFT'):self.basis()
            self.write(path,SCRIPT)
    def test_bind_slot_and_cross_slot_ambiguity_rejected(self):
        guac=self.roles['guacamole'];slot=guac.volumes[0]
        for volumes in (guac.volumes[1:],(slot,slot,*guac.volumes[1:]),(replace(slot,read_only=False),*guac.volumes[1:]),(replace(slot,type='volume'),*guac.volumes[1:]),(replace(slot,target='/wrong'),*guac.volumes[1:])):
            self.roles['guacamole']=replace(guac,volumes=volumes)
            with self.subTest(volumes=volumes),self.assertRaises(core.ReleaseError):self.basis()
        self.roles['guacamole']=replace(guac,volumes=(*guac.volumes,replace(slot,target='/other')))
        with self.assertRaisesRegex(core.ReleaseError,'LEGACY_GUAC_ENTRYPOINT_AMBIGUOUS'):self.basis()
        self.roles['guacamole']=guac;api=self.roles['api'];self.roles['api']=replace(api,volumes=(*api.volumes,replace(slot,target='/other')))
        with self.assertRaisesRegex(core.ReleaseError,'LEGACY_GUAC_ENTRYPOINT_AMBIGUOUS'):self.basis()
    def test_missing_approved_value_and_wrong_original_source_rejected(self):
        del self.values[FIELD]
        with self.assertRaises(core.ReleaseError):self.basis()
        self.values[FIELD]=str(self.approved);self.layout=replace(self.layout,source_commit='b'*40)
        with self.assertRaisesRegex(core.ReleaseError,'LEGACY_SOURCE_UNACCEPTED'):self.basis()
    def test_normal_same_path_scenario_and_generic_gate_remain(self):
        self.values[FIELD]=str(self.observed);basis=self.basis();self.assertEqual(basis,self.values)
        self.roles['guacamole']=replace(self.roles['guacamole'],volumes=self.roles['guacamole'].volumes[:1])
        with self.assertRaisesRegex(core.ReleaseError,'CONFIG_ROLE_REFERENCE_UNEXPRESSED'):self.project(basis)
    def test_read_drift_and_expected_fd_binding(self):
        original=application.read_ordinary;seen=[]
        def change(path,**kw):
            self.assertIsNotNone(kw.get('expected_identity'));seen.append(path);data=original(path,**kw)
            if path==self.new:self.write(self.observed,SCRIPT+b'# drift\n')
            return data
        with patch.object(application,'read_ordinary',side_effect=change),self.assertRaises(core.ReleaseError):self.basis()
        self.assertIn(self.observed,seen)
    def test_replaced_content_fd_is_rejected_before_any_read(self):
        original=application.read_ordinary;opened=core.os.fdopen
        def swap(path,**kw):
            if path==self.observed:
                replacement=self.root/'replacement.sh';self.write(replacement,SCRIPT);replacement.replace(path)
            return original(path,**kw)
        with patch.object(application,'read_ordinary',side_effect=swap),patch.object(core.os,'fdopen',wraps=opened) as content:
            with self.assertRaisesRegex(core.ReleaseError,'INPUT_CHANGED'):self.basis()
            content.assert_not_called()
    def test_real_public_consumer_rejects_different_actual_script_without_publication(self):
        self.write(self.observed,b'wrong actual bytes')
        with self.assertRaisesRegex(core.ReleaseError,'LEGACY_GUAC_ENTRYPOINT_DRIFT'):self.app.config_import(snapshot=self.snapshot,revision='rejected')
        self.assertFalse((self.app.store.revisions/'rejected.json').exists())
    @unittest.skipUnless(os.name=='posix','strict POSIX trust and symlink metadata require Linux')
    def test_each_script_untrusted_parent_link_owner_or_file_mode_rejected(self):
        for path in (self.observed,self.approved,self.original,self.new):
            path.chmod(0o620)
            with self.subTest(side=path.name),self.assertRaises(core.ReleaseError):self.basis()
            path.chmod(0o600)
        other=self.root/'other';self.write(other,SCRIPT);self.observed.unlink();self.observed.symlink_to(other)
        with self.assertRaises(core.ReleaseError):self.basis()
        self.observed.unlink();self.write(self.observed,SCRIPT);os.link(self.observed,self.root/'hardlink')
        with self.assertRaises(core.ReleaseError):self.basis()
        (self.root/'hardlink').unlink();os.chown(self.observed,1234,1234)
        with self.assertRaises(core.ReleaseError):self.basis()
        os.chown(self.observed,0,0);self.target.chmod(0o770)
        with self.assertRaises(core.ReleaseError):self.basis()
        self.target.chmod(0o700)
    def test_original_acceptance_gate_and_modern_branch_do_not_gain_fallback(self):
        self.write(self.registry/'legacy-acceptance.json',core.canonical_bytes({'status':'PENDING'}))
        with self.assertRaisesRegex(core.ReleaseError,'LEGACY_SOURCE_UNACCEPTED'):self.app.config_import(snapshot=self.snapshot,revision='not-accepted')
        modern=replace(self.baseline.source,source_commit='c'*40)
        payload=json.loads(self.snapshot.read_bytes());payload['source']=modern.to_mapping();self.write(self.snapshot,core.canonical_bytes(payload))
        with patch.object(self.app,'_assert_accepted_baseline_source'),self.assertRaisesRegex(core.ReleaseError,'CONFIG_ROLE_REFERENCE_UNEXPRESSED'):self.app.config_import(snapshot=self.snapshot,revision='modern-unmatched')
    def test_real_modern_public_import_keeps_normal_exact_matching(self):
        payload=json.loads(self.snapshot.read_bytes());payload['source']=self.target_source.to_mapping();payload['values'][FIELD]=str(self.observed)
        self.write(self.snapshot,core.canonical_bytes(payload))
        with patch.object(application,'_legacy_guac_projection_base_values',wraps=application._legacy_guac_projection_base_values) as helper:
            self.assertEqual(self.app.config_import(snapshot=self.snapshot,revision='modern-matched')['status'],'IMPORTED');helper.assert_not_called()
        self.assertEqual(self.app.store.read_revision('modern-matched').role_values['guacamole'].volumes[0].source,str(self.new))

if __name__=='__main__':unittest.main(verbosity=2)
