"""Public config/control/owner producers and fresh consumers; external effects are synthetic."""
import importlib.util
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).parents[1]))
sys.path.insert(0,str(Path(__file__).parent))
from runtime_release import application, config, legacy
from runtime_release.core import atomic_write, canonical_bytes, sha256
from runtime_release.operations import ActionOutcome, SubprocessActionAdapter
import test_runtime_release_public_chain as public_fixture
from test_runtime_release_pve_mapping import MAPPING


class NativeDaemon:
    def __init__(self,fixture,all_roles=False):
        self.fixture=fixture
        self.root=fixture.target
        self.rows={}
        self.db_enabled=False
        self.serial=100
        self.calls=[]
        self.images={item['image']:item['image_id'] for item in json.loads((self.root/'offline-images/MANIFEST.json').read_bytes())}
        self.project=config.parse_env((self.root/'.env').read_text())['COMPOSE_PROJECT_NAME']
        self.adapter=SubprocessActionAdapter(root=self.root,project=self.project,
            control_script=self.root/'scripts/proxmox-refresh-control.sh')
        self.adapter._control=self.control
        self.adapter.up=self.up
        self.image_config={'Cmd':['synthetic-default']}
        for role in (config.RUNTIME_ROLE_NAMES if all_roles else config.PVE_HOST_MAPPING_ROLES):
            self.create(role,start=role!='proxmox-refresh-worker')
        spec=importlib.util.spec_from_file_location('original_fixture_env',self.root/'scripts/proxmox-refresh-env.py')
        self.original_env=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.original_env)

    def rendered(self):
        return self.fixture.renderer.render_json((self.root/'docker-compose.yml').read_text(),
            config.parse_env((self.root/'.env').read_text()),project_directory=str(self.root))

    def create(self,role,*,start):
        rendered=self.rendered()
        service=rendered['services'][role]
        self.serial+=1
        cid=format(self.serial,'064x')
        entrypoint,command=config.effective_container_commands(service,self.image_config)
        mounts=[]
        for value in service.get('volumes',[]):
            name=rendered['volumes'][value['source']]['name'] if value['type']=='volume' else value['source']
            mounts.append({'Type':value['type'],'Name':name,'Source':name,
                'Destination':value['target'],'RW':not value.get('read_only',False)})
        for value in service.get('secrets',[]):
            name=value['source'];target=value.get('target',name)
            if not target.startswith('/'):target='/run/secrets/'+target
            mounts.append({'Type':'bind','Source':rendered['secrets'][name]['file'],'Destination':target,'RW':False})
        ports={}
        for value in service.get('ports',[]):
            key=str(value['target'])+'/'+value.get('protocol','tcp')
            ports.setdefault(key,[]).append({'HostIp':value.get('host_ip',''),'HostPort':str(value['published'])})
        hosts=service.get('extra_hosts') or {}
        if isinstance(hosts,list):hosts=dict(value.split('=',1) if '=' in value else value.split(':',1) for value in hosts)
        labels={**service.get('labels',{}),'com.docker.compose.project':self.project,
            'com.docker.compose.service':role,'org.opencontainers.image.revision':public_fixture.SOURCE,
            'com.docker.compose.project.working_dir':str(self.root),
            'com.docker.compose.project.config_files':str(self.root/'docker-compose.yml')}
        self.rows[role]={'Id':cid,'Image':self.images[service['image']],'RestartCount':0,
            'Config':{'Image':service['image'],'Cmd':command,'Entrypoint':entrypoint,'User':service.get('user') or '',
                'Env':[k+'='+config.decode_compose_serialized_value(str(v)) for k,v in service.get('environment',{}).items()],
                'Labels':labels},
            'Mounts':mounts,'HostConfig':{'PortBindings':ports,'ExtraHosts':[k+':'+v for k,v in hosts.items()]},
            'NetworkSettings':{'Networks':{rendered['networks'][name]['name']:{
                'NetworkID':sha256(rendered['networks'][name]['name'].encode()) if start else '',
                'IPAddress':'192.0.2.5' if start else ''} for name in service.get('networks',{})}},
            'State':{'Status':'running' if start else 'created','Running':start,'Pid':20 if start else 0,
                'Paused':False,'Restarting':False,'OOMKilled':False,'ExitCode':0,
                'StartedAt':'2026-10-14T00:00:00Z' if start else '0001-01-01T00:00:00Z',
                'Health':{'Status':'healthy' if start else 'starting'}}}
        if not service.get('healthcheck') or service.get('healthcheck',{}).get('disable') is True:
            self.rows[role]['State'].pop('Health')

    def control(self,action,*,reason,**kwargs):
        self.calls.append(action)
        if action=='status':
            return ActionOutcome('PASS','STATUS_OK',fields={'RESULT':'PASS','FENCE_STATE':
                'CONFIRMED_TRUE' if self.db_enabled else 'CONFIRMED_FALSE'})
        if action=='observation':
            # Only initial imported deployment uses the declared baseline seam.
            assert not (self.fixture.app.registry_root/'config-origins').exists()
            state='RUNNING' if self.db_enabled else 'STOPPED'
            env=config.parse_env((self.root/'.env').read_text())[config.CONTROLLED_CAPABILITY_KEY]=='true'
            return ActionOutcome('PASS','OBSERVATION_OK',fields={'OBSERVATION':json.dumps({
                'env_enabled':env,'db_enabled':self.db_enabled,'worker_state':state,
                'admission':self.db_enabled,'inflight':False})})
        parent=kwargs['parent_lock'];parent.assert_valid()
        assert parent.kind=='high' and kwargs['journal_path'].is_file()
        if action=='disable':
            self.db_enabled=False
            self.rows['proxmox-refresh-worker']['State'].update(Status='exited',Running=False,Pid=0)
            # Exactly the original native producer: persistent ENV is retained.
            return ActionOutcome('PASS','DISABLE_DRAIN_CONFIRMED',fields={'RESULT':'PASS',
                'FENCE_STATE':'CONFIRMED_FALSE','DRAIN_STATE':'CONFIRMED','RESIDUAL_PRESENT':'false'})
        assert action=='enable'
        previous=self.rows['proxmox-refresh-worker']
        already_enabled=(previous['State']['Running'] is True and any(
            value==config.CONTROLLED_CAPABILITY_KEY+'=true' for value in previous['Config']['Env']))
        raw=(self.root/'.env').read_bytes()
        atomic_write(self.root/'.env',self.original_env.enabled_bytes(raw),expected=raw)
        self.db_enabled=True
        if not already_enabled:self.create('proxmox-refresh-worker',start=True)
        return ActionOutcome('PASS','ENABLE_CONFIRMED',fields={'RESULT':'PASS','FENCE_STATE':'CONFIRMED_TRUE'})

    def up(self,services,*,root,project):
        self.calls.append(('up',tuple(services)))
        assert root==self.root and project==self.project
        for role in services:self.create(role,start=True)
        return ActionOutcome('PASS','SERVICES_APPLIED')

    def run(self,reader,args,**kwargs):
        self.calls.append(list(args))
        if args[:3]==['docker','ps','-aq']:
            role=next((arg.split('=',2)[-1] for arg in args if arg.startswith('label=com.docker.compose.service=')),None)
            ident=next((arg[3:] for arg in args if arg.startswith('id=')),None)
            ids=[row['Id'] for name,row in self.rows.items() if (role is None or name==role) and (ident is None or row['Id']==ident)]
            return ('\n'.join(ids)+('\n' if ids else '')).encode()
        if args[:2]==['docker','inspect']:
            return canonical_bytes([next(row for row in self.rows.values() if row['Id']==args[2])])
        if args[:3]==['docker','image','inspect']:
            return canonical_bytes([{'Id':self.images[args[3]],'Config':self.image_config}])
        if args[:3]==['docker','network','inspect']:
            return canonical_bytes([{'Name':args[3],'Id':sha256(args[3].encode())}])
        if args[:2]==['docker','exec']:
            if args[3]=='sh':return b'synthetic_db\tsynthetic_server\n1\n'
            if 'CONFIRMED_FALSE_IDLE' in args[6]:
                return b'CONFIRMED_FALSE_IDLE' if not self.db_enabled else b'BLOCKED'
            assert 'drain_snapshot' in args[6] and 'commit()' not in args[6]
            return b'CONFIRMED_TRUE\tBLOCKED' if self.db_enabled else b'CONFIRMED_FALSE\tCONFIRMED'
        assert args[:2]==['docker','compose'] and args[-1]=='proxmox-refresh-worker' and '--no-start' in args and '--no-deps' in args
        self.create('proxmox-refresh-worker',start=False)
        return b''


