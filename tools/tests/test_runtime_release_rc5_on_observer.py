"""One scoped ON observation; external trust/status/worker replies are synthetic."""
import copy,sys,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).parents[1]))
from runtime_release.application import RuntimeApplication
from runtime_release.config import CONTROLLED_CAPABILITY_KEY
from runtime_release.operations import SubprocessActionAdapter,OperationPlan,ActionOutcome
from runtime_release.legacy import MigrationRuntime,SupersessionMigration,D122_OPERATION_ID,SUPERSESSION_CONTRACT
from runtime_release.core import ReleaseError

ROOT=Path('/opt/remote-ops-platform/v0.11.0-rc.5');SOURCE='a60e446f5d46bad32cf2c326b1da2c3d42fab8c6';CHILD='3fc266e8-8a60-435c-b1ec-0833601155d7'

class Rc5OnObserverTests(unittest.TestCase):
    def setUp(self):
        self.plan=OperationPlan(CHILD,'deploy','company-dev','synthetic','revision',version_root=str(ROOT),source_commit=SOURCE)
        self.context={'plan':self.plan.as_dict(),'supersession_contract':SUPERSESSION_CONTRACT,'superseded_operation_id':D122_OPERATION_ID,'admission_before':True,'supersession_phase':'TARGET_VERIFIED','approval_sha256':'synthetic-approved','supersession_effects':{'supersession-enable':{'state':'UNKNOWN','intent':{'version_root':str(ROOT),'source_commit':SOURCE,'revision':'revision'},'returned':{'status':'PASS','code':'ENABLE_CONFIRMED'}}},'worker_staged_receipt':{'object':{'id':'new-worker'},'physical_networks':{'synthetic':'network'},'object_other':None}}
        self.context['worker_staged_receipt']['object']['mounts']=[]
        self.link={'child_operation_id':CHILD,'approval_sha256':'synthetic-approved','target':{'source_commit':SOURCE,'version_root':str(ROOT)}}
        self.app=RuntimeApplication.__new__(RuntimeApplication);self.app.environment='company-dev';self.app.registry_root=Path('/synthetic/registry');self.app._read_supersession_link=lambda old:self.link;self.app.store=SimpleNamespace(read_revision=lambda value:SimpleNamespace());self.app._validate_target_layout=lambda *args:None
        self.adapter=SubprocessActionAdapter(root=ROOT,project='synthetic',control_script=ROOT/'scripts/control',scoped_on_observer=self.app._observe_rc5_on)
        self.adapter.root=ROOT  # Literal POSIX scope is a synthetic host boundary on Windows.
        self.actions=[];self.native=ActionOutcome('PASS','STATUS_OK',fields={'RESULT':'PASS','FENCE_STATE':'CONFIRMED_TRUE'});self.env={CONTROLLED_CAPABILITY_KEY:'true'};self.gate=False;self.worker_error=False;self.gate_trust_error=False
        def control(action,**kw):self.actions.append(action);self.assertEqual(action,'status');return self.native
        self.adapter._control=control
        self.worker={'object':{'id':'new-worker','mounts':[]},'physical_networks':{'synthetic':'network'}}

    def observe(self):
        def trusted(path,**kwargs):
            if self.gate_trust_error and 'proxmox-refresh-control' in str(path):raise ReleaseError('RC5_ON_GATE_UNVERIFIED')
            return path
        def worker(*args,**kwargs):
            if self.worker_error:raise ReleaseError('LEGACY_WORKER_RUNNING_UNVERIFIED')
            return self.worker
        with patch('runtime_release.application._trusted_file',trusted),patch('runtime_release.application._trusted_directory',trusted),patch('runtime_release.application.read_private_json',lambda path:self.context),patch('runtime_release.application.read_ordinary',lambda *args,**kw:b'synthetic env'),patch('runtime_release.application.parse_env',lambda value:self.env),patch('runtime_release.application.os.path.lexists',lambda path:self.gate),patch.object(MigrationRuntime,'__init__',lambda self,*args:None),patch.object(MigrationRuntime,'_service',lambda self,role:{'synthetic':role,'State':{'OOMKilled':False}}),patch.object(MigrationRuntime,'_worker_receipt',worker):
            return self.adapter.observe()

    def test_fresh_ON_observation_and_common_adapter_reconstruction(self):
        for stage in ('TARGET_VERIFIED','ACTIVE_SELECTED','COMPLETE'):
            self.context['supersession_phase']=stage
            observed=self.observe();self.assertEqual(observed.__dict__,{'env_enabled':True,'db_enabled':True,'worker_state':'RUNNING','admission':True,'inflight':False})
            self.assertEqual(self.adapter.last_observation_evidence['admission_basis'],'ENABLED_TRUE_IMPLIES_DRAIN_BLOCKED')
        self.assertEqual(self.actions,['status']*3)
        # Rebuilding an adapter with the same bound factory observer preserves
        # the path used by effect_adapter and completion readback.
        self.adapter=SubprocessActionAdapter(root=ROOT,project='synthetic',control_script=ROOT/'scripts/control',scoped_on_observer=self.app._observe_rc5_on);self.adapter.root=ROOT;self.adapter._control=lambda action,**kw:self.native
        self.assertTrue(self.observe().admission)

    def test_status_env_worker_gate_or_scope_conflict_returns_unknown(self):
        cases=[('status_fail',lambda:setattr(self,'native',ActionOutcome('FAIL','STATUS_UNKNOWN'))),('false_fence',lambda:setattr(self,'native',ActionOutcome('PASS','STATUS_OK',fields={'RESULT':'PASS','FENCE_STATE':'CONFIRMED_FALSE'}))),('ENV_OFF',lambda:self.env.update({CONTROLLED_CAPABILITY_KEY:'false'})),('worker',lambda:setattr(self,'worker_error',True)),('mount',lambda:self.worker['object'].update(mounts=['wrong'])),('physical_network',lambda:self.worker.update(physical_networks={'wrong':'network'})),('gate_exists',lambda:setattr(self,'gate',True)),('gate_untrusted',lambda:setattr(self,'gate_trust_error',True)),('child',lambda:self.link.update(child_operation_id='wrong')),('target',lambda:self.context['plan'].update(source_commit='b'*40)),('phase',lambda:self.context.update(supersession_phase='SERVICES_SWITCHED')),('old_intent',lambda:self.context['supersession_effects']['supersession-enable']['intent'].update(source_commit='b'*40)),('old_return',lambda:self.context['supersession_effects']['supersession-enable']['returned'].update(code='FAIL'))]
        for name,change in cases:
            with self.subTest(name=name):
                self.setUp();change();result=self.observe();self.assertIsNone(result.db_enabled);self.assertIsNone(result.admission);self.assertTrue(result.inflight)

    def test_enable_UNKNOWN_confirm_only_and_legacy_confirmation_consume_same_read(self):
        original=copy.deepcopy(self.context['supersession_effects']['supersession-enable']);self.context['supersession_effects']['supersession-enable']['intent']={'version_root':str(ROOT),'source_commit':SOURCE,'revision':'revision'}
        engine=SimpleNamespace(_write_journal=lambda value:None);runner=SupersessionMigration(engine,{}, {})
        high=SimpleNamespace(assert_valid=lambda:None)
        def forbidden():raise AssertionError('enable replayed')
        receipt=runner._effect(self.context,high,'supersession-enable',self.context['supersession_effects']['supersession-enable']['intent'],forbidden,lambda intent:self.observe().__dict__ if self.observe().db_enabled is True else None)
        self.assertTrue(receipt['db_enabled']);effect=self.context['supersession_effects']['supersession-enable'];self.assertEqual(effect['state'],'CONFIRMED');self.assertEqual(effect['returned'],original['returned'])
        self.assertFalse(any(action!='status' for action in self.actions))

    def test_actual_common_factory_keeps_scoped_observer(self):
        self.app._selected_legacy_layout=None;self.app.material_verifier=lambda root:SimpleNamespace(layout=None)
        descriptor={'python':str(Path('synthetic-python').resolve()),'path':[str(Path('synthetic-bin').resolve())]}
        with patch('runtime_release.application._trusted_directory',lambda p,**kw:p),patch('runtime_release.application._trusted_file',lambda p,**kw:p),patch('runtime_release.application.read_private_json',lambda p,**kw:descriptor),patch('runtime_release.application.read_ordinary',lambda p,**kw:b'synthetic'),patch('runtime_release.config.parse_env',lambda *args,**kw:{'COMPOSE_PROJECT_NAME':'synthetic'}):
            adapter,project=self.app._build_adapter(ROOT)
        self.assertEqual(project,'synthetic');self.assertEqual(adapter.scoped_on_observer,self.app._observe_rc5_on)

    def test_real_worker_receipt_source_health_and_physical_identity(self):
        ext=MigrationRuntime.__new__(MigrationRuntime);ext.plan=self.plan
        row={'Id':'a'*64,'Image':'sha256:'+'b'*64,'Config':{'Labels':{'com.docker.compose.project':'synthetic','com.docker.compose.service':'proxmox-refresh-worker','org.opencontainers.image.revision':SOURCE}},'State':{'Status':'running','Running':True,'Pid':100,'Paused':False,'Restarting':False,'Health':{'Status':'healthy'},'StartedAt':'synthetic-start'},'Mounts':[],'NetworkSettings':{'Networks':{}},'RestartCount':0}
        self.assertEqual(ext._worker_receipt(row,created=False)['source_commit'],SOURCE)
        for name,mutate in [('source',lambda x:x['Config']['Labels'].update({'org.opencontainers.image.revision':'wrong'})),('health',lambda x:x['State']['Health'].update(Status='unhealthy')),('paused',lambda x:x['State'].update(Paused=True)),('PID',lambda x:x['State'].update(Pid=0))]:
            with self.subTest(name=name):
                value=copy.deepcopy(row);mutate(value)
                with self.assertRaises(ReleaseError):ext._worker_receipt(value,created=False)

if __name__=='__main__':unittest.main()
