"""D-119: original consumer, real private files/locks; Docker facts synthetic."""
import copy
import json
import os
import unittest
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import test_runtime_release_guac_sigterm as sigterm
from runtime_release import legacy
from runtime_release.core import canonical_bytes, sha256, file_identity, ReleaseError, atomic_write
from runtime_release.operations import OperationEngine, OperationPlan, FakeActionAdapter
from test_runtime_release_first_migration import _WindowsLock


class PersistentGuacTests(unittest.TestCase):
    def setUp(self):
        self.f = sigterm.GuacamoleSigtermTests('test_guacamole_sigterm143_is_separate_native_result')
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        temp = TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve(); self.root.chmod(0o700)
        self.engine = OperationEngine(root=self.root, environment='synthetic', project='synthetic',
            adapter=FakeActionAdapter(), journal_dir=self.root/'journal',
            high_lock_path=self.root/'high.lock', control_lock_path=self.root/'low.lock')
        self.runtime = self.f.runtime; self.runtime.registry = self.root
        self.runtime.plan = OperationPlan(self.f.context['operation_id'], 'deploy', 'synthetic',
            'synthetic', 'target', str(self.root/'target'), 'a'*40,
            metadata={'previous_version_root':str(self.root/'old')})
        self.f.context.update(plan=self.runtime.plan.as_dict(), kind='deploy', status='UNKNOWN',
            phase='UNKNOWN', migration_phase='OLD_DRAINED', high_lock_path=str(self.engine.high_lock_path))
        self.proof = self.root/'journal'/self.f.context['operation_id']/'stop-proofs'/'guacamole.json'
        self.raw = self.proof.with_name('guacamole.events.raw')
        # Ordinary Windows test seam only; Linux must use real flock and fsync.
        if os.name != 'posix':
            for item in (patch('runtime_release.operations.HighMutex', _WindowsLock),
                         patch('runtime_release.core.fsync_directory', lambda path:None)):
                item.start(); self.addCleanup(item.stop)
        window = {'status':'APPROVED','contract':'GOV04','exclusive':True,'environment':'synthetic',
            'operation_id':self.runtime.plan.operation_id,'project':'synthetic',
            'source_commit':legacy.LEGACY_SOURCE,'version_root':str(self.root/'old'),
            'target_source_commit':'a'*40,'target_version_root':str(self.root/'target'),
            'opens_at':self.f.issued.isoformat(),
            'expires_at':(self.f.returned+__import__('datetime').timedelta(hours=24)).isoformat()}
        (self.root/'legacy-maintenance-window.json').write_bytes(canonical_bytes(window))
        (self.root/'legacy-maintenance-window.json').chmod(0o600)

    @contextmanager
    def held(self):
        with self.engine._operation_lock() as high:
            if os.name != 'posix':
                high.kind='high'; high.active=True; high.path=self.engine.high_lock_path
            self.engine._write_journal(self.f.context)
            self.runtime.operation_high=high
            try:yield high
            finally:self.runtime.operation_high=None

    def test_valid_history_survives_empty_fresh_query(self):
        with self.held():
            first=self.f.confirm()
        self.assertIsNotNone(first)
        with self.held():
            resumed=self.f.confirm(payload=b'')
        self.assertIsNotNone(resumed)
        self.assertEqual(resumed['guacamole']['events_source'], 'COLLECTED_DOCKER_EVENTS')
        self.assertEqual(self.f.calls, [])

    def test_worker_unknown_does_not_skip_guac_history_publication(self):
        worker=copy.deepcopy(self.f.stopped); worker['Id']='9'*64
        worker['Config']['Labels']['com.docker.compose.service']='gateway-worker'
        worker['State']['ExitCode']=137
        self.f.intent={'gateway-worker':legacy.container_identity(worker), **self.f.intent}
        self.f.context['migration_effects']['stop-writers']['intent']=self.f.intent
        self.runtime._row=lambda cid:worker if cid==worker['Id'] else self.f.stopped
        with self.held():
            self.assertIsNone(self.f.confirm())
        self.assertTrue(self.raw.is_file())
        self.assertTrue(self.proof.is_file())
        self.assertEqual(self.f.context['migration_effects']['stop-writers']['state'], 'UNKNOWN')

    def fresh(self):
        fixture=PersistentGuacTests('test_valid_history_survives_empty_fresh_query')
        fixture.setUp();self.addCleanup(fixture.doCleanups)
        return fixture

    def test_persistent_history_rejects_binding_raw_identity_and_current_object_drift(self):
        cases=('operation','plan','target','source','intent','issued','returned','native',
               'hash','identity','raw_bytes','replace_raw','duplicate','signal9','over_bytes',
               'restart','CID','image','config','mount','network','finished','OOM')
        for case in cases:
            with self.subTest(case=case):
                f=self.fresh()
                with f.held():self.assertIsNotNone(f.f.confirm())
                record=json.loads(f.proof.read_bytes())
                keys={'operation':'operation_id','plan':'plan_sha256','target':'target_version_root',
                      'source':'target_source_commit','intent':'stop_intent_sha256',
                      'issued':'issued_at','returned':'returned_at','native':'native_return'}
                if case in keys:record['binding'][keys[case]]='wrong'
                elif case=='hash':record['raw']['sha256']='f'*64
                elif case=='identity':record['raw']['identity']['ino']+=1
                elif case=='raw_bytes':f.raw.write_bytes(f.raw.read_bytes()+b' ')
                elif case=='replace_raw':
                    other=f.raw.with_suffix('.new');other.write_bytes(f.raw.read_bytes());other.chmod(0o600);os.replace(other,f.raw)
                elif case in {'duplicate','signal9','over_bytes'}:
                    events=copy.deepcopy(f.f.events)
                    if case=='duplicate':events+=events
                    if case=='signal9':events.insert(1,f.f.event('kill',f.f.finished,signal='9'))
                    raw=b'\n'.join(json.dumps(v).encode() for v in events)+b'\n'
                    if case=='over_bytes':raw+=b' '*300000
                    f.raw.write_bytes(raw);record['raw']={'path':str(f.raw),'sha256':sha256(raw),
                        'bytes':len(raw),'identity':file_identity(f.raw.lstat())}
                elif case=='restart':f.f.stopped['State'].update(Running=True,Status='running',Pid=18)
                elif case=='CID':f.f.stopped['Id']='f'*64
                elif case=='image':f.f.stopped['Image']='sha256:'+'f'*64
                elif case=='config':f.f.stopped['Config']['Env'].append('CHANGED=true')
                elif case=='mount':f.f.stopped['Mounts'][0]['Name']='changed'
                elif case=='network':f.f.stopped['NetworkSettings']['Networks']['synthetic-net']['NetworkID']='f'*64
                elif case=='finished':f.f.stopped['State']['FinishedAt']=f.f.returned.isoformat()
                else:f.f.stopped['State']['OOMKilled']=True
                f.proof.write_bytes(canonical_bytes(record))
                with f.held():self.assertIsNone(f.f.confirm(payload=b''))

    @unittest.skipUnless(os.name=='posix','POSIX private modes and symlinks are verified in isolated Linux')
    def test_private_modes_and_symlink_entities_are_rejected(self):
        for case in ('raw_mode','metadata_mode','raw_symlink','metadata_symlink','directory_mode'):
            with self.subTest(case=case):
                f=self.fresh()
                with f.held():self.assertIsNotNone(f.f.confirm())
                if case=='directory_mode':f.raw.parent.chmod(0o777)
                elif case.endswith('mode'):(f.raw if case=='raw_mode' else f.proof).chmod(0o644)
                else:
                    path=f.raw if case=='raw_symlink' else f.proof
                    target=path.with_suffix('.original');path.rename(target);path.symlink_to(target)
                with f.held():self.assertIsNone(f.f.confirm(payload=b''))

    def test_raw_only_partial_is_rejected_and_post_publish_unknown_can_resume(self):
        for case in ('raw_only','metadata_published'):
            with self.subTest(case=case):
                f=self.fresh()
                def fail_publish(path,raw,**kwargs):
                    if path==f.proof and case=='raw_only':raise ReleaseError('PRIVATE_WRITE_FAILED')
                    atomic_write(path,raw,**kwargs)
                    if path==f.proof:raise ReleaseError('PUBLICATION_UNKNOWN')
                with f.held(),patch.object(legacy,'atomic_write',side_effect=fail_publish):
                    self.assertIsNone(f.f.confirm())
                before=f.raw.read_bytes();metadata=f.proof.read_bytes() if f.proof.exists() else None
                with f.held():result=f.f.confirm(payload=b'')
                self.assertEqual(result is None,case=='raw_only')
                self.assertEqual(f.raw.read_bytes(),before)
                if metadata:self.assertEqual(f.proof.read_bytes(),metadata)
                self.assertEqual(f.f.calls,[])

    def adoption(self):
        """Synthetic PM case authority; files, FD metadata and parsing stay real."""
        company=self.root/'company';company.mkdir(mode=0o700)
        def put(name,value):
            path=company/name
            path.write_bytes(value if isinstance(value,bytes) else canonical_bytes(value));path.chmod(0o600)
            return path
        def oldref(path):return {'path':str(path),'sha256':sha256(path.read_bytes()),'identity':legacy.file_identity(path)}
        raw=put('afterstop-guacamole-events.stdout.private',b'\n'.join(json.dumps(v).encode() for v in self.f.events)+b'\n')
        journal=put('apply-first-journal.private.json',self.f.context)
        unknown=put('apply-first-UNKNOWN-stop-writers.private.json',self.f.context)
        bundle=put('DEF014-PM-CONDITIONAL-EVIDENCE-BUNDLE.private.json',{
            'raw_events':{'guacamole':oldref(raw)},'journal':oldref(journal),'first_UNKNOWN':oldref(unknown),
            'all_seven_actual_stopped':{'guacamole':{'finished_at':self.f.stopped['State']['FinishedAt'],
                                                  'exit_code':143,'oom_killed':False}}})
        rows={}
        for path in (raw,journal,unknown,bundle):
            info=path.lstat();rows[path.name]={'sha256':sha256(path.read_bytes()),'bytes':info.st_size,
                'identity':{k:getattr(info,'st_'+k) for k in ('dev','ino','nlink','size','mtime_ns','ctime_ns','uid','gid','mode')}}
        index=put('COMPANY-PARTIAL-EVIDENCE-INDEX.private.json',{'operation_id':self.runtime.plan.operation_id,'files':rows})
        source=Path(legacy.__file__).resolve().parents[2]
        names=['tools/remoteops.py']+['tools/runtime_release/'+v+'.py' for v in
            ('__init__','core','layout','material','config','locks','owner','operations','application','legacy','cli')]
        files={name:{'path':str(source/name),'sha256':sha256((source/name).read_bytes()),
            'bytes':(source/name).stat().st_size,'identity':file_identity((source/name).lstat())} for name in names}
        effect=self.f.context['migration_effects']['stop-writers']
        binding={'operation_id':self.runtime.plan.operation_id,'plan_sha256':sha256(canonical_bytes(self.f.context['plan'])),
            'target_source_commit':self.runtime.plan.source_commit,'target_version_root':self.runtime.plan.version_root,
            'stop_intent_sha256':sha256(canonical_bytes(self.f.intent)),'native_return':effect['returned'],
            'issued_at':effect['issued_at'],'returned_at':effect['returned_at'],'old_object':self.f.intent['guacamole'],
            'finished_at':self.f.stopped['State']['FinishedAt']}
        record={'schema_version':1,'type':'GOV04_GUAC_SAVED_EVENT_ADOPTION','approved_by':'PM',
            'decision_ref':'synthetic-D119-decision','binding':binding,
            'controller':{'root':str(source),'source_commit':'f'*40,'files':files},
            'bundle':oldref(bundle),'index':oldref(index)}
        decision=put('PM-D119-ADOPTION-DECISION.json',{'schema_version':1,'contract':'D-119',
            'status':'APPROVED','approved_by':'PM','operation_id':self.runtime.plan.operation_id,
            'binding':binding,'controller_source_commit':'f'*40,
            'controller_closure_sha256':sha256(canonical_bytes({name:ref['sha256'] for name,ref in files.items()})),
            'raw_sha256':sha256(raw.read_bytes()),'bundle_sha256':sha256(bundle.read_bytes()),
            'index_sha256':sha256(index.read_bytes())})
        record['pm_decision']={'path':str(decision),'sha256':sha256(decision.read_bytes()),
            'bytes':decision.stat().st_size,'identity':file_identity(decision.lstat())}
        record['decision_ref']='GOV-V2-04K-D119/sha256:'+sha256(decision.read_bytes())
        path=self.root/'journal'/self.runtime.plan.operation_id/'saved-guac-event-adoption.json'
        path.parent.mkdir(mode=0o700,parents=True,exist_ok=True);path.write_bytes(canonical_bytes(record));path.chmod(0o600)
        case={k:binding[k] for k in ('operation_id','plan_sha256','target_source_commit','target_version_root')}
        case.update(raw_sha256=sha256(raw.read_bytes()),bundle_sha256=sha256(bundle.read_bytes()),index_sha256=sha256(index.read_bytes()))
        return path,record,case,raw,index

    def test_approved_case_adopts_saved_raw_without_faking_fresh_query(self):
        path,record,case,raw,index=self.adoption()
        with self.held(),patch.object(legacy,'GUAC_ADOPTION_CASE',case):
            result=self.f.confirm(payload=b'')
        self.assertIsNotNone(result)
        self.assertEqual(result['guacamole']['events_source'],'ADOPTED_SAVED_DOCKER_EVENTS')
        self.assertEqual(self.raw.read_bytes(),raw.read_bytes());self.assertEqual(self.f.calls,[])
        before=self.proof.read_bytes()
        with self.held(),patch.object(legacy,'GUAC_ADOPTION_CASE',case):
            self.assertIsNotNone(self.f.confirm(payload=b''))
        self.assertEqual(self.proof.read_bytes(),before)

    def test_unapproved_foreign_files_wrong_authority_closure_and_index_are_rejected(self):
        cases=('no_authority','wrong_case','wrong_decision','operation','plan','target','source','intent','CID',
               'controller','closure','index','bundle','raw','raw_identity','native','finished',
               'pm_decision','pm_controller','pm_binding')
        for case in cases:
            with self.subTest(case=case):
                f=self.fresh();path,record,authority,raw,index=f.adoption()
                if case=='no_authority':record={'approved_by':'PM','raw':str(raw)}
                elif case=='wrong_case':authority['operation_id']='22222222-2222-2222-2222-222222222222'
                elif case=='wrong_decision':record['approved_by']='operator'
                elif case=='controller':record['controller']['root']=str(f.root)
                elif case=='closure':record['controller']['files'].pop('tools/runtime_release/core.py')
                elif case=='index':index.write_bytes(index.read_bytes()+b' ')
                elif case=='bundle':Path(record['bundle']['path']).write_bytes(b'{}')
                elif case=='raw':raw.write_bytes(raw.read_bytes()+b' ')
                elif case=='raw_identity':
                    replacement=raw.with_suffix('.new');replacement.write_bytes(raw.read_bytes());replacement.chmod(0o600);os.replace(replacement,raw)
                elif case.startswith('pm_'):
                    decision=Path(record['pm_decision']['path']);value=json.loads(decision.read_bytes())
                    if case=='pm_decision':decision.write_bytes(decision.read_bytes()+b' ')
                    else:
                        value['controller_source_commit' if case=='pm_controller' else 'binding']='wrong'
                        decision.write_bytes(canonical_bytes(value))
                        record['pm_decision']={'path':str(decision),'sha256':sha256(decision.read_bytes()),
                            'bytes':decision.stat().st_size,'identity':file_identity(decision.lstat())}
                        record['decision_ref']='GOV-V2-04K-D119/sha256:'+sha256(decision.read_bytes())
                else:
                    key={'operation':'operation_id','plan':'plan_sha256','target':'target_version_root',
                         'source':'target_source_commit','intent':'stop_intent_sha256','CID':'old_object',
                         'native':'native_return','finished':'finished_at'}[case]
                    record['binding'][key]='wrong'
                path.write_bytes(canonical_bytes(record))
                with f.held(),patch.object(legacy,'GUAC_ADOPTION_CASE',authority):
                    self.assertIsNone(f.f.confirm(payload=b''))
                self.assertFalse(f.proof.exists())


if __name__=='__main__': unittest.main()
