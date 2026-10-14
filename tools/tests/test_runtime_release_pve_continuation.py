"""Actual public failed config producer, then enable-only linked continuation."""
import copy
import json
import os
import sys
import unittest
import uuid
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).parents[1]));sys.path.insert(0,str(Path(__file__).parent))
from runtime_release import application, config, legacy
from runtime_release.config_continuation import CONTRACT, FAILED_OPERATION
from runtime_release.core import canonical_bytes, sha256
from runtime_release.operations import ActionOutcome, SubprocessActionAdapter
import test_runtime_release_public_chain as public_fixture
from test_runtime_release_pve_origin import NativeDaemon
from test_runtime_release_pve_mapping import MAPPING


class NativeReceiptProducerTests(unittest.TestCase):
    def test_real_subprocess_parser_persists_native_success_before_return(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);journal=root/'operation.json';seen=[]
            adapter=SubprocessActionAdapter(root=root,project='synthetic',control_script=root/'control')
            adapter.control_receipt_sink=lambda action,path,outcome,digest:seen.append((action,path,outcome.code,digest))
            raw='RESULT: PASS\nCODE: ENABLE_CONFIRMED\nCONTROL_CODE: CONTROL_CHANGED\nFENCE_STATE: CONFIRMED_TRUE\nDRAIN_STATE: NOT_ATTEMPTED\nRESIDUAL_PRESENT: false\n'
            with patch('runtime_release.operations.subprocess.run',return_value=subprocess.CompletedProcess([],0,raw,'')):
                result=adapter._control('enable',reason='ACTIVATION_BEGIN',journal_path=journal)
            self.assertEqual(result.code,'ENABLE_CONFIRMED')
            self.assertEqual(seen,[('enable',journal,'ENABLE_CONFIRMED',sha256(raw.encode()))])


