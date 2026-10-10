"""Synthetic Docker/mysql process replies for the real public worker stage."""
import json
from pathlib import Path
from runtime_release import legacy
from runtime_release.config import parse_env
from runtime_release.operations import SubprocessActionAdapter
from runtime_release.core import canonical_bytes, sha256, ReleaseError


class WorkerDaemon:
    def __init__(self, parent, old_rendered):
        self.parent=parent
        self.calls=[]
        self.rows={}
        self.old_cid='7'*64
        self.next_cid='9'*64
        self.networks={item['name']:sha256(item['name'].encode()) for item in old_rendered['networks'].values()}
        service=old_rendered['services']['proxmox-refresh-worker']
        self.rows[self.old_cid]=self.row(service,old_rendered,self.old_cid,
            str(parent.old),legacy.LEGACY_SOURCE,'sha256:'+'6'*64,created=False,running=True)

    def row(self, service, rendered, cid, root, source, image_id, *, created, running=False):
        mounts=[]
        for item in service.get('volumes',[]):
            name=rendered['volumes'][item['source']]['name'] if item['type']=='volume' else item['source']
            mounts.append({'Type':item['type'],'Name':name,'Source':name,'Destination':item['target'],'RW':not item.get('read_only',False)})
        for item in service.get('secrets',[]):
            name=item['source'] if isinstance(item,dict) else item
            target=item.get('target',name) if isinstance(item,dict) else name
            if not target.startswith('/'):target='/run/secrets/'+target
            mounts.append({'Type':'bind','Source':rendered['secrets'][name]['file'],
                           'Destination':target,'RW':False})
        from runtime_release.config import decode_compose_serialized_value
        return {'Id':cid,'Image':image_id,'RestartCount':0,'Config':{
            'Image':service['image'],'Cmd':service.get('command'),'Entrypoint':None,
            'User':service.get('user') or '',
            'Env':[name+'='+decode_compose_serialized_value(str(value)) for name,value in service.get('environment',{}).items()],
            'Labels':{'com.docker.compose.project':self.parent.sample['values']['COMPOSE_PROJECT_NAME'],
                'com.docker.compose.service':'proxmox-refresh-worker','org.opencontainers.image.revision':source,
                'com.docker.compose.project.working_dir':root,
                'com.docker.compose.project.config_files':root+'/docker-compose.yml'}},
            'State':{'Status':'created' if created else 'running' if running else 'exited',
                'Running':running,'Pid':12 if running else 0,'Paused':False,'Restarting':False,
                'StartedAt':'0001-01-01T00:00:00Z' if created else '2026-10-10T00:00:00Z',
                'ExitCode':137 if not created and not running else 0,'Health':{'Status':'healthy' if running else ''}},
            'HostConfig':{'PortBindings':{}},'Mounts':mounts,
            'NetworkSettings':{'Networks':{rendered['networks'][name]['name']:{
                'NetworkID':'' if created else self.networks[rendered['networks'][name]['name']],
                'IPAddress':'' if created else '192.0.2.30'} for name in service['networks']}}}

    def stopped(self):
        if self.old_cid in self.rows:
            self.rows[self.old_cid]['State'].update(Status='exited',Running=False,Pid=0,ExitCode=137)
            for network in self.rows[self.old_cid]['NetworkSettings']['Networks'].values():
                network.update(NetworkID='',IPAddress='',Gateway='',EndpointID='')

    def runtime(self, plan):
        parent=self.parent
        adapter=SubprocessActionAdapter(root=parent.target,project=plan.project,
            control_script=parent.target/'scripts/proxmox-refresh-control.sh',
            host_path=parent.payload['host_runtime']['path'])
        runtime=legacy.MigrationRuntime(adapter,plan,parent.registry/'synthetic')
        runtime.reader=self
        runtime._rendered=parent.renderer.render_json((parent.target/'docker-compose.yml').read_text(),
            parse_env((parent.target/'.env').read_text()),project_directory=str(parent.target))
        # Other DB/daemon objects remain the declared external snapshot seam.
        # Worker sampling, source/config/mount/network/lock/SQL args stay real.
        def assert_data(receipt):
            if parent.data_changed:raise ReleaseError('LEGACY_DATA_IDENTITY_CHANGED')
        runtime.assert_data=assert_data
        self.current_runtime=runtime
        return runtime

    def run(self, argv, *, timeout=30, env=None):
        self.calls.append(list(argv))
        if argv[:3]==['docker','ps','-aq']:
            filter_id=next((value[3:] for value in argv if value.startswith('id=')),None)
            ids=[value for value in self.rows if filter_id is None or value==filter_id]
            return ('\n'.join(ids)+ ('\n' if ids else '')).encode()
        if argv[:2]==['docker','inspect']:
            if argv[2] not in self.rows:raise ReleaseError('TEST_OBJECT_ABSENT')
            return canonical_bytes([self.rows[argv[2]]])
        if argv[:3]==['docker','image','inspect']:
            record=next(item for item in json.loads((self.parent.target/'offline-images/MANIFEST.json').read_bytes())
                        if item['image']==argv[3])
            return canonical_bytes([{'Id':record['image_id'],'Config':{'Env':[],'Cmd':None,'Entrypoint':None,'User':''}}])
        if argv[:3]==['docker','network','inspect']:
            return canonical_bytes([{'Id':self.networks[argv[3]],'Name':argv[3]}])
        if argv[:2]==['docker','exec']:
            if self.parent.new_adapter.db_enabled or self.parent.old_adapter.db_enabled:
                return b'1\t0\t1\t1\t1\n'
            return b'0\t0\t1\t1\t1\n'
        if argv[:2]==['docker','compose']:
            required=('up','--no-start','--force-recreate','--no-deps','--no-build','--pull','never')
            if any(value not in argv for value in required) or argv[-1]!='proxmox-refresh-worker':
                raise ReleaseError('TEST_UNBOUNDED_WORKER_COMMAND')
            if self.parent.hold=='worker-not-issued':raise ReleaseError('TEST_DAEMON_RESULT_UNKNOWN')
            self.rows.clear()
            runtime=self.current_runtime
            service=runtime.rendered()['services']['proxmox-refresh-worker']
            image=next(item['image_id'] for item in json.loads((self.parent.target/'offline-images/MANIFEST.json').read_bytes())
                       if item['image']==service['image'])
            self.rows[self.next_cid]=self.row(service,runtime.rendered(),self.next_cid,str(self.parent.target),
                runtime.plan.source_commit,image,created=True)
            if self.parent.hold=='stage-worker':raise ReleaseError('TEST_DAEMON_RESULT_UNKNOWN')
            return b''
        raise ReleaseError('TEST_UNDECLARED_DAEMON_COMMAND')

    def final_enable(self):
        if not self.rows:return
        row=next(iter(self.rows.values()))
        self.rows.clear()
        row['Id']='8'*64
        row['State'].update(Status='running',Running=True,Pid=17,StartedAt='2026-10-10T01:00:00Z',Health={'Status':'healthy'})
        for name,network in row['NetworkSettings']['Networks'].items():
            network.update(NetworkID=self.networks[name],IPAddress='192.0.2.40')
        self.rows[row['Id']]=row