@unittest.skipUnless(os.name=='posix' and os.environ.get('REMOTEOPS_TEST_COMPOSE'),'real Linux Compose and file/lock durability')
class PublicPveOriginTests(unittest.TestCase):
    def test_config_remove_control_complete_restore_reconcile_and_fresh_consumers(self):
        fixture=public_fixture.PublicProductionChainTests('test_new_material_public_configuration_and_deployment_commit')
        self.addCleanup(fixture.doCleanups);fixture.setUp()
        snapshot=json.loads(fixture.snapshot.read_bytes())
        snapshot['values']['APP_PROXMOX_API_BASE_URL']='https://'+MAPPING['hostname']+':8006/api2/json'
        rendered=fixture.renderer.render_json((fixture.target/'templates/docker-compose.yml').read_text(),snapshot['values'],project_directory=str(fixture.target))
        snapshot['role_values']={name:role.to_mapping() for name,role in config.synthetic_role_snapshots_from_compose(rendered,snapshot['values']).items()}
        fixture.snapshot.write_bytes(canonical_bytes(snapshot));fixture.deploy()
        daemon=NativeDaemon(fixture);fixture.adapter=daemon.adapter
        def fresh_native(app):
            adapter=SubprocessActionAdapter(root=daemon.root,project=daemon.project,
                control_script=daemon.root/'scripts/proxmox-refresh-control.sh',scoped_on_observer=app._observe_rc5_on)
            adapter._control=daemon.control;adapter.up=daemon.up
            daemon.adapter=adapter;fixture.adapter=adapter;app._injected_adapter=adapter
            app._init_runtime(adapter,project=daemon.project)
        fixture.runtime_binding=fresh_native
        fresh_native(fixture.app)
        # Each facade command constructs a new application and consumes real
        # config/store/owner/journal/effect/origin writers; none is substituted.
        def config_apply(revision,mapping,base):
            snapshot['pve_host_mapping']=mapping
            fixture.snapshot.write_bytes(canonical_bytes(snapshot))
            fixture.command('config','import','--snapshot',str(fixture.snapshot),'--revision',revision)
            path=fixture.root/(revision+'-plan.json')
            fixture.command('config','plan','--base-revision',base,'--target-revision',revision,
                '--fields','PVE_HOST_MAPPING','--output',str(path))
            result=fixture.command('config','apply','--plan',str(path))
            journal=json.loads((fixture.app.registry_root/'journal'/(result['operation_id']+'.json')).read_bytes())
            self.assertEqual(result['status'],'COMMITTED',json.dumps({'detail':journal.get('detail'),
                'observation':getattr(daemon.adapter,'last_observation_evidence',{}),'tail':daemon.calls[-4:]}))

        original_trusted=application._trusted_directory
        original_lexists=os.path.lexists
        def trusted_gate(path,**kwargs):
            if str(path) in {'/var/lib/remote-ops','/var/lib/remote-ops/proxmox-refresh-control'}:return path
            return original_trusted(path,**kwargs)
        def gate_exists(path):
            if str(path)=='/var/lib/remote-ops/proxmox-refresh-control/inflight.json':return False
            return original_lexists(path)
        with patch.object(legacy.LegacyRuntimeReader,'run',lambda reader,args,**kw:daemon.run(reader,args,**kw)), \
                patch('runtime_release.application.os.path.lexists',gate_exists), \
                patch('runtime_release.application._trusted_directory',side_effect=trusted_gate):
            config_apply('r2',MAPPING,'r1')
            self.assertFalse(daemon.db_enabled)
            # The original ENV helper moves false→true. Old config raw SHA
            # cannot prevent the real control-completion writer from advancing.
            fixture.command('pve','enable')
            self.assertTrue(daemon.db_enabled)
            config_apply('r3',None,'r2')
            origin=fixture.app._config_origin_path(fixture.app.store.read_revision('r3'))
            original_origin=origin.read_bytes()
            original_revision=fixture.app.store._revision_path('r3').read_bytes()
            fixture.command('pve','disable')
            self.assertEqual(json.loads((fixture.app.registry_root/'owner/current.json').read_bytes())['producer'],'control_complete')
            status=fixture.command('status')
            self.assertFalse(status['actual']['db_enabled'])
            self.assertEqual(status['actual']['worker_state'],'STOPPED')
            self.assertEqual(fixture.command('pve','restore-off')['status'],'COMMITTED')
            status=fixture.command('status');self.assertFalse(status['actual']['db_enabled'])
            fixture.command('pve','enable');self.assertTrue(daemon.db_enabled)
            self.assertTrue(fixture.command('status')['actual']['db_enabled'])
            self.assertEqual(origin.read_bytes(),original_origin)
            self.assertEqual(fixture.app.store._revision_path('r3').read_bytes(),original_revision)
            # Losing or corrupting the explicit config source fails closed.
            for key,value in (('project','unrelated'),('revision_fingerprint','0'*64),
                    ('source_commit','b'*40),('version_root','/unrelated'),
                    ('plan_sha256','0'*64),('effects_sha256','0'*64)):
                corrupt=json.loads(original_origin);corrupt[key]=value
                raw=canonical_bytes(corrupt)
                atomic_write(origin,raw,expected=original_origin)
                self.assertIsNone(fixture.command('status')['actual']['db_enabled'],key)
                if key=='project':
                    calls=daemon.calls.count('disable')
                    fixture.command('pve','disable',expect=1)
                    self.assertEqual(daemon.calls.count('disable'),calls)
                atomic_write(origin,original_origin,expected=raw)
            os.rename(origin,origin.with_suffix('.saved'))
            self.assertIsNone(fixture.command('status')['actual']['db_enabled'])
            os.rename(origin.with_suffix('.saved'),origin)
            self.assertTrue(fixture.command('status')['actual']['db_enabled'])
            owner_path=fixture.app.registry_root/'owner/current.json'
            owned=owner_path.read_bytes();corrupt=json.loads(owned);corrupt['producer']='arbitrary'
            atomic_write(owner_path,canonical_bytes(corrupt),expected=owned)
            self.assertIsNone(fixture.command('status')['actual']['db_enabled'])
            atomic_write(owner_path,owned,expected=canonical_bytes(corrupt))
            # Reconcile uses the same normal config-completion origin writer.
            snapshot['values']['APP_LOG_LEVEL']='debug'
            snapshot['pve_host_mapping']=None
            fixture.snapshot.write_bytes(canonical_bytes(snapshot))
            fixture.command('config','import','--snapshot',str(fixture.snapshot),'--revision','r4')
            reconciled=fixture.command('config','reconcile','--action-choice','restore','--fields','APP_LOG_LEVEL','--target-revision','r4')
            self.assertEqual(fixture.command('config','apply','--plan',reconciled['output_path'])['status'],'COMMITTED')
            current=fixture.app.store.current()
            self.assertTrue(current.revision.startswith('reconcile-'))
            self.assertTrue(fixture.app._config_origin_path(fixture.app.store.read_revision(current.revision)).exists())
            fixture.command('pve','disable')
            self.assertFalse(fixture.command('status')['actual']['db_enabled'])
            fixture.command('pve','enable')
            self.assertTrue(fixture.command('status')['actual']['db_enabled'])


if __name__=='__main__':unittest.main()
