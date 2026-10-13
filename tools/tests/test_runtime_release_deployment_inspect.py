"""Native inspect structure; material/renderer/H/daemon are synthetic seams."""
import copy,json,sys,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).parents[1]))
from runtime_release.operations import SubprocessActionAdapter,OperationPlan
from runtime_release.config import RUNTIME_ROLE_NAMES
from runtime_release.core import canonical_bytes

class DeploymentInspectTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        (self.root/'offline-images').mkdir();(self.root/'.env').write_text('SYNTHETIC=1\n');(self.root/'docker-compose.yml').write_text('synthetic\n')
        self.services={};self.rows={};self.images={};self.calls=[];self.override=None;self.role_ids={}
        for index,role in enumerate(RUNTIME_ROLE_NAMES,1):
            iid='sha256:'+f'{index:064x}';cid=f'{index:064x}';tag='synthetic/'+role;health=role in ('frontend','api','gateway')
            self.services[role]={'image':tag,**({'healthcheck':{'test':['synthetic']}} if health else {})}
            self.rows[cid]={'Id':cid,'Image':iid,'State':{'Status':'running',**({'Health':{'Status':'healthy'}} if health else {})},'Config':{'Labels':{'com.docker.compose.project':'synthetic','com.docker.compose.service':role},'Entrypoint':['entry'],'Cmd':['run']}}
            self.role_ids[role]=cid
            self.images[tag]={'Id':iid,'Config':{'Entrypoint':['entry'],'Cmd':['run']}}
        (self.root/'offline-images/MANIFEST.json').write_bytes(canonical_bytes([{'image':tag,'image_id':row['Id']} for tag,row in self.images.items()]))
        self.plan=OperationPlan('synthetic','deploy','synthetic','synthetic','revision',version_root=str(self.root),source_commit='a'*40)
        self.adapter=SubprocessActionAdapter(root=self.root,project='synthetic',control_script=self.root/'scripts/control')
        self.renderer=SimpleNamespace(render_json=lambda *args,**kw:{'services':self.services,'volumes':{}})

    def reply(self,argv,**kwargs):
        self.calls.append(argv)
        if self.override:
            value=self.override(argv)
            if value is not None:return value
        def result(data='',rc=0):return SimpleNamespace(returncode=rc,stdout=data,stderr='private synthetic error' if rc else '')
        if argv[0].endswith('fe012-21-contract-preflight.sh'):
            role=kwargs['env']['FE012_21_HOST_ROLE'];return result(('FE012_21_PREFLIGHT=PASS MODE=SERVICE SCOPE=HOST_SCHEMA ROLE='+role+'\n').encode())
        if argv[1:3]==['image','inspect']:
            tag=argv[-1]
            if '--format' in argv:return result(self.images[tag]['Id']+'\n')
            return result(json.dumps([self.images[tag]]))
        if argv[1]=='ps':
            role=next(x.split('=',2)[2] for x in argv if x.startswith('label=com.docker.compose.service='));return result(self.role_ids[role]+'\n')
        if argv[1]=='inspect':
            self.assertNotIn('--format',argv);return result(json.dumps([self.rows[argv[2]]]))
        raise AssertionError(argv)

    def validate(self):
        with patch('runtime_release.material.verify_release',lambda *args,**kw:None),patch('runtime_release.config.parse_env',lambda *args,**kw:{}),patch('runtime_release.config.SubprocessComposeRenderer',lambda *args,**kw:self.renderer),patch('runtime_release.config.validate_rendered_runtime_secrets',lambda value:None),patch('runtime_release.operations.subprocess.run',self.reply):
            return self.adapter.validate_deployment(self.plan,'after')

    def test_health_present_or_absent_native_structure_passes_once_per_CID(self):
        result=self.validate();self.assertEqual(result.status,'PASS');self.assertEqual(result.code,'DEPLOYMENT_VERIFIED')
        self.assertNotIn('Health',next(row for row in self.rows.values() if row['Config']['Labels']['com.docker.compose.service']=='sync-worker')['State'])
        inspected=[argv[2] for argv in self.calls if argv[1:2]==['inspect']]
        self.assertEqual(len(inspected),len(RUNTIME_ROLE_NAMES)-1);self.assertEqual(len(inspected),len(set(inspected)))

    def test_nonzero_empty_bad_multiple_or_wrong_structure_rejected(self):
        for body,rc in [('\n',1),('',0),('not-json',0),('[]',0),('[{},{}]',0),('{}',0),('[null]',0),('[{"State":null}]',0)]:
            with self.subTest(body=body,rc=rc):
                self.override=lambda argv,b=body,c=rc:SimpleNamespace(returncode=c,stdout=b,stderr='synthetic') if argv[1]=='inspect' else None
                self.assertEqual(self.validate().status,'UNKNOWN')

    def test_existing_identity_health_and_commands_remain_strict(self):
        cid=next(cid for cid,row in self.rows.items() if row['Config']['Labels']['com.docker.compose.service']=='api')
        for name,mutate in [('CID',lambda r:r.update(Id='f'*64)),('image',lambda r:r.update(Image='sha256:'+'f'*64)),('role',lambda r:r['Config']['Labels'].update({'com.docker.compose.service':'wrong'})),('project',lambda r:r['Config']['Labels'].update({'com.docker.compose.project':'wrong'})),('state',lambda r:r['State'].update(Status='exited')),('health',lambda r:r['State']['Health'].update(Status='unhealthy')),('missing_required_health',lambda r:r['State'].pop('Health')),('bad_optional_health',lambda r:r['State'].update(Health='wrong')),('command',lambda r:r['Config'].update(Cmd=['wrong']))]:
            with self.subTest(name=name):
                original=copy.deepcopy(self.rows[cid]);mutate(self.rows[cid]);self.assertEqual(self.validate().status,'UNKNOWN');self.rows[cid]=original

    def test_image_inspect_nonzero_or_malformed_rejected_before_consumption(self):
        for body,rc in [('\n',1),('',0),('{}',0),('[{},{}]',0),('[null]',0),('[{"Id":"wrong","Config":{}}]',0)]:
            with self.subTest(body=body,rc=rc):
                self.override=lambda argv,b=body,c=rc:SimpleNamespace(returncode=c,stdout=b,stderr='synthetic') if argv[1:3]==['image','inspect'] and '--format' not in argv else None
                self.assertEqual(self.validate().status,'UNKNOWN')

if __name__=='__main__':unittest.main()
