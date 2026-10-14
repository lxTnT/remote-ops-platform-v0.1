"""Real engine/observer/staging/readback; only daemon/backend replies are synthetic."""
import copy
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
from runtime_release import legacy
from runtime_release.config import SourceIdentity, validate_pve_host_projection
from runtime_release.core import canonical_bytes, sha256
from runtime_release.operations import ActionOutcome, OperationEngine, SubprocessActionAdapter
import test_runtime_release_pve_mapping as mapping_fixture
MAPPING = mapping_fixture.MAPPING


@unittest.skipUnless(os.name == 'posix', 'real high/control locks and journal durability require Linux')
class NativePveConfigTests(unittest.TestCase):
    def run_case(self, before, target, *, on, stage_fail=False, pending=False, settings_change=False):
        fixture = mapping_fixture.PveConfigObserverTests()
        fixture.setUp()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fixture.root = root
            fixture.adapter.root = root
            fixture.app.registry_root = root/'registry'
            fixture.app._injected_adapter = fixture.adapter
            fixture.app.owner_controller = None
            fixture.revision.pve_host_mapping = target
            fixture.revision.source = SourceIdentity(str(root),'a'*40,'b'*64)
            fixture.db_enabled = on
            fixture.enabled = True  # Original native disable preserves this.
            current_mapping = before
            rendered = {'services': {}, 'networks': {}}
            rows = {}
            image_id = fixture.row['Image']
            trace = []
            created = '0001-01-01T00:00:00Z'

            def service():
                value = copy.deepcopy(fixture.service)
                value['extra_hosts'] = {} if current_mapping is None else {
                    current_mapping['hostname']: current_mapping['address']}
                return value

            for index, role in enumerate(('api','revoke-worker','proxmox-refresh-worker')):
                rendered['services'][role] = service()
                row = copy.deepcopy(fixture.row)
                row['Id'] = str(index+1)*64
                row['HostConfig']['ExtraHosts'] = [k+':'+v for k,v in service()['extra_hosts'].items()]
                row['Config']['Env'] = [k+'='+v for k,v in service()['environment'].items()]
                row['Config']['Labels'].update({'com.docker.compose.service': role,
                    'com.docker.compose.project.working_dir': str(root),
                    'com.docker.compose.project.config_files': str(root/'docker-compose.yml')})
                row['RestartCount'] = 0
                row['State'].update(StartedAt='2026-10-14T00:00:00Z', Health={'Status':'healthy'},
                    Status='running' if role != 'proxmox-refresh-worker' or on else 'exited',
                    Running=role != 'proxmox-refresh-worker' or on, Pid=20 if role != 'proxmox-refresh-worker' or on else 0)
                rows[role] = row

            def update(role, *, start):
                row = rows[role]
                row['Id'] = 'd'*64 if role == 'proxmox-refresh-worker' else row['Id']
                row['HostConfig']['ExtraHosts'] = [k+':'+v for k,v in service()['extra_hosts'].items()]
                row['Config']['Env'] = [k+'='+v for k,v in service()['environment'].items()]
                row['State'].update(Status='running' if start else 'created', Running=start,
                    Pid=20 if start else 0, StartedAt='2026-10-14T01:00:00Z' if start else created)

            def daemon(reader, args, **kwargs):
                trace.append(list(args))
                if args[:3] == ['docker','ps','-aq']:
                    role = next((arg.split('=',2)[-1] for arg in args if arg.startswith('label=com.docker.compose.service=')), None)
                    identity = next((arg[3:] for arg in args if arg.startswith('id=')), None)
                    found = [row['Id'] for name,row in rows.items() if (role is None or role == name)
                        and (identity is None or identity == row['Id'])]
                    return ('\n'.join(found)+('\n' if found else '')).encode()
                if args[:2] == ['docker','inspect']:
                    return canonical_bytes([next(row for row in rows.values() if row['Id']==args[2])])
                if args[:3] == ['docker','image','inspect']:
                    return canonical_bytes([{'Id':image_id,'Config':{}}])
                if args[:2] == ['docker','exec']:
                    self.assertIn('drain_snapshot',args[6])
                    if pending and not fixture.db_enabled:return b'CONFIRMED_FALSE\tPENDING'
                    return b'CONFIRMED_TRUE\tBLOCKED' if fixture.db_enabled else b'CONFIRMED_FALSE\tCONFIRMED'
                if args[:2] == ['docker','compose']:
                    self.assertEqual(args[-1], 'proxmox-refresh-worker')
                    self.assertIn('--no-start', args)
                    self.assertIn('--no-deps', args)
                    self.assertIn('--no-build', args)
                    if stage_fail:raise legacy.ReleaseError('SYNTHETIC_STAGE_UNKNOWN')
                    update('proxmox-refresh-worker', start=False)
                    return b''
                self.fail('Unexpected native command: '+str(args[:3]))

            def disable(**kwargs):
                trace.append('disable')
                fixture.db_enabled = False
                rows['proxmox-refresh-worker']['State'].update(Status='exited', Running=False, Pid=0)
                # Deliberately do not synchronize ENV with the DB boolean.
                return ActionOutcome('PASS','DISABLE_DRAIN_CONFIRMED')

            def enable(**kwargs):
                trace.append('enable')
                fixture.db_enabled = True
                update('proxmox-refresh-worker', start=True)
                return ActionOutcome('PASS','ENABLE_CONFIRMED')

            def up(services, **kwargs):
                trace.append(('up', tuple(services)))
                for role in services:update(role,start=True)
                return ActionOutcome('PASS','SERVICES_APPLIED')

            def files(plan, phase):
                nonlocal current_mapping
                trace.append(('files',phase))
                if phase == 'publish':
                    current_mapping = target
                    if settings_change:fixture.service['environment']['APP_LOG_LEVEL']='debug'
                    for role in rendered['services']:rendered['services'][role] = service()
                return ActionOutcome('PASS','FILES_STAGED' if phase=='stage' else 'FILES_PUBLISHED',
                    fields={'staged':True,'published':phase=='publish'})

            def complete(plan):
                external = legacy.MigrationRuntime(fixture.adapter,plan,fixture.app.registry_root)
                for role in rendered['services']:external._service(role)
                validate_pve_host_projection(rendered,target)
                return ActionOutcome('PASS','EFFECTS_CONFIRMED',fields={'effect_completed':True})

            fixture.adapter.disable = disable
            fixture.adapter.enable = enable
            fixture.adapter.up = up
            engine = OperationEngine(root=root,environment='synthetic',project='synthetic',
                adapter=fixture.adapter,high_lock_path=root/'high.lock',control_lock_path=root/'control.lock',
                journal_dir=fixture.app.registry_root/'journal',
                file_publisher=files,completion_publisher=complete,target_adapter_factory=fixture.app._target_adapter)
            fixture.app.engine = engine
            plan = engine.plan_config(target_revision='r2',base_revision='r1',version_root=str(root),
                source_commit='a'*40,services=tuple(rendered['services']),need_drain=('pve',),
                metadata={'requires_file_publish':True,'base_pve_host_mapping':before,'target_pve_host_mapping':target})
            with patch('runtime_release.application._trusted_file',lambda p,**kw:p), \
                    patch('runtime_release.application._trusted_directory',lambda p,**kw:p), \
                    patch('runtime_release.application.os.path.lexists',lambda p:False), \
                    patch('runtime_release.application.read_ordinary',fixture.read), \
                    patch('runtime_release.legacy.read_ordinary',fixture.read), \
                    patch.object(legacy.MigrationRuntime,'rendered',lambda external:rendered), \
                    patch.object(legacy.LegacyRuntimeReader,'run',daemon):
                result = engine.apply(plan)
                if result.status == 'COMMITTED' and target is None:
                    fixture.app.store.current = lambda:SimpleNamespace(revision='r2')
                    owner = fixture.app.registry_root/'owner/current.json'
                    owner.parent.mkdir(parents=True)
                    owner.write_bytes(canonical_bytes({'operation_id':plan.operation_id,
                        'producer':'config_apply','completed':True,'trusted':True,'accepted':True,
                        'config_revision':'r2','source_commit':plan.source_commit,'version_root':str(root),
                        'raw_sha256':sha256(fixture.read(root/'.env'))}))
                    owner.chmod(0o600)
                    rebuilt = SubprocessActionAdapter(root=root,project='synthetic',
                        control_script=root/'scripts/control',scoped_on_observer=fixture.app._observe_rc5_on)
                    rebuilt._control = fixture.adapter._control
                    observed = rebuilt.observe()
                    self.assertFalse(observed.db_enabled)
                    self.assertTrue(observed.env_enabled)
                    self.assertEqual(observed.worker_state,'STOPPED')
            self.assertTrue(fixture.enabled)
            return result, trace, rows, fixture

    def test_original_on_native_disable_preserves_env_then_apply_restores_on(self):
        result, trace, rows, fixture = self.run_case(None,MAPPING,on=True)
        self.assertEqual(result.status,'COMMITTED')
        self.assertTrue(fixture.db_enabled)
        self.assertEqual(trace.count('disable'),1)
        self.assertEqual(trace.count('enable'),1)
        self.assertTrue(rows['proxmox-refresh-worker']['State']['Running'])

    def test_original_off_add_change_remove_stage_without_start_and_read_back(self):
        for before,target in ((None,MAPPING),(MAPPING,{**MAPPING,'address':'192.0.2.42'}),(MAPPING,None)):
            with self.subTest(before=before,target=target):
                result,trace,rows,fixture = self.run_case(before,target,on=False)
                self.assertEqual(result.status,'COMMITTED')
                self.assertFalse(fixture.db_enabled)
                self.assertNotIn('enable',trace)
                self.assertEqual(rows['proxmox-refresh-worker']['State']['Status'],'created')
                self.assertEqual(rows['proxmox-refresh-worker']['State']['Pid'],0)
                self.assertIn(('up',('api','revoke-worker')),trace)

    def test_pending_drain_or_unknown_stage_prevents_commit_and_enable(self):
        for kwargs in ({'stage_fail':True,'on':False},{'pending':True,'on':True}):
            result,trace,rows,fixture = self.run_case(None,MAPPING,**kwargs)
            self.assertEqual(result.status,'UNKNOWN')
            self.assertNotIn('enable',trace)
            self.assertFalse(rows['proxmox-refresh-worker']['State']['Running'])

    def test_off_ordinary_update_keeps_existing_mapping_and_stages_changed_worker(self):
        result,trace,rows,fixture=self.run_case(MAPPING,MAPPING,on=False,settings_change=True)
        self.assertEqual(result.status,'COMMITTED')
        self.assertFalse(fixture.db_enabled)
        self.assertNotIn('enable',trace)
        self.assertEqual(rows['proxmox-refresh-worker']['State']['Status'],'created')
        self.assertIn('APP_LOG_LEVEL=debug',rows['proxmox-refresh-worker']['Config']['Env'])


if __name__=='__main__':
    unittest.main()
