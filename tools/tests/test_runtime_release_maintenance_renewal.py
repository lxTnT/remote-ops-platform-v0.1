"""R1/R2 actual predicates and effect boundary; external actions are synthetic."""
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0,str(Path(__file__).parents[1]))
from runtime_release.core import ReleaseError
from runtime_release.legacy import SupersessionMigration


class MaintenanceBoundaryTests(unittest.TestCase):
    def fixture(self, expired=False):
        now=datetime.now(timezone.utc)
        plan=SimpleNamespace(environment='synthetic',project='actual-project',operation_id='child',
                             source_commit='b'*40,version_root='/synthetic/new')
        approval={'environment':plan.environment,'project':plan.project,'supersession_id':plan.operation_id,
                  'target':{'source_commit':plan.source_commit,'version_root':plan.version_root}}
        approval['maintenance_window']={'status':'APPROVED','contract':'GOV04','exclusive':True,
            'environment':plan.environment,'project':plan.project,'operation_id':plan.operation_id,
            'target_source_commit':plan.source_commit,'target_version_root':plan.version_root,
            'opens_at':(now-timedelta(hours=1)).isoformat(),
            'expires_at':(now+timedelta(minutes=-1 if expired else 10)).isoformat()}
        engine=SimpleNamespace(_context_plan=lambda context:plan,_write_journal=lambda context:None)
        runner=SupersessionMigration(engine,approval,{'plan':{'environment':plan.environment,'project':plan.project}})
        return runner,plan,SimpleNamespace(assert_valid=lambda:None)

    def test_replace_and_start_expired_remain_not_issued(self):
        for effect in ('supersession-replace-writers','supersession-start-writers'):
            runner,plan,high=self.fixture(expired=True);calls=[];context={'supersession_effects':{}}
            with self.assertRaisesRegex(ReleaseError,'LEGACY_WINDOW_INVALID'):
                runner._effect(context,high,effect,{},lambda:calls.append('action'),lambda value:{},lambda:None)
            self.assertEqual(calls,[])
            self.assertEqual(context['supersession_effects'][effect]['state'],'NOT_ISSUED')

    def test_window_expires_during_before_no_action(self):
        runner,plan,high=self.fixture();context={'supersession_effects':{}};calls=[]
        def before():
            runner.approval['maintenance_window']['expires_at']=(datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat()
        with self.assertRaisesRegex(ReleaseError,'LEGACY_WINDOW_INVALID'):
            runner._effect(context,high,'supersession-start-writers',{},lambda:calls.append('action'),lambda value:{},before)
        self.assertEqual(calls,[])
        self.assertEqual(context['supersession_effects']['supersession-start-writers']['state'],'NOT_ISSUED')

    def test_window_and_approval_must_bind_actual_plan_and_preparation(self):
        for field,value in (('project','wrong-project'),('environment','wrong-env')):
            runner,plan,high=self.fixture();runner.approval[field]=value;runner.approval['maintenance_window'][field]=value
            self.assertFalse(runner._maintenance_window(plan))
            self.assertFalse(runner._maintenance_window(None))
        for field,value in (('operation_id','other'),('source_commit','c'*40),('version_root','/synthetic/other')):
            runner,plan,high=self.fixture();setattr(plan,field,value)
            self.assertFalse(runner._maintenance_window(plan))

    def test_unknown_confirm_is_allowed_after_expiry_and_preserves_authority(self):
        runner,plan,high=self.fixture(expired=True)
        authority={'kind':'INLINE','approval_sha256':'a'*64}
        effect={'state':'UNKNOWN','intent':{},'maintenance_authority':authority}
        context={'supersession_effects':{'supersession-start-writers':effect}}
        receipt=runner._effect(context,high,'supersession-start-writers',{},
            lambda:self.fail('replayed action'),lambda value:{'confirmed':True},lambda:self.fail('before repeated'))
        self.assertEqual(receipt,{'confirmed':True})
        self.assertEqual(effect['maintenance_authority'],authority)


if __name__=='__main__':
    unittest.main()
