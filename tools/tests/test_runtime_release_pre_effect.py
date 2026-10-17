"""Direct ordinary scope and one-shot engine tests; company authority is not stubbed in production."""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
from runtime_release.application import RuntimeApplication  # noqa: E402
from runtime_release.cli import main  # noqa: E402
from runtime_release.core import ReleaseError, canonical_bytes, sha256  # noqa: E402
from runtime_release.operations import (  # noqa: E402
    ControlObservation, FakeActionAdapter, OperationEngine, OperationError, OperationPlan,
    SubprocessActionAdapter,
)
from runtime_release import source_material  # noqa: E402
from runtime_release.config import RUNTIME_ROLE_NAMES  # noqa: E402


class BeforeReceiptTests(unittest.TestCase):
    """Real formal before -> real approval consumer; material/H/IO are seams."""

    def formal_before(self, plan):
        adapter = SubprocessActionAdapter(root=plan.version_root,project=plan.project,
            control_script=Path(plan.version_root)/'scripts/proxmox-refresh-control.sh')
        def read(path, **kwargs):
            return (b'[{"image":"fixture-image","image_id":"fixture-id"}]'
                if str(path).endswith('MANIFEST.json') else b'fixture')
        def run(argv, **kwargs):
            if argv[1:3] == ['image','inspect']:
                return SimpleNamespace(returncode=0,stdout='fixture-id\n')
            if argv[1:3] == ['volume','inspect']:
                return SimpleNamespace(returncode=0,stdout='fixture-volume\n')
            role=kwargs['env']['FE012_21_HOST_ROLE']
            return SimpleNamespace(returncode=0,stdout=(
                'FE012_21_PREFLIGHT=PASS MODE=SERVICE SCOPE=HOST_SCHEMA ROLE='+role+'\n').encode())
        rendered={'services':{role:{} for role in RUNTIME_ROLE_NAMES},
                  'volumes':{'data':{'name':'fixture-volume'}}}
        with patch('runtime_release.material.verify_release'), patch(
            'runtime_release.operations.read_ordinary',side_effect=read), patch(
            'runtime_release.config.parse_env',return_value={}), patch(
            'runtime_release.config.SubprocessComposeRenderer') as renderer, patch(
            'runtime_release.config.validate_rendered_runtime_secrets'), patch(
            'runtime_release.operations.subprocess.run',side_effect=run) as transport:
            renderer.return_value.render_json.return_value=rendered
            before=adapter.validate_deployment(plan,'before')
        self.assertEqual(before.status,'PASS')
        self.assertEqual(transport.call_count,4)  # image, volume, backend H, gateway H
        self.assertIs(before.fields['retained_data_verified'],False)
        return before

    def fixture(self, root):
        scope=source_material.RC4_PRE_EFFECT_SCOPE
        plan=OperationPlan(scope['operation_id'],'deploy',scope['environment'],
            'synthetic',scope['target_revision'],version_root=scope['target_root'],
            source_commit=scope['target_source'],base_revision=scope['base_revision'],
            services=('api','sync-worker','revoke-worker','proxmox-refresh-worker',
                'frontend','gateway','gateway-worker','guacamole'),need_drain=('pve',),
            metadata={'profile':'ordinary','previous_version_root':scope['source_root'],
                      'previous_source_commit':scope['source_source']})
        engine=OperationEngine(root=root,environment=scope['environment'],project='synthetic',
            adapter=FakeActionAdapter(),journal_dir=root/'journal',
            high_lock_path=root/'high.lock',control_lock_path=root/'low.lock')
        # The consumer's prefix only string-compares these production paths;
        # keep POSIX spelling when this narrow test runs on Windows.
        app=SimpleNamespace(environment=scope['environment'],registry_root=scope['registry_root'],
            version_root=scope['target_root'],engine=engine)
        context=engine._initial_context(plan)
        context.update(status='UNKNOWN',phase='UNKNOWN',detail='CONTROL_STATE_UNKNOWN',
                       precondition_receipt=dict(self.formal_before(plan).fields))
        approval={'version':1,'approved_by':'PM','contract':source_material.RC4_PRE_EFFECT_CONTRACT,
            'operation_id':plan.operation_id,'plan_sha256':sha256(canonical_bytes(plan.as_dict())),
            'history':{'original_unknown':{'fixture_history_sentinel':True}}}
        return app,context,approval

    def consume(self, app, context, approval, history):
        with patch('runtime_release.application._trusted_file',side_effect=lambda p,**kw:p), patch(
            'runtime_release.source_material.read_ordinary',return_value=canonical_bytes(approval)), patch(
            'runtime_release.source_material.verify_pre_effect_file',side_effect=history) as reader:
            try:
                return source_material.verify_rc4_pre_effect_approval(app,context,Path('/fixture/approval'))
            finally:
                self.history_calls=reader.call_count

    def test_formal_before_false_and_old_all_true_reach_actual_history_consumer(self):
        class HistoryReached(Exception):pass
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);app,context,approval=self.fixture(root)
            for retained in (False,True):
                with self.subTest(retained=retained):
                    context['precondition_receipt']['retained_data_verified']=retained
                    original=canonical_bytes(context)
                    with self.assertRaises(HistoryReached):
                        self.consume(app,context,approval,HistoryReached)
                    self.assertEqual(self.history_calls,1)
                    self.assertEqual(canonical_bytes(context),original)
                    self.assertEqual(list(root.iterdir()),[])

    def test_invalid_receipts_and_possible_effect_rejected_before_history_or_reservation(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);app,context,approval=self.fixture(root)
            cases=[]
            for key in ('source_verified','schema_verified','dependencies_verified','images_verified','healthy'):
                cases.extend([(key,False),(key,1)])
            cases.extend([('retained_data_verified',0),('retained_data_verified','false'),
                          ('retained_data_verified',None),('unknown_field',False),('unknown_field',True),
                          ('missing_source',None),('possible_effect',True)])
            for key,value in cases:
                with self.subTest(key=key,value=value):
                    changed=json.loads(json.dumps(context))
                    if key=='possible_effect':changed['admission_before']=True
                    elif key=='missing_source':changed['precondition_receipt'].pop('source_verified')
                    else:changed['precondition_receipt'][key]=value
                    original=canonical_bytes(changed)
                    with self.assertRaisesRegex(ReleaseError,'PRE_EFFECT_DEPLOY_NOT_PRE_EFFECT'):
                        self.consume(app,changed,approval,AssertionError('history must not be read'))
                    self.assertEqual(self.history_calls,0)
                    self.assertEqual(canonical_bytes(changed),original)
                    self.assertEqual(list(root.iterdir()),[])


