"""Two exact flat closures; synthetic native bytes, real material assembly."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).parents[1]), str(Path(__file__).parent)]
import test_runtime_release_material as fixture_module
from runtime_release.core import ReleaseError, canonical_bytes
from runtime_release import material

CONFIRM = 'scripts/runtime_release/deploy_confirmation.py'
SUPPORT = ('scripts/runtime_release/artifact_proof.py','artifact-revocations.json')
OFF = 'scripts/runtime_release/off_worker.py'
POWER = ('scripts/vm-power-service.py', 'templates/vm-power-compose.yml', 'systemd/remote-ops-vm-power@.service')

# Run the unmodified embedded bootstrap from the actual assembled entry. Only
# Windows' unavailable POSIX mode bits are modeled; hashes, closed loader and
# real CLI -> Application -> lazy confirm dependency are not substituted.
BOOTSTRAP_PROBE = r'''
import io,json,os,sys
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
root=Path(sys.argv[1]).resolve();entry=root/'scripts/remoteops'
raw=entry.read_text(encoding='utf-8');body=raw.split("<<'PY'\n",1)[1].rsplit('\nPY',1)[0]
prefix=body.rsplit('\nfrom runtime_release.cli import main\n',1)[0]
if os.name=='nt':
 original=Path.lstat
 class Metadata:
  def __init__(self,s):self.s=s;self.st_mode=s.st_mode&~0o022
  def __getattr__(self,n):return getattr(self.s,n)
 def logical_lstat(path,*a,**kw):
  value=original(path,*a,**kw)
  return Metadata(value) if path.is_relative_to(root) else value
 Path.lstat=logical_lstat
sys.argv=[str(entry),str(root/'scripts')]
namespace={'__name__':'__main__'}
exec(compile(prefix,str(entry),'exec'),namespace)
from runtime_release.cli import main
if sys.argv[-1:] == ['--help']:raise AssertionError('UNEXPECTED_HELP')
if 'deploy_confirmation' not in namespace['runtime_modules']:
 try:__import__('runtime_release.deploy_confirmation')
 except ImportError:pass
 else:raise AssertionError('LEGACY_REGISTRY_EXPANDED')
 out=io.StringIO();err=io.StringIO()
 with redirect_stdout(out):assert main(['--help'],stdout=out,stderr=err)==0
 print(json.dumps({'profile':'legacy','registered_modules':len(namespace['runtime_modules']),'loader_closed':True}));raise SystemExit(0)
from runtime_release.application import RuntimeApplication
seen=[]
class NoEffects:
 def confirm_deployment(self,*args):raise AssertionError('RUNTIME_EFFECT_MUST_NOT_RUN')
def factory(**kwargs):
 app=RuntimeApplication.__new__(RuntimeApplication);app._ensure_runtime=lambda:None;app.engine=NoEffects()
 app.registry_root=root/'never-created-registry';return app
approval=root/'never-created-private/approval.json';out=io.StringIO();err=io.StringIO()
code=main(['--registry-root',str(root/'never-created-registry'),'--environment','synthetic','deploy','confirm',
 '--operation-id','11111111-1111-4111-8111-111111111111','--approval',str(approval)],
 application_factory=factory,stdout=out,stderr=err)
assert code==1,(out.getvalue(),err.getvalue())
value=json.loads(err.getvalue());assert value['code'] in {'DEPLOY_CONFIRM_ISOLATED_ROOT_REQUIRED','REGISTRY_ROOT_INVALID','DEPLOY_CONFIRM_INPUT_UNVERIFIED'},value
module=sys.modules['runtime_release.deploy_confirmation'];assert Path(module.__file__).resolve()==root/'scripts/runtime_release/deploy_confirmation.py'
assert not approval.exists() and not (root/'never-created-registry').exists()
if 'off_worker' in namespace['runtime_modules']:
 out=io.StringIO();err=io.StringIO()
 code=main(['--registry-root',str(root/'never-created-registry'),'--environment','synthetic','deploy','resume',
  '--operation-id','11111111-1111-4111-8111-111111111111','--off-worker-approval',str(approval)],
  application_factory=factory,stdout=out,stderr=err)
 assert code==1,(out.getvalue(),err.getvalue())
 value_off=json.loads(err.getvalue());assert value_off['code'] in {'OFF_WORKER_ISOLATED_ROOT_REQUIRED','REGISTRY_ROOT_INVALID'},value_off
 assert Path(sys.modules['runtime_release.off_worker'].__file__).resolve()==root/'scripts/runtime_release/off_worker.py'
 assert not approval.exists() and not (root/'never-created-registry').exists()
else:
 try:__import__('runtime_release.off_worker')
 except ImportError:pass
 else:raise AssertionError('OLD_PROFILE_REGISTRY_EXPANDED')
print(json.dumps({'profile':'new','registered_modules':len(namespace['runtime_modules']),'confirm_module_loaded_from_package':True,
 'actual_cli_application_confirm_guard':value['code'],'runtime_effects':False,'posix_mode_bits_modeled':os.name=='nt'}))
'''

RECEIVER_PROBE = r'''
param([string]$Root,[string]$Validator)
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.IO.Compression.FileSystem
Import-Module (Join-Path (Split-Path $Validator) 'P2ImageProvenance.psm1') -Force
$tokens=$null;$errors=$null
$ast=[Management.Automation.Language.Parser]::ParseFile($Validator,[ref]$tokens,[ref]$errors)
if ($errors.Count) { throw 'receiver parse failed' }
$names=@('Get-PackageFiles','Assert-PackageManifestSha','Assert-ExtensionJarSourceCommit','Assert-FlatV2Package')
foreach ($node in $ast.FindAll({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst]},$true)) {
 if ($node.Name -cin $names) { Invoke-Expression $node.Extent.Text }
}
$files=@(Get-PackageFiles -Root $Root)
Assert-PackageManifestSha -PackageFiles $files
Assert-FlatV2Package -PackageFiles $files -Root $Root -Repository ''
Write-Output 'ACTUAL_FLAT_RECEIVER_PASS'
'''


class ConfirmMaterialClosureTests(unittest.TestCase):
    def legacy(self,record,rows):
        record.pop('static_materials_profile')
        for relative in (CONFIRM,*SUPPORT,OFF,*POWER,'scripts/runtime_release/asset_store.py',*material._HTTPS_FILES):
            for key in ('static_materials','static_material_roles'):record[key].remove(relative)
            rows.pop(relative);(self.root/relative).unlink(missing_ok=True)
        self.write_metadata(record,rows)
    def setUp(self):
        self.fixture = fixture_module.MaterialTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        # Complete producer manifest shape for the actual PowerShell receiver.
        path=self.fixture.native/'MANIFEST.json'
        rows=json.loads(path.read_bytes())
        for row in rows:
            official=not row['image'].startswith('remote-ops/')
            row.update(build_mode='official' if official else 'online',
                repo_digest=row['image']+'@sha256:'+'3'*64 if official else '',
                baseline_image_id='',baseline_original_revision='',baseline_reference='')
        raw=(json.dumps(rows,indent=2)+'\n').encode();path.write_bytes(raw)
        (self.fixture.native/'MANIFEST.sha256').write_bytes(
            (hashlib.sha256(raw).hexdigest()+'  MANIFEST.json\n').encode())
        from runtime_release_native_fixture import install_native_receipts
        install_native_receipts(self.fixture)
        self.root = self.fixture.root / 'flat-confirm'
        # Windows has no POSIX directory fsync; publication and all byte/set
        # validators are real. No Docker/native build or runtime action runs.
        with patch.object(material, 'fsync_directory'):
            self.result = material.prepare_release(self.fixture.native, output_root=self.root,
                source_commit=fixture_module.SOURCE, version='v2.0.0-rc.1',
                source_root=self.fixture.source_root, change_notes='Synthetic closure fixture.\n')

    def record(self):
        return json.loads((self.root / 'VERSION.json').read_bytes())

    def manifest(self):
        return {name: digest for digest, name in
                (line.split('  ', 1) for line in (self.root / 'MANIFEST-SHA256.txt').read_text().splitlines())}

    def write_metadata(self, record, rows):
        path = self.root / 'VERSION.json'
        path.write_bytes(canonical_bytes(record))
        rows['VERSION.json'] = hashlib.sha256(path.read_bytes()).hexdigest()
        (self.root / 'MANIFEST-SHA256.txt').write_bytes(
            ''.join(f'{digest}  {name}\n' for name, digest in sorted(rows.items())).encode())

    def test_new_actual_assembly_declares_and_binds_confirm(self):
        path = self.root / CONFIRM
        source = self.fixture.source_root / 'tools/runtime_release/deploy_confirmation.py'
        self.assertEqual(path.read_bytes(), source.read_bytes())
        record = self.record()
        self.assertEqual(record['static_materials_profile'], material._STATIC_MATERIALS_PROFILE)
        self.assertIn(CONFIRM, record['static_material_roles'])
        self.assertIn(CONFIRM, record['static_materials'])
        self.assertEqual(self.manifest()[CONFIRM], hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(material.verify_release(self.root).status, 'MATERIAL_READY')

    def bootstrap(self):
        return subprocess.run([sys.executable, '-I', '-B', '-c', BOOTSTRAP_PROBE, str(self.root)],
                              capture_output=True, text=True, encoding='utf-8', timeout=30)

    def receiver(self):
        pwsh=shutil.which('pwsh')
        if pwsh is None:self.skipTest('installed PowerShell required for actual receiver')
        script=self.fixture.root/'receiver-probe.ps1';script.write_text(RECEIVER_PROBE,encoding='utf-8')
        validator=Path(__file__).parents[1]/'validate-delivery-package.ps1'
        return subprocess.run([pwsh,'-NoLogo','-NoProfile','-File',str(script),'-Root',str(self.root),
            '-Validator',str(validator)],capture_output=True,text=True,encoding='utf-8',timeout=45)

    def test_actual_receiver_new_and_legacy_exact_sets(self):
        result=self.receiver();self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertIn('ACTUAL_FLAT_RECEIVER_PASS',result.stdout)
        record,rows=self.record(),self.manifest();self.legacy(record,rows)
        result=self.receiver();self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        record['static_materials_profile']=None;self.write_metadata(record,rows)
        result=self.receiver();self.assertNotEqual(result.returncode,0);self.assertIn('static material profile',result.stderr)

    def test_actual_receiver_missing_bad_hash_and_manifested_extra_reject(self):
        path=self.root/CONFIRM;original=path.read_bytes()
        path.write_bytes(original+b'\n# changed\n');result=self.receiver()
        self.assertNotEqual(result.returncode,0);self.assertIn('MANIFEST-SHA256',result.stderr)
        path.unlink();record,rows=self.record(),self.manifest();rows.pop(CONFIRM);self.write_metadata(record,rows)
        result=self.receiver();self.assertNotEqual(result.returncode,0);self.assertIn('missing scripts/runtime_release/deploy_confirmation.py',result.stderr)
        path.write_bytes(original);rows[CONFIRM]=hashlib.sha256(original).hexdigest()
        extra=self.root/'scripts/runtime_release/unknown_runtime.py';extra.write_bytes(b'# extra\n')
        rows[extra.relative_to(self.root).as_posix()]=hashlib.sha256(extra.read_bytes()).hexdigest();self.write_metadata(record,rows)
        result=self.receiver();self.assertNotEqual(result.returncode,0);self.assertIn('static file set',result.stderr)

    def test_actual_assembled_bootstrap_loads_confirm_and_reaches_guard(self):
        result=self.bootstrap()
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        value=json.loads(result.stdout)
        self.assertTrue(value['confirm_module_loaded_from_package'])
        self.assertFalse(value['runtime_effects'])
        self.assertEqual(value['registered_modules'],31)

    def test_bootstrap_legacy_registry_and_new_required_module(self):
        path=self.root/CONFIRM;original=path.read_bytes()
        path.write_bytes(original+b'\n# changed\n')
        result=self.bootstrap();self.assertEqual(result.returncode,1);self.assertIn('BOOTSTRAP_INPUT_INVALID',result.stderr)
        path.unlink();result=self.bootstrap();self.assertEqual(result.returncode,1);self.assertIn('BOOTSTRAP_INPUT_INVALID',result.stderr)
        record,rows=self.record(),self.manifest();self.legacy(record,rows)
        result=self.bootstrap();self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertEqual(json.loads(result.stdout)['registered_modules'],24)
        record['static_materials_profile']=None;self.write_metadata(record,rows)
        result=self.bootstrap();self.assertEqual(result.returncode,1);self.assertIn('BOOTSTRAP_INPUT_INVALID',result.stderr)

    def test_legacy_exact_closed_set_without_profile_stays_valid(self):
        # Explicit old-format fixture: original exact set/metadata/manifest,
        # not permission to tolerate arbitrary missing modules.
        record, rows = self.record(), self.manifest()
        self.legacy(record,rows)
        self.assertEqual(material.verify_release(self.root).status, 'MATERIAL_READY')
        missing = 'scripts/runtime_release/core.py'
        for key in ('static_materials', 'static_material_roles'):
            record[key].remove(missing)
        rows.pop(missing)
        (self.root / missing).unlink()
        self.write_metadata(record, rows)
        with self.assertRaisesRegex(ReleaseError, 'VERSION_STATIC_MATERIALS_INVALID'):
            material.verify_release(self.root)

    def test_new_declared_missing_and_bad_hash_reject(self):
        path = self.root / CONFIRM
        original = path.read_bytes()
        path.write_bytes(original + b'\n# tampered\n')
        with self.assertRaises(ReleaseError):
            material.verify_release(self.root)
        path.unlink()
        with self.assertRaises(ReleaseError):
            material.verify_release(self.root)
        record, rows = self.record(), self.manifest()
        rows.pop(CONFIRM)
        for key in ('static_materials', 'static_material_roles'):
            record[key].remove(CONFIRM)
        self.write_metadata(record, rows)
        with self.assertRaisesRegex(ReleaseError, 'VERSION_STATIC_MATERIALS_INVALID'):
            material.verify_release(self.root)

    def test_unknown_profile_and_extra_static_module_reject(self):
        original, rows = self.record(), self.manifest()
        for value in ('unknown-profile', None, True, 1, []):
            with self.subTest(profile=value):
                record = {**original, 'static_materials_profile': value}
                self.write_metadata(record, rows)
                with self.assertRaisesRegex(ReleaseError, 'VERSION_STATIC_MATERIALS_INVALID'):
                    material.verify_release(self.root)
        path = self.root / 'scripts/runtime_release/unknown_runtime.py'
        path.write_bytes(b'raise AssertionError("UNREGISTERED_MUST_NOT_RUN")\n')
        rows[path.relative_to(self.root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
        self.write_metadata(original, rows)
        with self.assertRaisesRegex(ReleaseError, 'MATERIAL_MANIFEST_SET_MISMATCH'):
            material.verify_release(self.root)

    def test_off_profile_actual_assembly_and_all_old_exact_closures(self):
        record,rows=self.record(),self.manifest()
        self.assertEqual(record['static_materials_profile'],'flat-v2-sealed-v1')
        self.assertEqual((self.root/OFF).read_bytes(),(self.fixture.source_root/'tools/runtime_release/off_worker.py').read_bytes())
        for profile,removed in [('flat-v2-https-v1',()),('flat-v2-asset-store-v1',material._HTTPS_FILES),('flat-v2-vm-power-v1',('scripts/runtime_release/asset_store.py',)),('flat-v2-off-worker-v1',POWER),('flat-v2-artifacts-v2',(OFF,)),
                ('flat-v2-deploy-confirm-v1',SUPPORT)]:
            for relative in removed:
                for key in ('static_materials','static_material_roles'):record[key].remove(relative)
                rows.pop(relative);(self.root/relative).unlink()
            record['static_materials_profile']=profile;self.write_metadata(record,rows)
            self.assertEqual(material.verify_release(self.root).status,'MATERIAL_READY')
            result=self.receiver();self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            result=self.bootstrap();self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        record.pop('static_materials_profile')
        for key in ('static_materials','static_material_roles'):record[key].remove(CONFIRM)
        rows.pop(CONFIRM);(self.root/CONFIRM).unlink();self.write_metadata(record,rows)
        self.assertEqual(material.verify_release(self.root).status,'MATERIAL_READY')
        result=self.receiver();self.assertEqual(result.returncode,0,result.stdout+result.stderr)

    def test_off_module_missing_bad_hash_extra_and_wrong_profile_receiver(self):
        path=self.root/OFF;original=path.read_bytes();record,rows=self.record(),self.manifest()
        path.write_bytes(original+b'\n# changed\n')
        self.assertNotEqual(self.receiver().returncode,0)
        self.assertNotEqual(self.bootstrap().returncode,0)
        path.unlink();rows.pop(OFF);self.write_metadata(record,rows)
        self.assertNotEqual(self.receiver().returncode,0)
        with self.assertRaises(ReleaseError):material.verify_release(self.root)
        path.write_bytes(original);rows[OFF]=hashlib.sha256(original).hexdigest()
        record['static_materials_profile']='flat-v2-artifacts-v2';self.write_metadata(record,rows)
        self.assertNotEqual(self.receiver().returncode,0)
        with self.assertRaises(ReleaseError):material.verify_release(self.root)
