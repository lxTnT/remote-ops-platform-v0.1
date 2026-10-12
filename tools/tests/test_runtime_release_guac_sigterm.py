"""D-117: actual stop consumer; only Docker process replies are synthetic."""
import copy
import io
import json
import os
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).parents[1]))
from runtime_release import legacy
from test_runtime_release_actual_repair import row
from runtime_release.operations import OperationEngine, OperationPlan, FakeActionAdapter
from runtime_release.core import ReleaseError, read_private_json, canonical_bytes
from test_runtime_release_first_migration import _WindowsLock


class EventProcess:
    def __init__(self, payload, code=0):
        self.stdout = io.BytesIO(payload)
        self.code = code
    def wait(self, timeout=None): return self.code
    def kill(self): self.code = -9


class GuacamoleSigtermTests(unittest.TestCase):
    def setUp(self):
        self.before = row()
        self.before['Config']['Labels']['com.docker.compose.service'] = 'guacamole'
        self.before['Config']['Cmd'] = None
        self.intent = {'guacamole': legacy.container_identity(self.before)}
        self.stopped = copy.deepcopy(self.before)
        self.issued = datetime.now(timezone.utc) - timedelta(seconds=5)
        self.finished = self.issued + timedelta(seconds=1)
        self.returned = self.issued + timedelta(seconds=2)
        self.stopped['State'].update(Status='exited', Running=False, Pid=0,
            ExitCode=143, OOMKilled=False, FinishedAt=self.finished.isoformat())
        self.runtime = legacy.MigrationRuntime.__new__(legacy.MigrationRuntime)
        self.runtime._row = lambda cid: self.stopped
        self.runtime.reader = SimpleNamespace(env={'PATH':'synthetic', 'HOME':'/root'})
        self.context = {'operation_id':'11111111-1111-1111-1111-111111111111',
            'migration_effects':{'stop-writers':{'state':'UNKNOWN','intent':self.intent,
                'issued_at':self.issued.isoformat(),'returned_at':self.returned.isoformat(),
                'returned':{'status':'PASS','code':'LEGACY_WRITERS_STOPPED'}}}}
        self.runtime.operation_context = self.context
        temp=TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.root=Path(temp.name).resolve();self.root.chmod(0o700)
        self.runtime.registry=self.root
        self.runtime.plan=OperationPlan(self.context['operation_id'],'deploy','synthetic','synthetic',
            'target',str(self.root/'target'),'a'*40,metadata={'previous_version_root':str(self.root/'old')})
        self.engine=OperationEngine(root=self.root,environment='synthetic',project='synthetic',
            adapter=FakeActionAdapter(),journal_dir=self.root/'journal',
            high_lock_path=self.root/'high.lock',control_lock_path=self.root/'low.lock')
        self.context.update(plan=self.runtime.plan.as_dict(),high_lock_path=str(self.engine.high_lock_path))
        window={'status':'APPROVED','contract':'GOV04','exclusive':True,'environment':'synthetic',
            'operation_id':self.context['operation_id'],'project':'synthetic',
            'source_commit':legacy.LEGACY_SOURCE,'version_root':str(self.root/'old'),
            'target_source_commit':'a'*40,'target_version_root':str(self.root/'target'),
            'opens_at':self.issued.isoformat(),'expires_at':(self.returned+timedelta(hours=24)).isoformat()}
        (self.root/'legacy-maintenance-window.json').write_bytes(canonical_bytes(window))
        (self.root/'legacy-maintenance-window.json').chmod(0o600)
        if os.name!='posix':
            for item in (patch('runtime_release.operations.HighMutex',_WindowsLock),
                         patch('runtime_release.core.fsync_directory',lambda path:None)):
                item.start();self.addCleanup(item.stop)
        self.events = [self.event('kill', self.issued + timedelta(milliseconds=50), signal='15'),
            self.event('die', self.finished + timedelta(milliseconds=10), exitCode='143'),
            self.event('stop', self.finished + timedelta(milliseconds=20))]
    def event(self, action, when, **attributes):
        ns=int(when.replace(microsecond=0).timestamp())*10**9+when.microsecond*1000
        return {'Type':'container','Action':action,'Actor':{'ID':self.before['Id'],
            'Attributes':attributes},'time':ns//10**9,'timeNano':ns}
    def confirm(self, events=None, payload=None, code=0):
        if payload is None:
            payload=b'\n'.join(json.dumps(v).encode() for v in (self.events if events is None else events))+b'\n'
        self.calls=[]
        def launch(argv, **kwargs):
            self.calls.append(argv)
            return EventProcess(payload, code)
        with patch.object(legacy.subprocess, 'Popen', side_effect=launch):
            if getattr(getattr(self.runtime,'operation_high',None),'active',False):
                return self.runtime.confirm_stopped(self.intent)
            with self.engine._operation_lock() as high:
                if os.name!='posix':high.kind='high';high.active=True;high.path=self.engine.high_lock_path
                self.runtime.operation_high=high
                self.engine._write_journal(self.runtime.operation_context)
                try:return self.runtime.confirm_stopped(self.intent)
                finally:self.runtime.operation_high=None
    def test_guacamole_sigterm143_is_separate_native_result(self):
        result=self.confirm()
        self.assertIsNotNone(result)
        receipt=result['guacamole']
        self.assertEqual(receipt['exit_code'],143)
        self.assertEqual(receipt['signal'],15)
        self.assertEqual(receipt['type'],'SIGTERM_EXIT_CONFIRMED')
        self.assertFalse(receipt['normal_exit'])
        self.assertTrue(receipt['expected_sigterm'])
        self.assertNotIn('conditional_accepted',receipt)
        self.assertNotIn('defect_status',receipt)
        self.assertIsNot(receipt.get('graceful'),True)
        self.assertEqual(len(self.calls),1)
        self.assertIn('container='+self.before['Id'],self.calls[0])
    def test_other_roles_143_and_guacamole137_rejected(self):
        self.stopped['State']['ExitCode']=137
        self.assertIsNone(self.confirm())
        self.stopped['State']['ExitCode']=143
        self.intent={'api':self.intent['guacamole']}
        self.assertIsNone(self.confirm())
    def test_issued_unknown_effect_confirms_same_uuid_without_stop_replay(self):
        with TemporaryDirectory() as directory:
            root=Path(directory)
            engine=OperationEngine(root=root,environment='synthetic',project='synthetic',
                adapter=FakeActionAdapter(),journal_dir=root/'journal',
                high_lock_path=root/'high.lock',control_lock_path=root/'low.lock')
            context=self.context
            context.update(kind='deploy',status='UNKNOWN',phase='UNKNOWN',
                high_lock_path=str(engine.high_lock_path))
            self.runtime.registry=root
            (root/'legacy-maintenance-window.json').write_bytes((self.root/'legacy-maintenance-window.json').read_bytes())
            (root/'legacy-maintenance-window.json').chmod(0o600)
            patches=[]
            if os.name!='posix':
                patches=[patch('runtime_release.operations.HighMutex',_WindowsLock),
                    patch('runtime_release.core.fsync_directory',lambda path:None)]
            for item in patches:item.start();self.addCleanup(item.stop)
            def forbidden():self.fail('same UUID UNKNOWN must not issue another stop')
            with engine._operation_lock() as high:
                if os.name!='posix':high.kind='high';high.active=True;high.path=engine.high_lock_path
                self.runtime.operation_high=high
                with self.assertRaises(ReleaseError):
                    legacy.FirstMigration(engine)._effect(context,high,'stop-writers',self.intent,
                        forbidden,lambda intent:self.confirm(payload=b''))
            first=root/'journal'/context['operation_id']/'UNKNOWN-stop-writers.json'
            raw=first.read_bytes()
            fresh=read_private_json(root/'journal'/(context['operation_id']+'.json'))
            self.runtime.operation_context=fresh
            with engine._operation_lock() as high:
                if os.name!='posix':high.kind='high';high.active=True;high.path=engine.high_lock_path
                self.runtime.operation_high=high
                legacy.FirstMigration(engine)._effect(fresh,high,'stop-writers',self.intent,
                    forbidden,lambda intent:self.confirm())
            self.assertEqual(fresh['migration_effects']['stop-writers']['state'],'CONFIRMED')
            self.assertEqual(first.read_bytes(),raw)
            self.assertFalse(fresh['migration_effects']['stop-writers']['receipt']['guacamole']['normal_exit'])
    def test_real_event_process_pipe_is_bounded_and_timeout_is_unknown(self):
        original=subprocess.Popen
        processes=[]
        for mode in ('bytes','timeout'):
            with self.subTest(mode=mode):
                def launch(argv,**kwargs):
                    code="import sys;sys.stdout.buffer.write(b' '*400000)" if mode=='bytes' else 'import time;time.sleep(2)'
                    process=original([sys.executable,'-I','-B','-c',code],stdin=kwargs['stdin'],
                        stdout=kwargs['stdout'],stderr=kwargs['stderr'])
                    processes.append(process)
                    if mode=='timeout':
                        wait=process.wait
                        process.wait=lambda timeout=None:wait(timeout=min(timeout,0.1))
                    return process
                with patch.object(legacy.subprocess,'Popen',side_effect=launch):
                    self.assertIsNone(self.runtime._guacamole_events(self.before['Id'],
                        self.issued.isoformat(),self.returned.isoformat()))
        self.assertTrue(all(process.poll() is not None for process in processes))
        self.assertTrue(all(process.stdout.closed for process in processes))
    def test_object_restart_during_event_read_is_not_confirmed(self):
        calls=[]
        def inspect(cid):
            value=copy.deepcopy(self.stopped);calls.append(cid)
            if len(calls)>1:value['State'].update(Status='running',Running=True,Pid=18)
            return value
        self.runtime._row=inspect
        self.assertIsNone(self.confirm())
        self.assertEqual(len(calls),2)
    def test_event_native_state_identity_and_window_counterexamples(self):
        original=copy.deepcopy(self.events)
        for case in ('missing','sig9','oom_event','unknown_signal','double_sequence',
                     'restart','old','wrong_cid','die_code','reversed','malformed',
                     'over_bytes','over_count','native_unknown','native_fail','oom',
                     'running','source','config','finished_outside','wrong_operation'):
            with self.subTest(case=case):
                events=copy.deepcopy(original);payload=None;code=0
                before=copy.deepcopy(self.stopped);context=copy.deepcopy(self.context)
                if case=='missing': events=[]
                elif case=='sig9': events.insert(1,self.event('kill',self.finished,signal='9'))
                elif case=='oom_event': events.insert(1,self.event('oom',self.finished))
                elif case=='unknown_signal': events[0]['Actor']['Attributes']['signal']='2'
                elif case=='double_sequence': events=events+events
                elif case=='restart': events.append(self.event('start',self.finished))
                elif case=='old': events[0]=self.event('kill',self.issued-timedelta(seconds=1),signal='15')
                elif case=='wrong_cid': events[0]['Actor']['ID']='f'*64
                elif case=='die_code': events[1]['Actor']['Attributes']['exitCode']='0'
                elif case=='reversed': events[1]['timeNano']=events[0]['timeNano']-1
                elif case=='malformed': payload=b'{broken}\n'
                elif case=='over_bytes': payload=b' '*300000
                elif case=='over_count': events=events*100
                elif case=='native_unknown': context['migration_effects']['stop-writers']['returned']['status']='UNKNOWN'
                elif case=='native_fail': code=1
                elif case=='oom': before['State']['OOMKilled']=True
                elif case=='running': before['State'].update(Running=True,Pid=18)
                elif case=='source': before['Config']['Labels']['org.opencontainers.image.revision']='f'*40
                elif case=='config': before['Config']['Env'].append('UNAPPROVED=value')
                elif case=='finished_outside': before['State']['FinishedAt']=(self.returned+timedelta(seconds=1)).isoformat()
                else: context['operation_id']='22222222-2222-2222-2222-222222222222'
                self.stopped=before;self.runtime.operation_context=context
                self.assertIsNone(self.confirm(events,payload,code))
                self.stopped=copy.deepcopy(self.before)
                self.stopped['State'].update(Status='exited',Running=False,Pid=0,ExitCode=143,
                    OOMKilled=False,FinishedAt=self.finished.isoformat())
                self.runtime.operation_context=self.context


if __name__=='__main__': unittest.main()
