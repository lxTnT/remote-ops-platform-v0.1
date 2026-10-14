"""Official writer provenance via real material/service/confirmation consumers."""
import copy,json,sys,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0,str(Path(__file__).parents[1]))
from runtime_release import legacy
from runtime_release.core import canonical_bytes,ReleaseError
from runtime_release.operations import OperationPlan

class OfficialWriterTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name);self.rows={};self.images={};self.services={};self.manifest=[];self.calls=[]
        for index,role in enumerate(legacy.WRITERS,1):
            official=role=='guacamole';tag='official/guacamole:fixed' if official else 'synthetic/'+role+':fixed';iid='sha256:'+f'{index:064x}';labels={'com.docker.compose.project':'synthetic','com.docker.compose.service':role,'com.docker.compose.project.working_dir':str(self.root),'com.docker.compose.project.config_files':str(self.root/'docker-compose.yml')}
            if not official:labels['org.opencontainers.image.revision']='a'*40
            config={'Image':tag,'Env':['SYNTHETIC=1'],'Entrypoint':['entry'],'Cmd':['run'],'User':'0','Labels':labels}
            self.rows[role]={'Id':f'{index:064x}','Image':iid,'Config':config,'Mounts':[],'HostConfig':{'PortBindings':{}},'NetworkSettings':{'Networks':{}},'State':{'Status':'created','Running':False,'Pid':0,'Paused':False,'Restarting':False,'OOMKilled':False,'ExitCode':0}}
            image={'Id':iid,'Config':{'Env':['SYNTHETIC=1'],'Entrypoint':['entry'],'Cmd':['run'],'User':'0','Labels':{} if official else {'org.opencontainers.image.revision':'a'*40}}};self.images[tag]=self.images[iid]=image;self.services[role]={'image':tag,'networks':{}}
            self.manifest.append({'image':tag,'image_id':iid,'source_commit':'a'*40,'build_mode':'official' if official else 'offline-rebase'})
        (self.root/'offline-images').mkdir();self.persist_manifest()
        self.ext=legacy.MigrationRuntime.__new__(legacy.MigrationRuntime);self.ext.root=self.root;self.ext.plan=OperationPlan('synthetic-child','deploy','synthetic','synthetic','revision',version_root=str(self.root),source_commit='a'*40);self.ext.current_views={};self.ext.reader=SimpleNamespace(run=self.read);self.ext.rendered=lambda:{'services':self.services,'networks':{},'volumes':{},'secrets':{}}
        self.intent={'objects':{r:{'id':'f'*64} for r in legacy.WRITERS},'version_root':str(self.root),'source_commit':'a'*40}

    def persist_manifest(self):(self.root/'offline-images/MANIFEST.json').write_bytes(canonical_bytes(self.manifest))

    def read(self,argv,**kwargs):
        self.calls.append(argv)
        if argv[:2]==['docker','ps']:
            role=next(x.split('=',2)[2] for x in argv if x.startswith('label=com.docker.compose.service='));return (self.rows[role]['Id']+'\n').encode()
        if argv[:2]==['docker','inspect']:
            return canonical_bytes([next(row for row in self.rows.values() if row['Id']==argv[2])])
        if argv[:3]==['docker','image','inspect']:return canonical_bytes([self.images[argv[3]]])
        if argv[:3]==['docker','network','inspect']:return canonical_bytes([{'Name':argv[3],'Id':'f'*64}])
        raise AssertionError('fixture must never run an action: '+str(argv))

    def test_official_null_or_upstream_OCI_confirm_and_receipt_readback(self):
        for source in (None,'upstream-real-source'):
            with self.subTest(source=source):
                for labels in (self.rows['guacamole']['Config']['Labels'],self.images[self.services['guacamole']['image']]['Config']['Labels']):
                    if source is None:labels.pop('org.opencontainers.image.revision',None)
                    else:labels['org.opencontainers.image.revision']=source
                receipt=self.ext.confirm_replaced_writers(self.intent);self.assertTrue(receipt['replaced']);self.assertEqual(receipt['objects']['guacamole']['source_commit'],source);self.assertEqual(receipt['source_commit'],'a'*40)
                self.ext.assert_replaced_writers(receipt)
                for row in self.rows.values():row['State'].update(Status='running',Running=True,Pid=100)
                running=self.ext.confirm_writers({});self.assertEqual(running['guacamole']['source_commit'],source)
                for row in self.rows.values():row['State'].update(Status='created',Running=False,Pid=0)
        self.assertFalse(any(argv[:2] in (['docker','compose'],['docker','stop']) for argv in self.calls))

    def test_wrong_material_image_OCI_root_config_network_mount_and_custom_source_reject(self):
        mutations=[('material_source',lambda:self.manifest[-1].update(source_commit='b'*40)),('material_mode',lambda:self.manifest[-1].update(build_mode='offline-rebase')),('image',lambda:self.manifest[-1].update(image_id='sha256:'+'f'*64)),('official_container_OCI',lambda:self.rows['guacamole']['Config']['Labels'].update({'org.opencontainers.image.revision':'forged'})),('creation_root',lambda:self.rows['guacamole']['Config']['Labels'].update({'com.docker.compose.project.working_dir':'/wrong'})),('command',lambda:self.rows['guacamole']['Config'].update(Cmd=['wrong'])),('network',lambda:self.rows['guacamole']['NetworkSettings'].update(Networks={'wrong':{'NetworkID':'f'*64}})),('mount',lambda:self.rows['guacamole']['Mounts'].append({'Type':'bind','Source':'/bad','Destination':'/bad','RW':False})),('custom_source',lambda:self.rows['api']['Config']['Labels'].pop('org.opencontainers.image.revision'))]
        for name,mutate in mutations:
            with self.subTest(name=name):
                self.setUp();mutate();self.persist_manifest();self.assertIsNone(self.ext.confirm_replaced_writers(self.intent))

    def test_unknown_native_pass_replacement_is_confirm_only(self):
        effect={'state':'UNKNOWN','intent':copy.deepcopy(self.intent),'returned':{'status':'PASS','code':'SUPERSESSION_WRITERS_REPLACED','fields':{}},'issued_at':'historical','returned_at':'historical-end'}
        context={'supersession_effects':{'supersession-replace-writers':effect}}
        original=copy.deepcopy(effect)
        runner=legacy.SupersessionMigration(SimpleNamespace(_write_journal=lambda value:None),{}, {})
        def forbidden():raise AssertionError('replacement replayed')
        receipt=runner._effect(context,SimpleNamespace(assert_valid=lambda:None),'supersession-replace-writers',self.intent,forbidden,self.ext.confirm_replaced_writers)
        self.assertEqual(effect['state'],'CONFIRMED');self.assertIsNone(receipt['objects']['guacamole']['source_commit']);self.ext.assert_replaced_writers(receipt)
        for key in ('intent','returned','issued_at','returned_at'):self.assertEqual(effect[key],original[key])

if __name__=='__main__':unittest.main()
