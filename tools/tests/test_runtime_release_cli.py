import io
import json
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).parents[1]))
from runtime_release.cli import main
from runtime_release.core import ReleaseError


class Recorder:
    calls=[]
    def __init__(self,registry_root,environment,version_root=None):
        self.environment=environment
    def execute(self,request):
        self.calls.append(request)
        return {'status':'PLANNED','raw_password':'synthetic-secret-marker','affected_services':['api']}


class CliTests(unittest.TestCase):
    def test_status_dispatch_is_explicit_readonly_request(self):
        Recorder.calls=[];out=io.StringIO()
        code=main(['--environment','synthetic','status'],application_factory=Recorder,stdout=out)
        self.assertEqual(code,0)
        self.assertEqual(Recorder.calls,[{'command':'status'}])
        self.assertNotIn('synthetic-secret-marker',out.getvalue())

    def test_no_arbitrary_boolean_or_key_setter(self):
        err=io.StringIO()
        code=main(['--environment','synthetic','pve','set','password=synthetic-secret-marker'],stderr=err)
        self.assertEqual(code,2)
        self.assertNotIn('synthetic-secret-marker',err.getvalue())
        self.assertIn('CLI_INPUT_INVALID',err.getvalue())

    def test_fixed_error_is_public_without_exception_traceback(self):
        class Failure(Recorder):
            def execute(self,request):raise ReleaseError('CONFIG_PLAN_STALE')
        err=io.StringIO()
        self.assertEqual(main(['--environment','synthetic','deploy','resume','--operation-id','deadbeef'],application_factory=Failure,stderr=err),1)
        self.assertEqual(json.loads(err.getvalue()),{'status':'FAIL','code':'CONFIG_PLAN_STALE'})

    def test_real_source_entrypoint_help_has_no_runtime_factory(self):
        entry=Path(__file__).parents[1]/'remoteops.py'
        p=subprocess.run([sys.executable,'-I','-B',str(entry),'--help'],capture_output=True,text=True)
        self.assertEqual(p.returncode,0,p.stderr)
        self.assertIn('release',p.stdout)
        self.assertIn('config',p.stdout)

if __name__=='__main__':unittest.main()