@unittest.skipUnless(os.name=='posix' and os.environ.get('REMOTEOPS_TEST_COMPOSE'),'real Linux public producer/consumer/locks')
class ConfigContinuationTests(unittest.TestCase):
    def run_case(self,mode):
        fixture=public_fixture.PublicProductionChainTests('test_new_material_public_configuration_and_deployment_commit')
        self.addCleanup(fixture.doCleanups);fixture.setUp()
        snapshot=json.loads(fixture.snapshot.read_bytes())
        snapshot['values']['APP_PROXMOX_API_BASE_URL']='https://'+MAPPING['hostname']+':8006/api2/json'
        rendered=fixture.renderer.render_json((fixture.target/'templates/docker-compose.yml').read_text(),snapshot['values'],project_directory=str(fixture.target))
        snapshot['role_values']={n:r.to_mapping() for n,r in config.synthetic_role_snapshots_from_compose(rendered,snapshot['values']).items()}
        fixture.snapshot.write_bytes(canonical_bytes(snapshot));fixture.deploy()
        daemon=NativeDaemon(fixture,all_roles=True);fixture.adapter=daemon.adapter
        interruption=[False]
        def fresh(app):
            adapter=SubprocessActionAdapter(root=daemon.root,project=daemon.project,
                control_script=daemon.root/'scripts/proxmox-refresh-control.sh',scoped_on_observer=app._observe_rc5_on)
            adapter._control=daemon.control;adapter.up=daemon.up
            daemon.adapter=adapter;fixture.adapter=adapter;app._injected_adapter=adapter;app._init_runtime(adapter,project=daemon.project)
            if mode=='finalize' and interruption[0]:
                original=app.engine.completion_publisher
                def interrupted(plan):
                    if interruption[0]:
                        interruption[0]=False
                        return ActionOutcome('UNKNOWN','SYNTHETIC_COMPLETION_INTERRUPTED')
                    return original(plan)
                app.engine.completion_publisher=interrupted
        fixture.runtime_binding=fresh;fresh(fixture.app)
        trusted=application._trusted_directory;lexists=os.path.lexists
        def directories(path,**kw):
            if str(path) in {'/var/lib/remote-ops','/var/lib/remote-ops/proxmox-refresh-control'}:return path
            return trusted(path,**kw)
        def gates(path):
            return False if str(path)=='/var/lib/remote-ops/proxmox-refresh-control/inflight.json' else lexists(path)
        with patch.object(legacy.LegacyRuntimeReader,'run',lambda reader,args,**kw:daemon.run(reader,args,**kw)), \
                patch('runtime_release.application._trusted_directory',side_effect=directories), \
                patch('runtime_release.application.os.path.lexists',side_effect=gates):
            # Seed authority through an actual no-change config publication.
            fixture.command('config','import','--snapshot',str(fixture.snapshot),'--revision','seed')
            seed=fixture.root/'seed-plan.json'
            fixture.command('config','plan','--base-revision','r1','--target-revision','seed','--fields','PVE_HOST_MAPPING','--output',str(seed))
            self.assertEqual(fixture.command('config','apply','--plan',str(seed))['status'],'COMMITTED')
            fixture.command('pve','enable')
            original_control=daemon.control
            refuse_once=[True]
            def native(action,**kw):
                if action=='enable' and refuse_once[0]:
                    refuse_once[0]=False;daemon.calls.append('refused-enable')
                    return ActionOutcome('FAIL','CONTROL_PRECONDITION_CHANGED',fields={'RESULT':'FAIL','CONTROL_CODE':'NOT_ATTEMPTED'})
                if action=='enable' and mode=='intent':
                    raise RuntimeError('SYNTHETIC_CRASH_BEFORE_NATIVE_CALL')
                result=original_control(action,**kw)
                if action=='enable' and mode in {'unknown','unrelated'} and getattr(daemon.adapter,'control_receipt_sink',None) is not None:
                    sink=getattr(daemon.adapter,'control_receipt_sink',None)
                    if sink and mode=='unknown':sink(action,kw['journal_path'],result,sha256(canonical_bytes(result.fields)))
                    return ActionOutcome('UNKNOWN','CONTROL_OPERATION_UNKNOWN',fields={'RESULT':'UNKNOWN'})
                return result
            daemon.control=native
            snapshot['pve_host_mapping']=MAPPING
            fixture.snapshot.write_bytes(canonical_bytes(snapshot))
            fixture.command('config','import','--snapshot',str(fixture.snapshot),'--revision','target')
            p=fixture.root/'failed-plan.json'
            fixture.command('config','plan','--base-revision','seed','--target-revision','target','--fields','PVE_HOST_MAPPING','--output',str(p))
            artifact=json.loads(p.read_bytes());artifact['operation_plan']['operation_id']=FAILED_OPERATION
            p.write_bytes(canonical_bytes(artifact));p.chmod(0o600)
            self.assertEqual(fixture.command('config','apply','--plan',str(p))['status'],'FAILED')
            reg=fixture.app.registry_root;old_path=reg/'journal'/(FAILED_OPERATION+'.json');old=old_path.read_bytes()
            original=json.loads(old)['plan'];stage=reg/'journal'/FAILED_OPERATION/'files'
            self.assertEqual(json.loads((stage/'metadata.json').read_bytes())['status'],'PUBLISHED')
            self.assertFalse(daemon.db_enabled)
            self.assertTrue(daemon.rows['proxmox-refresh-worker']['State']['Running'])
            receipt={role:copy.deepcopy(row) for role,row in daemon.rows.items()}
            for row in receipt.values():
                row['_physical_networks']={name:sha256(name.encode()) for name in row['NetworkSettings']['Networks']}
            evidence=fixture.root/'continuation-evidence';(evidence/'input').mkdir(parents=True,mode=0o700);(evidence/'results').mkdir(mode=0o700)
            objects=canonical_bytes(receipt);op_path=evidence/'results/failed-config-objects.private.json';op_path.write_bytes(objects);op_path.chmod(0o600)
            data={role:legacy.container_identity(receipt[role]) for role in legacy.DATA_ROLES}
            baseline=canonical_bytes({'data_receipt':{'objects':data,'databases':{
                'app-mysql':sha256(b'synthetic_db\tsynthetic_server\n1\n'),'gateway-db':sha256(b'synthetic_db\tsynthetic_server\n1\n')}}})
            b=evidence/'input/baseline.private.json';b.write_bytes(baseline);b.chmod(0o600)
            approval={'contract':CONTRACT,'approved_by':'PM','environment':'synthetic','failed_operation_id':FAILED_OPERATION,
                'operation_id':str(uuid.uuid4()),'failed_journal_sha256':sha256(old),
                'original_plan_sha256':sha256(canonical_bytes(original)),'source_commit':original['source_commit'],
                'version_root':original['version_root'],'project':original['project'],'target_revision':'target','base_revision':'seed',
                'evidence_root':str(evidence),'objects_sha256':sha256(objects),'baseline_sha256':sha256(baseline),
                'target_fingerprint':fixture.app.store.read_revision('target').fingerprint,
                'publication_sha256':sha256((stage/'metadata.json').read_bytes()),'audit_start_vm_utc':'2026-10-14T00:00:00+00:00'}
            if mode=='bad':approval['original_plan_sha256']='0'*64
            ap=fixture.root/'continuation-approval.json';ap.write_bytes(canonical_bytes(approval));ap.chmod(0o600)
            previous=list(daemon.calls)
            if mode=='finalize':interruption[0]=True
            if mode=='bad':
                fixture.command('config','continue','--approval',str(ap),expect=1)
                self.assertEqual(daemon.calls.count('disable'),previous.count('disable'))
            elif mode in {'intent','unrelated'}:
                if mode=='intent':
                    fixture.command('config','continue','--approval',str(ap),expect=1)
                    daemon.db_enabled=True  # Unrelated ON after the pre-call crash.
                else:
                    self.assertEqual(fixture.command('config','continue','--approval',str(ap))['status'],'UNKNOWN')
                calls=daemon.calls.count('enable')
                self.assertEqual(fixture.command('config','continue','--approval',str(ap))['status'],'UNKNOWN')
                self.assertEqual(daemon.calls.count('enable'),calls)
                self.assertEqual(fixture.app.store.current().revision,'seed')
            else:
                result=fixture.command('config','continue','--approval',str(ap))
                if mode=='unknown':
                    self.assertEqual(result['status'],'UNKNOWN')
                    # The already applied enable is confirmed; never invoked again.
                    result=fixture.command('config','continue','--approval',str(ap))
                if mode=='finalize':
                    self.assertEqual(result['status'],'FINALIZATION_PENDING')
                    result=fixture.command('config','continue','--approval',str(ap))
                self.assertEqual(result['status'],'COMMITTED',json.dumps(json.loads((reg/'journal'/(approval['operation_id']+'.json')).read_bytes()).get('detail')))
                self.assertEqual(fixture.app.store.current().revision,'target')
                self.assertTrue(daemon.db_enabled)
                self.assertTrue(fixture.command('status')['actual']['db_enabled'])
                # Completed-link must unblock actual ordinary consumers.
                fixture.command('pve','disable')
                self.assertFalse(fixture.command('status')['actual']['db_enabled'])
                fixture.command('pve','enable')
                later=fixture.root/'ordinary-next-plan.json'
                fixture.command('config','plan','--base-revision','target','--target-revision','target',
                    '--fields','PVE_HOST_MAPPING','--output',str(later))
                link=reg/'journal'/FAILED_OPERATION/'config-continuation-completed.json'
                original_link=link.read_bytes();bad=json.loads(original_link);bad['effects_sha256']='0'*64
                link.write_bytes(canonical_bytes(bad));link.chmod(0o600)
                fixture.command('config','plan','--base-revision','target','--target-revision','target',
                    '--fields','PVE_HOST_MAPPING','--output',str(fixture.root/'bad-link-plan.json'),expect=1)
                link.write_bytes(original_link);link.chmod(0o600)
                newcalls=daemon.calls[len(previous):]
                self.assertEqual(newcalls.count('enable'),2)
                self.assertEqual(newcalls.count('disable'),1)
                self.assertFalse(any(isinstance(call,tuple) and call[0]=='up' for call in newcalls))
            self.assertEqual(old_path.read_bytes(),old)

    def test_published_false_fence_running_worker_enable_and_true_completion_only(self):self.run_case('normal')
    def test_bad_original_binding_refuses_without_effect(self):self.run_case('bad')
    def test_unknown_enable_confirms_actual_true_and_does_not_replay(self):self.run_case('unknown')
    def test_completion_interruption_resumes_metadata_only(self):self.run_case('finalize')
    def test_intent_before_native_call_does_not_adopt_unrelated_on(self):self.run_case('intent')
    def test_missing_receipt_on_state_remains_unknown(self):self.run_case('unrelated')


if __name__=='__main__':unittest.main()
