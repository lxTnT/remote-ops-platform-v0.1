"""Real MySQL production predicate results -> existing receipt/fresh consumer.

The authorized harness supplies immutable MySQL output; other business facts
remain the explicitly synthetic external seam of ConditionalStopTests.
"""
from __future__ import annotations
import ast
import hashlib
import importlib
import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).parents[1]))
from runtime_release import legacy
from runtime_release.core import ReleaseError,canonical_bytes
from runtime_release.operations import OperationEngine,FakeActionAdapter


TABLE_TERMINALS={'guacamole_revoke_outbox':'SUCCEEDED',
                 'file_transfer_outbox':'DELIVERED','gateway_event_outbox':'DELIVERED'}


def production_queries(raw):
    tree=ast.parse(raw)
    runtime=next(node for node in tree.body if isinstance(node,ast.ClassDef) and node.name=='MigrationRuntime')
    method=next(node for node in runtime.body if isinstance(node,ast.FunctionDef) and node.name=='_conditional_current_conditions')
    assignment=next(node for node in method.body if isinstance(node,ast.Assign)
                    and any(isinstance(target,ast.Name) and target.id=='queries' for target in node.targets))
    return ast.literal_eval(assignment.value)


def queue_statements(queries):
    result={}
    for sql in queries.values():
        for statement in sql.split(';'):
            for table in TABLE_TERMINALS:
                if 'FROM '+table+' WHERE ' in statement:
                    # The first revoke statement is the separate in-flight check.
                    if table not in result:result[table]=[]
                    result[table].append(statement+';')
    assert set(result)==set(TABLE_TERMINALS)
    return result


@unittest.skipUnless(os.name=='posix' and os.environ.get('REMOTEOPS_R01_MATRIX'),
                     'requires immutable results from authorized real MySQL 8.4')
class RealQueueSQLConsumerTests(unittest.TestCase):
    def test_producer_real_sql_receipt_and_fresh_same_uuid_matrix(self):
        matrix=json.loads(Path(os.environ['REMOTEOPS_R01_MATRIX']).read_bytes())
        raw=Path(legacy.__file__).read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(),matrix['legacy_sha256'])
        queries=production_queries(raw)
        self.assertEqual(queries,matrix['queries'])
        self.assertEqual(matrix['producer_terminals'],TABLE_TERMINALS)
        fixture_module=importlib.import_module('test_runtime_release_actual_repair')
        accepted=rejected=0
        for case in matrix['cases']:
            with self.subTest(table=case['table'],collation=case['collation'],case=case['case']):
                fixture=fixture_module.ConditionalStopTests('test_three_roles_conditional_only_after_bound_pm_receipts_and_live_readback')
                fixture.setUp()
                try:
                    runtime=fixture.runtime;original_reader=runtime.reader
                    for role in ('gateway-worker','revoke-worker','sync-worker'):fixture.approve(role)
                    real_counts=case['counts']
                    class Reader:
                        def run(inner,argv,**kwargs):
                            if 'remoteops-conditional-recheck' not in argv:
                                return original_reader.run(argv,**kwargs)
                            fixture.calls.append(argv)
                            sql=next(value[len('--execute='):] for value in argv if value.startswith('--execute='))
                            role='app-mysql' if '--database=synthetic_app' in argv else 'gateway-db'
                            if sql!=queries[role]:raise AssertionError('consumer did not issue the measured production SQL')
                            app=[b'0']*6+[b'0\t0\t0',b'20261003_0024']
                            gateway=[b'0',b'0',b'0003_fe01221_event_contract']
                            if case['table']=='guacamole_revoke_outbox':
                                app[2]=str(real_counts[0]).encode();app[3]=str(real_counts[-1]).encode()
                            elif case['table']=='file_transfer_outbox':app[4]=str(real_counts[-1]).encode()
                            else:gateway[1]=str(real_counts[-1]).encode()
                            return b'\n'.join(app if role=='app-mysql' else gateway)+b'\n'
                    runtime.reader=Reader()
                    # Expected truth comes from the PM terminal contract, not SQL.
                    expected=all(value==TABLE_TERMINALS[case['table']] for value in case['statuses'])
                    observed=runtime.confirm_stopped(fixture.intent)
                    self.assertEqual(observed is not None,expected,case)
                    engine=OperationEngine(root=fixture.root,environment='synthetic',project='synthetic',
                        adapter=FakeActionAdapter(),journal_dir=fixture.root/'journal',
                        high_lock_path=fixture.root/'high.lock',control_lock_path=fixture.root/'low.lock')
                    context=fixture.context
                    context.update(kind='deploy',status='UNKNOWN',phase='UNKNOWN',migration_phase='OLD_DRAINED',
                        high_lock_path=str(engine.high_lock_path))
                    context['migration_effects']['stop-writers']['intent']=fixture.intent
                    with engine._operation_lock() as high:
                        engine._write_journal(context)
                    persisted=legacy.read_private_json(engine.journal_dir/(fixture.op+'.json'))
                    runtime.operation_context=persisted
                    def forbidden():raise AssertionError('queue readback replayed native stop/start')
                    with engine._operation_lock() as high:
                        if expected:
                            receipt=legacy.FirstMigration(engine)._effect(persisted,high,'stop-writers',fixture.intent,
                                forbidden,runtime.confirm_stopped)
                            self.assertEqual(persisted['migration_effects']['stop-writers']['state'],'CONDITIONAL_CONFIRMED')
                            self.assertTrue(receipt['sync-worker']['conditional_accepted'])
                            self.assertFalse(receipt['sync-worker']['normal_exit']);self.assertFalse(receipt['sync-worker']['graceful'])
                            self.assertEqual(receipt['sync-worker']['defect_status'],'OPEN');accepted+=1
                        else:
                            with self.assertRaisesRegex(ReleaseError,'LEGACY_EXTERNAL_EFFECT_UNKNOWN'):
                                legacy.FirstMigration(engine)._effect(persisted,high,'stop-writers',fixture.intent,
                                    forbidden,runtime.confirm_stopped)
                            self.assertEqual(persisted['migration_effects']['stop-writers']['state'],'UNKNOWN');rejected+=1
                    self.assertFalse(any(call[1] in ('stop','start','kill','compose') for call in fixture.calls))
                finally:fixture.doCleanups()
        print(json.dumps({'real_mysql_cases':len(matrix['cases']),'accepted':accepted,'rejected':rejected,
            'production_queries':True,'fresh_no_replay':True,'mysql_version':matrix['mysql_version']}))


if __name__=='__main__':unittest.main()
