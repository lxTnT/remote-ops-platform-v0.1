"""Default register -> original disable -> normal/conditional same-UUID resume.

Only external Docker and SQLAlchemy replies are synthetic.
"""
from __future__ import annotations
import importlib
import json
import os
import sys
import subprocess
import unittest
import uuid
from datetime import datetime,timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0,str(Path(__file__).parents[1]))
from runtime_release.application import RuntimeApplication
from runtime_release.core import ReleaseError,canonical_bytes,sha256,read_private_json
from runtime_release.legacy import FirstMigration,MigrationRuntime,LEGACY_SOURCE,WRITERS,container_identity


@unittest.skipUnless(os.name=='posix' and os.environ.get('REMOTEOPS_TEST_COMPOSE')
    and os.environ.get('REMOTEOPS_TEST_ISOLATED')=='GOV-V2-04A'
    and Path('/tool-input/legacy-static').is_dir(),'requires authorized isolated Linux source gate')
class DefaultStopChainLinuxTests(unittest.TestCase):
    def test_default_register_original_disable_normal_stop_unknown_fresh_resume(self):
        self._run(False)

    def test_default_register_original_disable_conditional_stop_unknown_fresh_resume(self):
        self._run(True)

    def _run(self,conditional):
        module=importlib.import_module('test_runtime_release_default_actual')
        fixture=module.FullDefaultReaderLinuxTests('test_default_reader_sample_and_cli_register_on')
        fixture._run_full(mode='ON',continuation=lambda facts:self._continue(facts,conditional))

    def _continue(self,facts,conditional):
        root=facts['runtime_root'];registry=facts['registry']/'synthetic'
        protocol=facts['protocol_path'];sample=facts['sample']
        before_env=(root/'.env').read_bytes()
        scripts={file:sha256(file.read_bytes()) for file in (root/'scripts').glob('*') if file.is_file()}
        self._install_external_stop_replies(facts,conditional)
        python = facts['host_bin'] / 'python3'
        exception_trace = facts['root'] / 'original-exceptions.jsonl'
        text = python.read_text()
        marker = " exec(compile(code,'<original-host-python>','exec'),{'__name__':'__main__'})"
        instrument = (" import json\n def exception_event(frame,event,arg):\n"
            "  if event=='exception' and frame.f_code.co_filename=='<original-host-python>':\n"
            f"   with open({str(exception_trace)!r},'a') as f: f.write(json.dumps({{'function':frame.f_code.co_name,'line':frame.f_lineno,'type':type(arg[1]).__name__}})+'\\n')\n"
            "  return exception_event\n sys.settrace(exception_event)\n" + marker)
        self.assertIn(marker, text)
        python.write_text(text.replace(marker, instrument))
        app=RuntimeApplication(registry_root=facts['registry'],environment='synthetic',version_root=root)
        app._ensure_runtime()
        engine=app.engine;adapter=app.adapter
        operation=str(uuid.uuid4())
        plan=SimpleNamespace(operation_id=operation,environment='synthetic',project=facts['payload']['window']['project'],
            source_commit=LEGACY_SOURCE,version_root=str(root),metadata={'previous_version_root':str(facts['package']),
            'previous_source_commit':LEGACY_SOURCE})
        window={**facts['payload']['window'],'operation_id':operation,
            'target_source_commit':plan.source_commit,'target_version_root':plan.version_root}
        window_path=registry/'legacy-maintenance-window.json'
        window_path.write_bytes(canonical_bytes(window));window_path.chmod(0o600)
        context={'operation_id':operation,'kind':'deploy','status':'IN_PROGRESS','phase':'ADMITTED',
            'migration_phase':'ADMITTED','high_lock_path':str(engine.high_lock_path),
            'plan':{'kind':'deploy','operation_id':operation,'project':plan.project,'source_commit':plan.source_commit,
                    'version_root':plan.version_root,'metadata':plan.metadata},
            'migration_baseline':sample,'migration_effects':{}}
        runtime=MigrationRuntime(adapter,plan,registry)
        runtime.values=sample['values'];runtime.operation_context=context
        intent={role:sample['objects'][role] for role in WRITERS}
        with engine._operation_lock() as high:
            engine._write_journal(context);runtime.before_action()
            disabled=adapter.disable(reason='MAINTENANCE_DISABLE',parent_lock=high,
                journal_path=engine.journal_dir/(operation+'.json'))
            trace = root.parent.parent.parent / 'docker-trace.jsonl'
            diagnostic = {}
            if disabled.status != 'PASS' and trace.exists():
                last_call = json.loads(trace.read_text().splitlines()[-1])
                probe = subprocess.run(['docker', *last_call], env=adapter._env(), capture_output=True, text=True)
                diagnostic = {'exit':probe.returncode,'stdout':probe.stdout,'stderr':probe.stderr}
            self.assertEqual(disabled.status,'PASS',{'fields':disabled.fields,
                'synthetic_inspect_reply':diagnostic,
                'exception_locations':exception_trace.read_text().splitlines()[-5:] if exception_trace.exists() else [],
                'last_process_calls':trace.read_text().splitlines()[-4:] if trace.exists() else []})
            self.assertEqual(disabled.fields['CODE'],'DISABLE_DRAIN_CONFIRMED')
            old=sample['objects']['proxmox-refresh-worker'];stopped=runtime._row(old['id'])
            self.assertEqual(container_identity(stopped),old)
            self.assertTrue(all(not value.get('IPAddress') and not value.get('NetworkID')
                for value in stopped['NetworkSettings']['Networks'].values()))
            observed=adapter.observe()
            self.assertIs(observed.db_enabled,False);self.assertIs(observed.admission,False)
            self.assertEqual(observed.worker_state,'STOPPED')
            FirstMigration(engine)._stage(context,'OLD_DRAINED')
            with self.assertRaisesRegex(ReleaseError,'LEGACY_EXTERNAL_EFFECT_UNKNOWN'):
                FirstMigration(engine)._effect(context,high,'stop-writers',intent,
                    lambda:runtime.stop_writers(intent),runtime.confirm_stopped,runtime.before_action)
        unknown_file=engine.journal_dir/operation/'UNKNOWN-stop-writers.json';unknown_bytes=unknown_file.read_bytes()
        persisted=read_private_json(engine.journal_dir/(operation+'.json'))
        self.assertEqual(persisted['migration_effects']['stop-writers']['state'],'UNKNOWN')
        if conditional:self._approve(facts,runtime,persisted,plan,intent)
        else:
            data=json.loads(protocol.read_bytes());row=data['rows'][facts['ids']['api']]
            row['State'].update(Status='exited',Paused=False);protocol.write_bytes(canonical_bytes(data))
        fresh=MigrationRuntime(adapter,plan,registry);fresh.values=sample['values'];fresh.operation_context=persisted
        before_calls=len(json.loads(protocol.read_bytes())['stop_calls'])
        with engine._operation_lock() as high:
            receipt=FirstMigration(engine)._effect(persisted,high,'stop-writers',intent,
                lambda:self.fail('UNKNOWN native stop was replayed'),fresh.confirm_stopped,fresh.before_action)
            FirstMigration(engine)._stage(persisted,'WRITERS_STOPPED')
        self.assertEqual(len(json.loads(protocol.read_bytes())['stop_calls']),before_calls)
        self.assertEqual(before_calls,2)
        self.assertEqual(unknown_file.read_bytes(),unknown_bytes)
        self.assertEqual(persisted['migration_effects']['stop-writers']['state'],
            'CONDITIONAL_CONFIRMED' if conditional else 'CONFIRMED')
        self.assertEqual(set(receipt),set(WRITERS));fresh.assert_writers_stopped(sample)
        for role,value in receipt.items():
            if conditional and role in {'gateway-worker','revoke-worker','sync-worker'}:
                self.assertTrue(value['conditional_accepted']);self.assertFalse(value['normal_exit'])
                self.assertFalse(value['graceful']);self.assertEqual(value['defect_status'],'OPEN')
            else:self.assertTrue(value['normal_exit'])
        self.assertEqual((root/'.env').read_bytes(),before_env)
        self.assertTrue(all(sha256(file.read_bytes())==digest for file,digest in scripts.items()))
        print(json.dumps({'chain':'conditional' if conditional else 'normal','operation_id':operation,
            'trace':['default_sample','public_register','original_disable','PVE_IP_CLEARED','OLD_DRAINED',
                'native_stop_seven','UNKNOWN','fresh_same_UUID',persisted['migration_effects']['stop-writers']['state'],
                'WRITERS_STOPPED'],'native_stop_calls':before_calls,'unknown_preserved':True,'env_scripts_preserved':True}))

    def _approve(self,facts,runtime,context,plan,intent):
        module=importlib.import_module('test_runtime_release_actual_repair')
        fixture=module.ConditionalStopTests('test_three_roles_conditional_only_after_bound_pm_receipts_and_live_readback')
        fixture.setUp();self.addCleanup(fixture.doCleanups)
        data=json.loads(facts['protocol_path'].read_bytes())
        fixture.root=runtime.registry;fixture.op=plan.operation_id;fixture.intent=intent
        fixture.rows=data['rows'];fixture.context=context;fixture.now=datetime.now(timezone.utc)
        event=data['native_stop']
        for role in ('gateway-worker','revoke-worker','sync-worker'):
            path,receipt=fixture.approve(role)
            receipt['request_at']=event['started_at'];receipt['finished_at']=event['finished_at']
            receipt['evidence']['events']=fixture.evidence(role+'-events',{'cid':intent[role]['id'],
                'signals':[15,9],'grace_seconds':60,'sig15_at':event['started_at'],'sig9_at':event['sig9_at']})
            path.write_bytes(canonical_bytes(receipt))

    @staticmethod
    def _install_external_stop_replies(facts,conditional):
        path=facts['protocol_path'];data=json.loads(path.read_bytes());data.update(conditional=conditional,stop_calls=[])
        path.write_bytes(canonical_bytes(data))
        docker=facts['host_bin']/'docker';code=docker.read_text()
        extension=r'''
def save():
 with open(PROTOCOL,'w') as stream: json.dump(p,stream)
if a[:1]==['stop']:
 import time
 from datetime import datetime,timedelta,timezone
 started=datetime.now(timezone.utc);p['stop_calls'].append(a);writer=a[2]=='60'
 if writer and p['conditional']:time.sleep(61)
 for cid in a[3:]:
  row=p['rows'][cid];role=row['Config']['Labels']['com.docker.compose.service']
  row['State'].update(Status='exited',Running=False,Pid=0,Paused=False,Restarting=False,
   ExitCode=137 if (not writer or p['conditional'] and role in ('gateway-worker','revoke-worker','sync-worker')) else 0,
   OOMKilled=False)
  for network in row['NetworkSettings']['Networks'].values():network.update(NetworkID='',IPAddress='',Gateway='',EndpointID='')
 if writer:
  p['native_stop']={'started_at':started.isoformat(),'sig9_at':(started+timedelta(seconds=60)).isoformat(),
    'finished_at':datetime.now(timezone.utc).isoformat()}
  if not p['conditional']:
   row=next(value for value in p['rows'].values() if value['Config']['Labels']['com.docker.compose.service']=='api')
   row['State'].update(Status='paused',Paused=True)
 save();out('');raise SystemExit(0)
if a[:1]==['exec'] and 'remoteops-conditional-recheck' in a:
 query=next(value for value in a if value.startswith('--execute='))
 out('0\n'*6+'0\t0\t0\n20261003_0024\n' if 'sync_runs' in query else '0\n0\n0003_fe01221_event_contract\n')
 raise SystemExit(0)
'''.replace('PROTOCOL',repr(str(path)))
        marker="if a[:1]==['compose']:\n";code=code.replace(marker,extension+'\n'+marker)
        start=code.index(" if 'run' in a:\n")
        end=code.index(" out(''); raise SystemExit(0)\n",start)
        old=code[start:end]
        new=r''' if 'run' in a:
  if '--settle-only' in a: out(json.dumps({'mode':'SETTLED_ONLY','claim_lease_seconds':30}));raise SystemExit(0)
  if a[-1]=='status':out(p['status']);raise SystemExit(0)
  if 'inspect' in a:
   mode=a[a.index('--mode')+1];code={'schema':'CONTROL_SCHEMA_OK','drain':'DRAIN_SNAPSHOT_OK'}[mode]
   fence='UNKNOWN' if mode=='schema' else 'CONFIRMED_FALSE';drain='NOT_ATTEMPTED' if mode=='schema' else 'CONFIRMED'
  elif 'disable' in a:
   code='CONTROL_CHANGED';fence='CONFIRMED_FALSE';drain='NOT_ATTEMPTED'
   p['status']=p['status'].replace('CONFIRMED_TRUE','CONFIRMED_FALSE').replace('ENABLED: true','ENABLED: false');save()
  else:raise SystemExit(64)
  out('RESULT: PASS\nCODE: '+code+'\nFENCE_STATE: '+fence+'\nDRAIN_STATE: '+drain+'\n');raise SystemExit(0)
'''
        if old not in code:raise AssertionError('external Docker fixture changed')
        code=code.replace(old,new);compile(code,str(docker),'exec');docker.write_text(code);docker.chmod(0o700)


if __name__=='__main__':unittest.main()
