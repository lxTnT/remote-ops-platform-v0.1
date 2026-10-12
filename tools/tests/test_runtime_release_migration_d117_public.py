"""D-117 public PREPARED retry and seven-writer confirmation with real readers.

Only Docker/SQL facts are supplied at the process seam, inside isolated Linux.
"""
import copy
import io
import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).parents[1]))
from runtime_release import legacy
from runtime_release.application import RuntimeApplication
from runtime_release.cli import main
from runtime_release.core import canonical_bytes, sha256
from runtime_release.material import prepare_release
import test_runtime_release_default_actual as defaults
import test_runtime_release_default_stop_chain as stopchain
import test_runtime_release_material as materials
from runtime_release_native_fixture import install_native_receipts


@unittest.skipUnless(os.name=='posix' and os.environ.get('REMOTEOPS_TEST_COMPOSE')
    and os.environ.get('REMOTEOPS_TEST_ISOLATED')=='GOV-V2-04A'
    and Path('/tool-input/legacy-static').is_dir(),'requires authorized isolated Linux D-117 source gate')
class D117PublicMigrationTests(unittest.TestCase):
    def test_expired_committed_default_admit_prepared_retry_then_guac143_same_uuid(self):
        fixture=defaults.FullDefaultReaderLinuxTests('test_default_reader_sample_and_cli_register_on')
        self.addCleanup(fixture.doCleanups)
        with patch.dict(os.environ,{'REMOTEOPS_TEST_ISOLATED':'GOV-V2-04C'}):
            fixture._run_full(mode='ON',compatibility_structure=True,
                registration_runner=self._past_register,continuation=self._migrate)

    def _past_register(self,argv,out,err,facts):
        payload=facts['payload'];now=datetime.now(timezone.utc)
        # D-116 requires Docker's real FailingStreak field; the older external
        # reply fixture predates that check. Supply it at the daemon boundary.
        protocol=facts['registry'].parent/'docker-protocol.json'
        data=json.loads(protocol.read_bytes())
        for value in data['rows'].values():
            health=value['State'].get('Health')
            if isinstance(health,dict):
                if not health:value['State'].pop('Health')
                else:health.setdefault('FailingStreak',0)
        protocol.write_bytes(canonical_bytes(data))
        payload['window'].update(opens_at=(now-timedelta(hours=3)).isoformat(),
            expires_at=(now-timedelta(hours=1)).isoformat())
        approval_path=facts['registry']/'actual-approvals'/'synthetic'/(defaults.APPROVAL+'.json')
        approval=json.loads(approval_path.read_bytes())
        approval.update(sampled_at=(now-timedelta(hours=2)).isoformat(),
            expires_at=(now-timedelta(hours=1)).isoformat())
        approval['request_sha256']=sha256(canonical_bytes({k:v for k,v in payload.items() if k!='actual_binding'}))
        approval_path.write_bytes(canonical_bytes(approval))
        payload['actual_binding']['approval_sha256']=sha256(approval_path.read_bytes())
        Path(argv[argv.index('--input')+1]).write_bytes(canonical_bytes(payload))
        class RegistrationClock(datetime):
            @classmethod
            def now(cls,tz=None):return (now-timedelta(hours=1,minutes=30)).astimezone(tz)
        with patch.object(legacy,'datetime',RegistrationClock):
            result=main(argv,stdout=out,stderr=err)
            if result:
                root=facts['registry']/'synthetic'
                journal=json.loads((root/'journal'/(payload['operation_id']+'.json')).read_bytes())
                layout=legacy.resolve_layout(facts['runtime_root'],allow_legacy=True,expected_source=legacy.LEGACY_SOURCE)
                fresh=legacy.LegacyRuntimeReader(payload,layout,approval_root=approval_path.parent).sample(payload,layout)
                def differences(a,b,path=''):
                    if isinstance(a,dict) and isinstance(b,dict):
                        return [p for key in set(a)|set(b) for p in differences(a.get(key),b.get(key),path+'/'+key)]
                    return [] if a==b else [path]
                err.write(json.dumps({'registration_projection_differences':differences(
                    legacy.registration_sample_projection(journal['sample']),legacy.registration_sample_projection(fresh)),
                    'env_identity_unchanged':legacy.file_identity(facts['runtime_root']/'.env')==journal['env_identity'],
                    'manifest_digest_unchanged':sha256((facts['runtime_root'].parent.parent/'MANIFEST-SHA256.txt').read_bytes())==journal['manifest_sha256']}))
            return result

    def _migrate(self,facts):
        registry=facts['registry']/'synthetic'
        facts['sample']=json.loads((registry/'legacy-acceptance.json').read_bytes())['sample']
        source_files={p:p.read_bytes() for p in [registry/'legacy-acceptance.json',
            registry/'journal'/(facts['payload']['operation_id']+'.json'),
            facts['registry']/'actual-approvals'/'synthetic'/(defaults.APPROVAL+'.json'),
            facts['root']/'register-input.json']}
        material=materials.MaterialTests()
        previous_umask=os.umask(0o022)
        try:material.setUp(migration_heads=('20261003_0024','0003_fe01221_event_contract'))
        finally:os.umask(previous_umask)
        self.addCleanup(material.doCleanups)
        protocol=facts['protocol_path'];data=json.loads(protocol.read_bytes())
        manifest=json.loads((material.native/'MANIFEST.json').read_bytes())
        for item in manifest:
            if item['image'] in data['images']:item['image_id']=data['images'][item['image']]['Id']
            item.update(build_mode='online' if item['image'].startswith('remote-ops/') else 'official',
                repo_digest=item['image']+'@sha256:'+'3'*64,baseline_image_id='',
                baseline_original_revision='',baseline_reference='')
            data['images'].setdefault(item['image'],{'Id':item['image_id'],'Config':{'Labels':{},'Env':[]}})
        raw=canonical_bytes(manifest)
        (material.native/'MANIFEST.json').write_bytes(raw)
        (material.native/'MANIFEST.sha256').write_bytes((sha256(raw)+'  MANIFEST.json\n').encode())
        install_native_receipts(material)
        target=material.root/'target'
        prepare_release(material.native,output_root=target,source_commit=materials.SOURCE,version='v0.11.0-rc.4',
            source_root=material.source_root,change_notes='Synthetic D-117 source gate.\n')
        protocol.write_bytes(canonical_bytes(data))
        high=facts['root']/'migration-high.lock';low=facts['root']/'migration-low.lock'
        class Factory(RuntimeApplication):
            def execute(self,request):
                self._ensure_runtime();self.engine.high_lock_path=high;self.engine.control_lock_path=low
                return super().execute(request)
        prefix=['--registry-root',str(facts['registry']),'--environment','synthetic',
            '--version-directory',str(target)]
        def cli(*args):
            out,err=io.StringIO(),io.StringIO()
            code=main([*prefix,*args],application_factory=Factory,stdout=out,stderr=err)
            self.assertEqual(code,0,out.getvalue()+err.getvalue())
            return json.loads(out.getvalue())
        snapshot=facts['root']/'new-snapshot.json'
        accepted=json.loads((registry/'legacy-acceptance.json').read_bytes())
        revision=json.loads((registry/'revisions'/('legacy-'+accepted['operation_id']+'.json')).read_bytes())
        snapshot.write_bytes(canonical_bytes({'environment':'synthetic','source':revision['source'],
            'values':accepted['sample']['values'],'role_values':accepted['sample']['role_values']}));snapshot.chmod(0o600)
        self.assertEqual(cli('config','import','--snapshot',str(snapshot),'--revision','d117-target')['status'],'IMPORTED')
        self.assertEqual(cli('config','prepare','--target-revision','d117-target','--operation-id',
            '33333333-3333-3333-3333-333333333333')['status'],'CONFIGURED')
        plan_path=facts['root']/'migration-plan.json'
        planned=cli('deploy','plan','--profile','legacy-migrate','--target-revision','d117-target','--output',str(plan_path))
        operation=planned['operation_id'];plan=json.loads(plan_path.read_bytes())['operation_plan']
        now=datetime.now(timezone.utc)
        window={**facts['payload']['window'],'operation_id':operation,
            'opens_at':(now-timedelta(minutes=1)).isoformat(),'expires_at':(now+timedelta(minutes=20)).isoformat(),
            'target_source_commit':materials.SOURCE,'target_version_root':str(target)}
        window_path=registry/'legacy-maintenance-window.json';window_path.write_bytes(canonical_bytes(window));window_path.chmod(0o600)
        data=json.loads(protocol.read_bytes());data['query_failed']=True;protocol.write_bytes(canonical_bytes(data))
        result=cli('deploy','apply','--plan',str(plan_path));self.assertEqual(result['status'],'UNKNOWN')
        journal_path=registry/'journal'/(operation+'.json');first=journal_path.read_bytes()
        self.assertEqual(json.loads(first).get('migration_phase','PREPARED'),'PREPARED')
        data=json.loads(protocol.read_bytes());data['query_failed']=False;protocol.write_bytes(canonical_bytes(data))
        stopchain.DefaultStopChainLinuxTests._install_external_stop_replies(facts,True)
        docker=facts['host_bin']/'docker';code=docker.read_text()
        code=code.replace('ExitCode=137 if (not writer',"ExitCode=143 if role=='guacamole' else 137 if (not writer")
        code=code.replace('OOMKilled=False)',"OOMKilled=False,FinishedAt=datetime.now(timezone.utc).isoformat())")
        events="""
if a[:1]==['events']:
 from datetime import datetime,timedelta
 cid=next(v.split('=',1)[1] for v in a if v.startswith('container='))
 begin=datetime.fromisoformat(p['native_stop']['started_at'])
 finished=datetime.fromisoformat(p['rows'][cid]['State']['FinishedAt'])
 def event(action,when,attrs):
  nano=int(when.replace(microsecond=0).timestamp())*10**9+when.microsecond*1000
  out(json.dumps({'Type':'container','Action':action,'Actor':{'ID':cid,'Attributes':attrs},'time':nano//10**9,'timeNano':nano}))
 event('kill',begin+timedelta(milliseconds=10),{'signal':'15'})
 event('die',finished+timedelta(microseconds=10),{'exitCode':'143'})
 raise SystemExit(0)
"""
        code=code.replace("if a[:1]==['stop']:",events+"\nif a[:1]==['stop']:");docker.write_text(code)
        result=cli('deploy','resume','--operation-id',operation);self.assertEqual(result['status'],'UNKNOWN')
        context=json.loads(journal_path.read_bytes())
        self.assertEqual(context['migration_phase'],'OLD_DRAINED')
        self.assertIn('migration_authorization',context['migration_baseline'])
        self.assertEqual(context['migration_baseline']['migration_authorization']['registration_operation_id'],accepted['operation_id'])
        unknown=registry/'journal'/operation/'UNKNOWN-stop-writers.json';unknown_bytes=unknown.read_bytes()
        from runtime_release.operations import OperationPlan
        runtime=legacy.MigrationRuntime(SimpleNamespaceAdapter(facts['host_bin']),OperationPlan.from_value(plan),registry)
        runtime.operation_context=context
        fixture=stopchain.DefaultStopChainLinuxTests('test_default_register_original_disable_conditional_stop_unknown_fresh_resume')
        self.addCleanup(fixture.doCleanups)
        fixture._approve(facts,runtime,context,runtime.plan,context['migration_effects']['stop-writers']['intent'])
        before_calls=len(json.loads(protocol.read_bytes())['stop_calls'])
        cli('deploy','resume','--operation-id',operation)
        context=json.loads(journal_path.read_bytes())
        self.assertEqual(context['migration_phase'],'WRITERS_STOPPED')
        self.assertEqual(context['migration_effects']['stop-writers']['receipt']['guacamole']['type'],'SIGTERM_EXIT_CONFIRMED')
        self.assertFalse(context['migration_effects']['stop-writers']['receipt']['guacamole']['normal_exit'])
        self.assertEqual(len(json.loads(protocol.read_bytes())['stop_calls']),before_calls)
        self.assertEqual(unknown.read_bytes(),unknown_bytes)
        self.assertTrue(all(path.read_bytes()==raw for path,raw in source_files.items()))
        self.assertNotEqual(first,journal_path.read_bytes())


class SimpleNamespaceAdapter:
    def __init__(self,host_bin):self.host_path=(str(host_bin),'/usr/local/bin','/usr/bin')
    def _env(self):return {'PATH':os.pathsep.join(self.host_path),'HOME':'/root','LANG':'C.UTF-8'}


if __name__=='__main__':unittest.main()
