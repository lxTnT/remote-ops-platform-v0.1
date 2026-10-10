import io
import json
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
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

    @unittest.skipUnless(os.name=='posix','actual installed Bash bootstrap requires Linux gate')
    def test_installed_bootstrap_checks_dependencies_before_import(self):
        repo=Path(__file__).parents[2]
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);scripts=root/'scripts';package=scripts/'runtime_release';package.mkdir(parents=True)
            for name in ['remoteops','runtime-layout.py','layout_common.sh']:
                shutil.copyfile(repo/'deploy/p2-003/scripts'/name,scripts/name)
            for source in (repo/'tools/runtime_release').glob('*.py'):
                shutil.copyfile(source,package/source.name)
            (root/'VERSION.json').write_text('{"schema_version":2,"layout":"flat-v2"}')
            files=[p for p in root.rglob('*') if p.is_file()]
            for p in files:p.chmod(0o644)
            (root/'MANIFEST-SHA256.txt').write_text(''.join(hashlib.sha256(p.read_bytes()).hexdigest()+'  '+p.relative_to(root).as_posix()+'\n' for p in sorted(files)))
            good=subprocess.run(['/bin/bash',str(scripts/'remoteops'),'--help'],capture_output=True,text=True)
            self.assertEqual(good.returncode,0,good.stderr)
            marker=root/'should-not-exist'
            (package/'cli.py').write_text('from pathlib import Path\nPath('+repr(str(marker))+').write_text("wrong")\nprint("synthetic-secret-marker")\n')
            bad=subprocess.run(['/bin/bash',str(scripts/'remoteops'),'--help'],capture_output=True,text=True)
            self.assertNotEqual(bad.returncode,0)
            self.assertFalse(marker.exists())
            self.assertNotIn('synthetic-secret-marker',bad.stdout+bad.stderr)
            self.assertIn('BOOTSTRAP_INPUT_INVALID',bad.stderr)

if __name__=='__main__':unittest.main()