class ScopeTests(unittest.TestCase):
    def facade(self):
        app = object.__new__(RuntimeApplication)
        app.owner_controller = None
        app.environment = 'synthetic'
        app.store = SimpleNamespace(current=lambda:SimpleNamespace(revision='old'),
            read_revision=lambda name:SimpleNamespace(revision=name,pve_host_mapping={},
                source=SimpleNamespace(version_root='/synthetic/old',source_commit='a'*40)))
        app._validate_target_layout = lambda *_args:None
        return app

    def test_real_plan_projection_config_schema_ordinary_and_legacy(self):
        for kind,metadata,bound in [('config',{},True),('deploy',{'schema_transition':{'version':1}},True),
                ('deploy',{'profile':'ordinary'},True),('deploy',{'profile':'legacy-migrate'},False)]:
            with self.subTest(kind=kind,metadata=metadata):
                app=self.facade();adapter=SimpleNamespace(root=Path('/synthetic/target'),project='synthetic')
                app._injected_adapter=adapter
                plan=OperationPlan('11111111-1111-4111-8111-111111111111',kind,'synthetic','synthetic','new',
                    version_root='/synthetic/target',source_commit='b'*40,base_revision='old',metadata=metadata)
                app._target_adapter(plan)
                self.assertEqual(hasattr(adapter,'config_operation_plan'),bound)
                if bound:
                    expected=plan.as_dict();expected['kind']='config'
                    self.assertEqual(adapter.config_operation_plan.as_dict(),expected)

    def test_bound_target_scope_reaches_native_status_for_on_and_off(self):
        class Reached(Exception):pass
        for value in ('true','false'):
            with self.subTest(value=value):
                app=self.facade()
                def control(*_args,**_kwargs):raise Reached()
                adapter=SimpleNamespace(root=Path('/synthetic/target'),project='synthetic',_control=control)
                app._injected_adapter=adapter
                plan=OperationPlan('11111111-1111-4111-8111-111111111111','deploy','synthetic','synthetic','new',
                    version_root=str(adapter.root),source_commit='b'*40,base_revision='old',metadata={'profile':'ordinary'})
                app._target_adapter(plan)
                with patch('runtime_release.application._trusted_file',side_effect=lambda path,**kw:path),patch(
                    'runtime_release.application.read_ordinary',return_value=b'synthetic'),patch(
                    'runtime_release.application.parse_env',return_value={'APP_PROXMOX_BACKGROUND_REFRESH_ENABLED':value}):
                    with self.assertRaises(Reached):app._observe_config_control(adapter)

    def test_current_or_project_drift_rejected_before_status(self):
        for drift in ('current','project','root'):
            with self.subTest(drift=drift):
                app=self.facade();calls=[]
                adapter=SimpleNamespace(root=Path('/synthetic/target'),project='synthetic',_control=lambda *a,**kw:calls.append(a))
                app._injected_adapter=adapter
                plan=OperationPlan('11111111-1111-4111-8111-111111111111','deploy','synthetic','synthetic','new',
                    version_root=str(adapter.root),source_commit='b'*40,base_revision='old',metadata={'profile':'ordinary'})
                app._target_adapter(plan)
                if drift=='current':app.store.current=lambda:SimpleNamespace(revision='unrelated')
                if drift=='project':adapter.project='other'
                if drift=='root':adapter.root=Path('/synthetic/other')
                self.assertIsNone(app._observe_config_control(adapter).admission)
                self.assertEqual(calls,[])

    def test_cli_explicit_flag_and_option_conflict(self):
        requests=[]
        def factory(**kwargs):return SimpleNamespace(execute=lambda request:requests.append(request) or {'status':'UNKNOWN'})
        args=['--environment','synthetic','deploy','resume','--operation-id','11111111-1111-4111-8111-111111111111',
              '--pre-effect-deploy-approval','/synthetic/approval.json']
        self.assertEqual(main(args,application_factory=factory,stdout=io.StringIO()),0)
        self.assertEqual(requests[0]['pre_effect_deploy_approval'],Path('/synthetic/approval.json'))
        app=self.facade();app._ensure_runtime=lambda:None
        with self.assertRaisesRegex(ReleaseError,'PRE_EFFECT_DEPLOY_OPTION_CONFLICT'):
            app.resume('11111111-1111-4111-8111-111111111111',restore_source=True,
                       pre_effect_deploy_approval=Path('/synthetic/approval.json'))

    def test_off_retained_old_worker_cannot_satisfy_target_identity(self):
        # Recipe/material/transport seams stop at the unchanged explicit
        # worker source/root guards. No OFF preparation is introduced.
        for drift in ('source', 'root', 'compose'):
            with self.subTest(drift=drift):
                app = self.facade()
                app.registry_root = Path('/synthetic/registry')
                worker = {'State': {'Status': 'exited', 'Running': False,
                    'Pid': 0, 'OOMKilled': False}, 'Config': {
                    'Env': ['APP_PROXMOX_BACKGROUND_REFRESH_ENABLED=true'],
                    'Labels': {'org.opencontainers.image.revision': 'b'*40,
                        'com.docker.compose.project.working_dir': '/synthetic/target',
                        'com.docker.compose.project.config_files': '/synthetic/target/docker-compose.yml'}}}
                labels = worker['Config']['Labels']
                labels[{'source': 'org.opencontainers.image.revision',
                    'root': 'com.docker.compose.project.working_dir',
                    'compose': 'com.docker.compose.project.config_files'}[drift]] = 'old'
                external = SimpleNamespace(_service=lambda role: {},
                    _worker_ids=lambda: ['worker'], _row=lambda cid: worker,
                    rendered=lambda: {'services': {'proxmox-refresh-worker': {'image': 'target'}}},
                    reader=SimpleNamespace(run=lambda argv: b'[{"Id":"image"}]'))
                adapter = SimpleNamespace(root=Path('/synthetic/target'), project='synthetic',
                    _control=lambda *a, **kw: SimpleNamespace(status='PASS',code='STATUS_OK',
                        fields={'RESULT':'PASS','FENCE_STATE':'CONFIRMED_FALSE'}))
                app._injected_adapter = adapter
                plan = OperationPlan('11111111-1111-4111-8111-111111111111',
                    'deploy','synthetic','synthetic','new',version_root=str(adapter.root),
                    source_commit='b'*40,base_revision='old',metadata={'profile':'ordinary'})
                app._target_adapter(plan)
                def read(path, **kwargs):
                    return (b'[{"image":"target","image_id":"image"}]'
                        if str(path).endswith('MANIFEST.json') else b'synthetic')
                with patch('runtime_release.application._trusted_file',side_effect=lambda p,**kw:p), patch(
                    'runtime_release.application.read_ordinary',side_effect=read), patch(
                    'runtime_release.application.parse_env',return_value={'APP_PROXMOX_BACKGROUND_REFRESH_ENABLED':'false'}), patch(
                    'runtime_release.legacy.MigrationRuntime',return_value=external), patch(
                    'runtime_release.legacy.validate_container') as recipe:
                    observed = app._observe_config_control(adapter)
                recipe.assert_called_once()
                self.assertIsNone(observed.admission)
                self.assertTrue(observed.inflight)


