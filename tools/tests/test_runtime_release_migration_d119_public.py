"""New source CLI manages frozen F2 target; original lock/control gates run."""
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import unittest
from pathlib import Path
from unittest.mock import patch

import test_runtime_release_migration_d117_public as base
from runtime_release.core import canonical_bytes, sha256
from runtime_release.locks import HighMutex, DEFAULT_HIGH_LOCK_PATH
from runtime_release.operations import SubprocessActionAdapter


@unittest.skipUnless(os.name=='posix' and os.environ.get('REMOTEOPS_TEST_ISOLATED')=='GOV-V2-04A'
    and Path('/tool-input/f2-source/tools/runtime_release/legacy.py').is_file(),
    'requires authorized isolated Linux, frozen F2 source, fake external Docker')
class D119SourceCliTests(base.D117PublicMigrationTests):
    test_expired_committed_default_admit_prepared_retry_then_guac143_same_uuid = None

    def _past_register(self,argv,out,err,facts):
        # Expired registration is an unchanged D-117 gate. Its in-process
        # clock patch cannot cross this real CLI process boundary.
        protocol=facts['registry'].parent/'docker-protocol.json'
        data=json.loads(protocol.read_bytes())
        for value in data['rows'].values():
            health=value['State'].get('Health')
            if isinstance(health,dict):
                if not health:value['State'].pop('Health')
                else:health.setdefault('FailingStreak',0)
        protocol.write_bytes(canonical_bytes(data))
        return base.main(argv,stdout=out,stderr=err)

    def test_source_cli_frozen_target_persistent_guac_same_uuid_resume(self):
        source=Path(__file__).parents[2]
        old_setup=base.materials.MaterialTests.setUp
        previous_umask=os.umask(0o022)
        self.addCleanup(os.umask,previous_umask)
        self.target_source=base.legacy.GUAC_ADOPTION_CASE['target_source_commit']
        self.expired=False;self.source_cli_calls=[];self.frozen_modules={}
        def frozen_setup(instance,**kwargs):
            old_setup(instance,**kwargs)
            old=Path('/tool-input/f2-source')
            for path in (old/'tools/runtime_release').glob('*.py'):
                # Material's text contract is LF; this is the old code's
                # serialization, not a change to the readonly F2 Git input.
                frozen=path.read_bytes().replace(b'\r\n',b'\n')
                (instance.source_root/'tools/runtime_release'/path.name).write_bytes(frozen)
                self.frozen_modules[path.name]=sha256(frozen)
            # Freeze this fixture after substituting the old controller bytes;
            # keep the real material verifier and native receipt checks.
            entries=list(base.materials._source_consumed_paths(instance.source_root))
            manifest=[sha256(path.read_bytes())+'  '+relative for relative,path in sorted(entries)]
            (instance.source_root/'SOURCE-MANIFEST-SHA256.txt').write_bytes(('\n'.join(manifest)+'\n').encode())
            modes={relative:0o644 for relative,path in entries}
            with tarfile.open(instance.source_archive,'w:') as archive:
                for relative,path in entries:
                    raw=path.read_bytes();info=tarfile.TarInfo(relative);info.mode=0o644;info.size=len(raw)
                    archive.addfile(info,io.BytesIO(raw))
            instance.source_digest=base.materials._source_tree_digest(instance.source_root,tuple(sorted(modes)),modes)
            instance.archive_digest=sha256(instance.source_archive.read_bytes())
            result=json.loads((instance.native/'result.json').read_bytes())
            result['phase_results']['SOURCE']['source'].update(source_digest=instance.source_digest,
                archive_digest=instance.archive_digest)
            (instance.native/'result.json').write_bytes(canonical_bytes(result))
        def source_cli(argv,**kwargs):
            # No Factory, adapter or confirmation replacement: the existing
            # executable delegates to the ordinary production CLI itself.
            command=[sys.executable,'-I','-B',str(source/'tools/remoteops.py'),*argv]
            result=subprocess.run(command,env=dict(os.environ),stdin=subprocess.DEVNULL,
                capture_output=True,text=True,timeout=240)
            kwargs.get('stdout',sys.stdout).write(result.stdout)
            kwargs.get('stderr',sys.stderr).write(result.stderr)
            self.source_cli_calls.append({'argv':command,'exit':result.returncode})
            if 'resume' in argv and result.returncode==0:
                registry=Path(argv[argv.index('--registry-root')+1])/'synthetic'
                op=argv[-1];journal=registry/'journal'/(op+'.json')
                context=json.loads(journal.read_bytes())
                proof=registry/'journal'/op/'stop-proofs/guacamole.json'
                if context.get('migration_phase')=='OLD_DRAINED' and proof.exists() and not self.expired:
                    self.assertEqual(json.loads(proof.read_bytes())['events_source'],'COLLECTED_DOCKER_EVENTS')
                    self.assertEqual(context['migration_effects']['stop-writers']['state'],'UNKNOWN')
                    descriptor=json.loads((registry/'host-runtime.json').read_bytes())
                    docker=Path(descriptor['path'][0])/'docker'
                    code=docker.read_text();marker="if a[:1]==['events']:\n"
                    self.assertIn(marker,code)
                    trace=registry/'parent-target-daemon.jsonl'
                    code,count=re.subn(r'(?m)^(a=sys.argv\[1:\].*)$',
                        lambda match:match[0]+f'\nwith open({str(trace)!r},"a") as stream:stream.write(json.dumps(a)+"\\n")',code,count=1)
                    self.assertEqual(count,1)
                    code=code.replace("if a[:1]==['events']:",
                        "if p.get('parent_probe') and a[:2]==['image','inspect']:raise SystemExit(42)\nif a[:1]==['events']:",1)
                    docker.write_text(code)
                    target=Path(argv[argv.index('--version-directory')+1])
                    adapter=SubprocessActionAdapter(root=target,project=context['plan']['project'],
                        control_script=target/'scripts/proxmox-refresh-control.sh',host_path=descriptor['path'])
                    protocol=registry.parent.parent/'docker-protocol.json'
                    data=json.loads(protocol.read_bytes());before_stop=list(data['stop_calls'])
                    data['parent_probe']=True;protocol.write_bytes(canonical_bytes(data))
                    with HighMutex(DEFAULT_HIGH_LOCK_PATH) as high:
                        outcome=adapter.enable(reason='ACTIVATION_BEGIN',parent_lock=high,journal_path=journal)
                    data=json.loads(protocol.read_bytes());self.assertEqual(data['stop_calls'],before_stop)
                    data['parent_probe']=False;protocol.write_bytes(canonical_bytes(data))
                    self.assertIn('--parent-fd',adapter.last_argv)
                    self.assertNotIn(outcome.code,{'PARENT_JOIN_UNTRUSTED','CONTROL_PRECONDITION_CHANGED','CONTROL_LOCK_LOST'})
                    self.assertTrue(trace.exists(),outcome.fields)
                    queries=[json.loads(line) for line in trace.read_text().splitlines()]
                    self.assertTrue(any(v[:2]==['image','inspect'] for v in queries),outcome.fields)
                    self.parent_target_code=outcome.code
                    docker.write_text(code.replace(marker,marker+" out('');raise SystemExit(0)\n",1))
                    self.expired=True
            return result.returncode
        with patch.object(base.materials,'SOURCE',self.target_source), \
             patch.object(base.materials.MaterialTests,'setUp',frozen_setup), \
             patch.object(base,'main',side_effect=source_cli):
            base.D117PublicMigrationTests.test_expired_committed_default_admit_prepared_retry_then_guac143_same_uuid(self)
        self.assertTrue(self.expired)
        self.assertGreaterEqual(len(self.source_cli_calls),6)
        self.assertNotEqual(sha256((source/'tools/runtime_release/legacy.py').read_bytes()),
                            self.frozen_modules['legacy.py'])
        print(json.dumps({'D119':'REAL_SOURCE_CLI_CROSS_SOURCE_TARGET_RESUME',
            'controller_legacy_sha256':sha256((source/'tools/runtime_release/legacy.py').read_bytes()),
            'target_legacy_sha256':self.frozen_modules['legacy.py'],'target_source':self.target_source,
            'public_source_cli_processes':len(self.source_cli_calls),'actual_parent_FD_and_target_gates':True,
            'target_parent_image_boundary_code':self.parent_target_code,
            'first_UNKNOWN_saved_Guac':True,'later_events_empty':True,'same_UUID_no_stop_replay':True,
            'external_Docker_SQL_synthetic':True}))


if __name__=='__main__':unittest.main()
