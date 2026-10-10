"""PM-approved local rename keeps AST and generated argv equivalent."""
import ast
import hashlib
import copy
import subprocess
import shutil
import tempfile
import zipfile
import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parents[1]))
from runtime_release import legacy
from runtime_release.core import canonical_bytes
import test_runtime_release_actual_repair as fixture_module


class SecretFileNameTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('pwsh'),'requires original PowerShell scanner')
    def test_original_scanner_still_refuses_synthetic_literal_credential(self):
        with tempfile.TemporaryDirectory() as temporary:
            archive=Path(temporary)/'synthetic-canary.zip'
            payload=b'PASSWORD = "synthetic-canary-not-a-real-credential"\n'
            with zipfile.ZipFile(archive,'w') as output:
                output.writestr('README.md',payload)
                output.writestr('MANIFEST-SHA256.txt',hashlib.sha256(payload).hexdigest()+'  README.md\n')
            validator=Path(__file__).parents[2]/'tools/validate-delivery-package.ps1'
            result=subprocess.run(['pwsh','-NoLogo','-NoProfile','-File',str(validator),'-ZipPath',str(archive)],
                capture_output=True,text=True,encoding='utf-8',errors='replace')
            self.assertNotEqual(result.returncode,0)
            self.assertIn('Delivery ZIP contains sensitive file or content',result.stdout+result.stderr)

    def test_only_two_locals_are_renamed_and_generated_argv_is_identical(self):
        repo=Path(__file__).parents[2]
        baseline=subprocess.check_output(['git','show','b947ecda473d222ac04420fcd8ce50564630a11b:tools/runtime_release/legacy.py'],cwd=repo)
        old=ast.parse(baseline);new=ast.parse(Path(legacy.__file__).read_bytes())
        def methods(tree):
            cls=next(node for node in tree.body if isinstance(node,ast.ClassDef) and node.name=='MigrationRuntime')
            return {node.name:node for node in cls.body if isinstance(node,ast.FunctionDef)}
        old_methods,new_methods=methods(old),methods(new)
        class Rename(ast.NodeTransformer):
            def visit_Name(self,node):
                if node.id=='secret':node.id='secret_file_name'
                return node
        for name in ('_conditional_current_conditions','_database_identity'):
            renamed=Rename().visit(copy.deepcopy(old_methods[name]))
            self.assertEqual(ast.dump(renamed),ast.dump(new_methods[name]))
        # The whole module AST is unchanged after only those local renames.
        Rename().visit(old_methods['_conditional_current_conditions'])
        Rename().visit(old_methods['_database_identity'])
        self.assertEqual(ast.dump(old),ast.dump(new))
        globals_=legacy.__dict__.copy()
        for name in ('_conditional_current_conditions','_database_identity'):
            module=ast.Module(body=[copy.deepcopy(methods(ast.parse(baseline))[name])],type_ignores=[])
            exec(compile(ast.fix_missing_locations(module),'<frozen-original-method>','exec'),globals_)
        fixture=fixture_module.ConditionalStopTests('test_three_roles_conditional_only_after_bound_pm_receipts_and_live_readback')
        fixture.setUp();self.addCleanup(fixture.doCleanups)
        runtime=fixture.runtime
        before=len(fixture.calls)
        globals_['_conditional_current_conditions'](runtime,fixture.context)
        original=fixture.calls[before:];before=len(fixture.calls)
        runtime._conditional_current_conditions(fixture.context)
        self.assertEqual(fixture.calls[before:],original)
        collected=[]
        class Reader:
            def run(self,argv,**kwargs):
                collected.append(argv)
                return b'synthetic\tsynthetic-uuid\n1\n'
        runtime.reader=Reader()
        runtime.values.update(APP_MYSQL_USER='synthetic_app_user',GATEWAY_MYSQL_USER='synthetic_gateway_user')
        for role in ('app-mysql','gateway-db'):
            globals_['_database_identity'](runtime,role,'1'*64)
            runtime._database_identity(role,'1'*64)
            self.assertEqual(collected[-2],collected[-1])
        self.assertTrue(any('/run/secrets/app_db_root_password' in value for argv in original for value in argv))