@unittest.skipUnless(os.name=='posix','real journal durability and flock require POSIX')
class EngineTests(unittest.TestCase):
    def fixture(self,root):
        class Adapter(FakeActionAdapter):
            broken=True
            def observe(self):
                if self.broken:return ControlObservation(None,None,None,None,True)
                return super().observe()
        adapter=Adapter(db_enabled=True,env_enabled=True)
        validated=[]
        def validator(context,path,high):
            high.assert_valid();validated.append(path)
            self.assertEqual(context['detail'],'CONTROL_STATE_UNKNOWN')
            self.assertIsNone(context['admission_before'])
            self.assertFalse(any(x in adapter.calls for x in ('disable','enable','up')))
            return {'approval_sha256':'c'*64,'contract':'C2_RC4_PRE_EFFECT_DEPLOY_CONTINUATION_V1'}
        engine=OperationEngine(root=root,environment='synthetic',project='synthetic',adapter=adapter,
            high_lock_path=root/'high.lock',control_lock_path=root/'low.lock',pre_effect_validator=validator)
        plan=engine.plan_deployment(target_revision='new',version_root=str(root/'target'),source_commit='b'*40,
            base_revision='old',services=('api','proxmox-refresh-worker'),need_drain=('pve',),metadata={'profile':'ordinary'})
        first=engine.apply(plan);self.assertEqual(first.status,'UNKNOWN')
        original=engine._journal_path(plan.operation_id).read_bytes();adapter.broken=False
        return engine,adapter,plan,original,validated

    def test_once_complete_default_no_reentry_and_original_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            engine,adapter,plan,original,validated=self.fixture(Path(directory))
            before=list(adapter.calls);self.assertEqual(engine.resume(plan.operation_id).status,'UNKNOWN')
            self.assertEqual([x for x in adapter.calls if x in ('disable','enable','up')],[])
            result=engine.resume(plan.operation_id,pre_effect_approval=Path('/synthetic/approval'))
            self.assertEqual(result.status,'COMPLETE')
            self.assertEqual([x for x in adapter.calls if x in ('disable','enable','up')],['disable','up','enable'])
            reservation=engine.journal_dir/plan.operation_id/'pre-effect-deploy-continuation'
            self.assertEqual((reservation/'original-unknown.json').read_bytes(),original)
            self.assertTrue((reservation/'intent.json').is_file())
            self.assertEqual(len(validated),1)
            with self.assertRaisesRegex(OperationError,'PRE_EFFECT_DEPLOY_RESERVED'):
                engine.resume(plan.operation_id,pre_effect_approval=Path('/synthetic/approval'))
            engine.resume(plan.operation_id)
            self.assertEqual(adapter.calls.count('disable'),1)
            self.assertEqual(adapter.calls.count('enable'),1)
            self.assertEqual(adapter.calls.count('up'),1)

    def test_half_reservation_and_post_reservation_loss_never_reenter(self):
        for failure in ('half','lost-up'):
            with self.subTest(failure=failure),tempfile.TemporaryDirectory() as directory:
                engine,adapter,plan,original,validated=self.fixture(Path(directory))
                reservation=engine.journal_dir/plan.operation_id/'pre-effect-deploy-continuation'
                if failure=='half':reservation.mkdir(parents=True,mode=0o700)
                else:
                    adapter.fail_unknown_on_service=True
                    self.assertEqual(engine.resume(plan.operation_id,pre_effect_approval=Path('/synthetic/approval')).status,'UNKNOWN')
                effects=[x for x in adapter.calls if x in ('disable','enable','up')]
                with self.assertRaisesRegex(OperationError,'PRE_EFFECT_DEPLOY_RESERVED'):
                    engine.resume(plan.operation_id,pre_effect_approval=Path('/synthetic/approval'))
                engine.resume(plan.operation_id)
                self.assertEqual([x for x in adapter.calls if x in ('disable','enable','up')],effects)

    def test_failed_fresh_guard_does_not_reserve_or_mutate_original(self):
        with tempfile.TemporaryDirectory() as directory:
            engine,adapter,plan,original,_validated=self.fixture(Path(directory))
            def refuse(*args):raise ReleaseError('PRE_EFFECT_DEPLOY_SOURCE_NOT_ON')
            engine.pre_effect_validator=refuse
            with self.assertRaisesRegex(ReleaseError,'PRE_EFFECT_DEPLOY_SOURCE_NOT_ON'):
                engine.resume(plan.operation_id,pre_effect_approval=Path('/synthetic/approval'))
            self.assertEqual(engine._journal_path(plan.operation_id).read_bytes(),original)
            self.assertFalse((engine.journal_dir/plan.operation_id/'pre-effect-deploy-continuation').exists())
            self.assertEqual([x for x in adapter.calls if x in ('disable','enable','up')],[])

    def test_two_callers_only_one_enters(self):
        with tempfile.TemporaryDirectory() as directory:
            engine,adapter,plan,_original,_validated=self.fixture(Path(directory))
            entered=threading.Event();release=threading.Event();real_up=adapter.up
            def up(*args,**kwargs):
                entered.set();self.assertTrue(release.wait(5));return real_up(*args,**kwargs)
            adapter.up=up
            def resume():
                try:return engine.resume(plan.operation_id,pre_effect_approval=Path('/synthetic/approval')).status
                except ReleaseError as exc:return exc.code
            with ThreadPoolExecutor(max_workers=2) as pool:
                first=pool.submit(resume);self.assertTrue(entered.wait(5))
                second=pool.submit(resume)
                try:second_value=second.result(2)
                finally:release.set()
                self.assertNotEqual(second_value,'COMPLETE')
                self.assertEqual(first.result(5),'COMPLETE')
            self.assertEqual(adapter.calls.count('disable'),1)
            self.assertEqual(adapter.calls.count('up'),1)
            self.assertEqual(adapter.calls.count('enable'),1)


if __name__=='__main__':unittest.main()
