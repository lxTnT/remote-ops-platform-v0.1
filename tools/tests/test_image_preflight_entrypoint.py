"""D-121 shell mode isolation and exact installed-entrypoint probe contract."""
import os,shutil,subprocess,sys,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0,str(Path(__file__).parents[1]))
from native_build.images import probe_installed_entrypoint
from native_build.receipt import ReceiptJournal
from native_build.docker import DockerResult
from native_build.contracts import NativeBuildError

class NativeEntrypointProbeTests(unittest.TestCase):
    def test_exact_bounded_rejection_records_wiring_not_SERVICE_success(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);journal=ReceiptJournal(root/'journal.json',run_id='1'*32,source_commit='a'*40);calls=[]
            def run(arguments,**kwargs):
                calls.append((arguments,kwargs));self.assertNotIn('--entrypoint',arguments);self.assertIn('--read-only',arguments)
                self.assertEqual(arguments[arguments.index('--network')+1],'none');mount=arguments[arguments.index('--mount')+1];folder=Path(mount.split('src=',1)[1].split(',',1)[0]);self.assertTrue((folder/'app_db_password').is_file())
                self.assertEqual(arguments[-3:],('python','-c','raise SystemExit(93)'))
                return DockerResult(stderr='FE012_21_PREFLIGHT=FAIL REASON=CAPABILITY_VERSION\n',returncode=1)
            value=probe_installed_entrypoint(SimpleNamespace(run_owned=run),journal,'api','sha256:'+'b'*64)
            self.assertFalse(value['service_schema_pass']);self.assertFalse(value['application_health_pass'])
            self.assertEqual(value['reason'],'CAPABILITY_VERSION');self.assertEqual(len(calls),1)
            self.assertFalse(any(root.glob('entrypoint-*')))
    def test_layout_error_preflight_bypass_success_and_ambiguous_reason_reject(self):
        cases=(DockerResult(stderr='RUNTIME_LAYOUT_ERROR=LAYOUT_PARENT_INVALID\n',returncode=1),
               DockerResult(returncode=93),DockerResult(returncode=0),
               DockerResult(stderr='FE012_21_PREFLIGHT=FAIL REASON=CAPABILITY_VERSION\n'*2,returncode=1))
        for result in cases:
            with self.subTest(result=result),tempfile.TemporaryDirectory() as directory:
                root=Path(directory);journal=ReceiptJournal(root/'journal.json',run_id='2'*32,source_commit='a'*40)
                with self.assertRaisesRegex(NativeBuildError,'installed entrypoint'):
                    probe_installed_entrypoint(SimpleNamespace(run_owned=lambda *args,**kw:result),journal,'gateway','sha256:'+'b'*64)
                self.assertFalse(any(root.glob('entrypoint-*')))

class ImagePreflightModeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.bin=self.root/'bin';self.bin.mkdir();self.script=self.bin/'fe012-21-contract-preflight'
        source=Path(__file__).parents[2]/'deploy/p2-003/scripts/fe012-21-contract-preflight.sh'
        self.script.write_bytes(source.read_bytes().replace(b'\r\n',b'\n'));self.script.chmod(0o755)
        self.bash=shutil.which('bash') or 'C:/Program Files/Git/bin/bash.exe'
    def run_script(self,args,version='invalid-image-probe',capabilities='v1,receipt,manual_hold'):
        env=dict(os.environ);env.update(EVENT_CONTRACT_VERSION=version,FE012_21_EVENT_CONTRACT_VERSION=version,
            FE012_21_EVENT_CAPABILITIES=capabilities)
        return subprocess.run([self.bash,str(self.script),*args],env=env,capture_output=True,text=True,timeout=10)
    def test_image_service_and_forward_reach_contract_before_host_layout(self):
        for mode in ('SERVICE','FORWARD_MIGRATION'):
            with self.subTest(mode=mode):
                value=self.run_script([mode]);self.assertEqual(value.returncode,1)
                self.assertIn('FE012_21_PREFLIGHT=FAIL REASON=CAPABILITY_VERSION',value.stderr)
                self.assertNotIn('RUNTIME_LAYOUT_ERROR',value.stderr)
    def test_invalid_mode_and_unknown_arguments_are_rejected(self):
        for args,reason in ((['bad'],'INVALID_MODE'),(['SERVICE','--unknown'],'INVALID_ARGUMENTS'),
                            (['SERVICE','--host-preflight','extra'],'INVALID_ARGUMENTS')):
            with self.subTest(args=args):
                value=self.run_script(args);self.assertEqual(value.returncode,64);self.assertIn('REASON='+reason,value.stderr)
    def test_image_capabilities_still_reject_before_database(self):
        for mode in ('SERVICE','FORWARD_MIGRATION'):
            value=self.run_script([mode],version='v1',capabilities='invalid')
            self.assertEqual(value.returncode,1);self.assertIn('REASON=CONTRACT_CAPABILITY_MISMATCH',value.stderr)
    @unittest.skipUnless(os.name=='posix','strict host layout is verified in isolated Linux')
    def test_host_bin_location_still_rejects_strict_layout(self):
        value=self.run_script(['SERVICE','--host-preflight'],version='v1')
        self.assertNotEqual(value.returncode,0);self.assertIn('LAYOUT_PARENT_INVALID',value.stderr)

    @unittest.skipUnless(os.name=='posix','host layout trust is verified in isolated Linux')
    def test_host_flat_and_legacy_bootstrap_and_damaged_helpers(self):
        from test_runtime_release_material import MaterialTests
        from runtime_release.material import prepare_release
        from runtime_release.core import sha256
        for legacy_layout in (False,True):
            with self.subTest(legacy=legacy_layout):
                fixture=MaterialTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
                target=fixture.root/'flat'
                prepare_release(fixture.native,output_root=target,source_commit=fixture.record_source,
                    version='v2.0.0-rc.1',source_root=fixture.source_root,change_notes='Synthetic D121 host trust fixture.')
                package=target
                if legacy_layout:
                    package=fixture.root/'legacy';scripts=package/'deploy/p2-003/scripts';scripts.mkdir(parents=True)
                    for name in ('fe012-21-contract-preflight.sh','layout_common.sh','runtime-layout.py'):
                        shutil.copyfile(target/'scripts'/name,scripts/name);(scripts/name).chmod(0o755)
                    source='1ff539a5d7bf2404860ec3a9ddf094932f763e8a'
                    (package/'SOURCE-COMMIT.txt').write_text(source+'\n');(package/'deploy/p2-003/.env').write_text('COMPOSE_PROJECT_NAME=synthetic\n')
                    rows=[sha256(p.read_bytes())+'  '+p.relative_to(package).as_posix() for p in scripts.iterdir()]
                    (package/'MANIFEST-SHA256.txt').write_text('\n'.join(rows)+'\n')
                scripts=package/('deploy/p2-003/scripts' if legacy_layout else 'scripts')
                env=dict(os.environ);env.update(EVENT_CONTRACT_VERSION='invalid-host-probe')
                argv=[self.bash,str(scripts/'fe012-21-contract-preflight.sh'),'SERVICE','--host-preflight']
                value=subprocess.run(argv,env=env,capture_output=True,text=True,timeout=15)
                self.assertIn('REASON=CAPABILITY_VERSION',value.stderr);self.assertNotIn('RUNTIME_LAYOUT_ERROR',value.stderr)
                common=scripts/'layout_common.sh';old=common.read_bytes();common.write_bytes(old+b'\n# corrupted\n')
                value=subprocess.run(argv,env=env,capture_output=True,text=True,timeout=15)
                self.assertIn('MANIFEST_HASH_MISMATCH',value.stderr)
                common.write_bytes(old);common.chmod(0o777)
                value=subprocess.run(argv,env=env,capture_output=True,text=True,timeout=15)
                self.assertIn('HELPER_PERMISSIONS_INVALID',value.stderr)

if __name__=='__main__':unittest.main()
