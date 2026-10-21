"""Real native/source/receipts/archives/material chain; Docker/Node are IO fixtures."""
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import tarfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

sys.path[:0]=[str(Path(__file__).parents[1]),str(Path(__file__).parent)]
import test_native_build_connected as original
from native_build import images,pipeline
from native_build.contracts import BuildRequest,canonical_json,sha256_file,NativeBuildError
from native_build.docker import DockerAdapter
from native_build.pipeline import NativeCandidateBuilder
from native_build.transaction import NativeFileLock
from runtime_release import artifact_proof as proof,material


class Runner(original.ConnectedRunner):
    def __init__(self,*args,**kw):
        super().__init__(*args,**kw);self.maven_builds=0;self.frontend_builds=0;self.saves=0;self.cache_digest='b'*64
    def _handle_create(self,args):
        identifier=super()._handle_create(args)
        if any('remote-ops-t2-cache-' in str(x) for x in args):
            self.container_outputs[identifier]=self.cache_digest+'\n'
        if 'mvn' in args:self.maven_builds+=1
        return identifier
    def __call__(self,args,**kwargs):
        command=tuple(args[1:])
        if command and command[0]=='commit':
            stage=str(command[-1]);component='api' if 'remote-ops/api' in stage else 'gateway'
            baseline=self.inspect['remote-ops/'+component+':baseline'];labels=dict(baseline['Config']['Labels'])
            labels.update({'org.opencontainers.image.revision':self.source_commit,'com.remoteops.build.mode':'offline-rebase',
                'com.remoteops.build.baseline.image-id':self.baseline_ids[component],
                'com.remoteops.build.baseline.revision':baseline['Config']['Labels']['org.opencontainers.image.revision'],
                'com.remoteops.build.baseline.reference':'remote-ops/'+component+':baseline'})
            self._make_inspect(stage,labels,working='/workspace/'+('backend' if component=='api' else 'gateway'),
                entrypoint=['/usr/local/bin/remote-ops-'+('app' if component=='api' else 'gateway')+'-entrypoint'],cmd=[],
                rootfs=list(baseline['RootFS']['Layers'])+['sha256:'+component+'f'*(63-len(component))])
            return original.DockerResult(stdout='')
        if command[:2]==('image','tag') and command[-2] not in self.ids:
            self.ids[command[-2]]=command[-2]
        if command and command[0]=='buildx':self.frontend_builds+=1
        if command[:3]==('image','save','--output'):self.saves+=1
        return super().__call__(args,**kwargs)


@unittest.skipUnless(os.name=='posix' and os.geteuid()==0,'isolated root Linux files/processes required')
class NativeT2ChainTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
        self.repo=self.root/'repo';self.source=original._materialize_clean_repo(original.ROOT,self.repo)
        self.baselines={'api':original._image_id('api-baseline'),'gateway':original._image_id('gateway-baseline')}
        self.stage_ids={component:original._image_id(component+'-new') for component in ('api','gateway','frontend')}
        metadata={}
        for component in ('api','gateway'):metadata.update(original._metadata_reference(self.repo,self.source,component))
        frontend={'/usr/share/nginx/html':{'kind':'directory','mode':0o755,'uid':0,'gid':0},
                  '/usr/share/nginx/html/index.html':{'kind':'file','mode':0o644,'uid':0,'gid':0,'sha256':original._sha256(b'<html>connected</html>\n')}}
        self.runner=Runner(self.repo,self.source,metadata,frontend,self.stage_ids,self.baselines)
        self.stack=contextlib.ExitStack();self.addCleanup(self.stack.close)
        real_run=subprocess.run
        def external(args,**kw):
            if args and Path(str(args[0])).name in {'node','npm'}:
                if 'run' in args and 'build' in args:
                    dist=Path(str(args[args.index('--prefix')+1]))/'dist';dist.mkdir(exist_ok=True);(dist/'index.html').write_bytes(b'<html>connected</html>\n')
                return subprocess.CompletedProcess(args,0,stdout='v24.0.0\n',stderr='')
            return real_run(args,**kw)
        for name in ('node','npm'):(self.root/name).write_bytes(b'fixture')
        self.stack.enter_context(patch.object(images.shutil,'which',side_effect=lambda name:str(self.root/name) if name in {'node','npm'} else 'docker'))
        self.stack.enter_context(patch.object(images.subprocess,'run',side_effect=external))

    def build(self,name,mode='shadow',reference=None,resume=None):
        adapter=DockerAdapter(binary='docker',runner=self.runner)
        request=BuildRequest(source_commit=self.source,image_tag=name,output_directory=self.root/name,
            api_baseline_image='remote-ops/api:baseline',gateway_baseline_image='remote-ops/gateway:baseline',repository=self.repo,
            reuse_mode=mode,reuse_from=reference,reuse_from_sha256=sha256_file(reference/'result.json') if reference else None,resume_run=resume)
        builder=NativeCandidateBuilder(request,docker=adapter);self.last_builder=builder
        with NativeFileLock(self.root/'native-test.lock'):result=builder.execute()
        self.assertEqual(result['status'],'COMPLETE');self.assertEqual(result['cleanup_state'],'COMPLETE')
        self.assertEqual(result['input_digest'],proof.digest(canonical_json(result['input_snapshot'])))
        self.assertFalse(self.runner.containers)
        return builder,result

    def doc_child(self):
        path=self.repo/'docs/t2-non-execution-note.md';path.write_text('T2 doc-only child\n')
        subprocess.run(['git','-C',str(self.repo),'add',str(path)],check=True,capture_output=True)
        subprocess.run(['git','-C',str(self.repo),'commit','-qm','non-execution documentation'],check=True,capture_output=True)
        self.source=subprocess.check_output(['git','-C',str(self.repo),'rev-parse','HEAD'],text=True).strip()
        self.runner.source_commit=self.source
        for component in ('api','gateway'):self.runner.metadata.update(original._metadata_reference(self.repo,self.source,component))

    def provenance(self,package):
        folder=self.root/'provenance-tools';folder.mkdir(exist_ok=True)
        data={'images':{k:{n:v for n,v in row.items() if not n.startswith('_')} for k,row in self.runner.inspect.items()},'ids':self.runner.ids}
        (folder/'facts.json').write_bytes(canonical_json(data))
        script='''#!PYTHON
import json,re,sys
from pathlib import Path
f=json.loads(Path(__file__).with_name('facts.json').read_text());a=sys.argv[1:]
if a[:2]!=['image','inspect'] or '-f' not in a:raise SystemExit('UNEXPECTED_DOCKER_EFFECT')
t=a[a.index('-f')+1];name=a[-1];r=f['images'][name]
if t in ('{{.Id}}','{{.Architecture}}','{{.Os}}'):print(r[t[3:-2]])
elif '.RepoTags' in t:print('\\n'.join(k for k,v in f['ids'].items() if v==r['Id'] and not k.startswith('sha256:')))
else:
 m=re.search(r'Labels "([^"]+)"',t)
 if not m:raise SystemExit('UNEXPECTED_TEMPLATE')
 print(r['Config']['Labels'].get(m[1],''))
'''.replace('PYTHON',sys.executable)
        executable=folder/'docker';executable.write_text(script);executable.chmod(0o755)
        env={**os.environ,'PATH':str(folder)+os.pathsep+os.environ['PATH']}
        return subprocess.run(['/bin/bash',str(package/'scripts/validate-image-provenance.sh'),'loaded',
            str(package/'offline-images/MANIFEST.json'),self.source],env=env,capture_output=True,text=True)

    def test_shadow_doc_auto_real_producer_material_no_git_consumers(self):
        shadow,first=self.build('shadow')
        self.assertEqual((self.runner.maven_builds,self.runner.frontend_builds,self.runner.saves),(1,1,8))
        old_source=self.source;old_rows=proof.decode((self.root/'shadow'/proof.PROOF_FILE).read_bytes())
        self.assertTrue(all(x['build_status']=='BUILT' for x in old_rows['artifacts']))
        self.doc_child();auto,second=self.build('auto','auto',self.root/'shadow')
        self.assertEqual((self.runner.maven_builds,self.runner.frontend_builds,self.runner.saves),(1,1,10))
        doc=proof.decode((self.root/'auto'/proof.PROOF_FILE).read_bytes());entries={x['artifact_id']:x for x in doc['artifacts']}
        for role in proof.ROLES:
            self.assertEqual(entries[role]['build_status'],'REUSED' if role in proof.REUSABLE else 'BUILT')
            self.assertEqual(entries[role]['artifact_source_commit'],old_source if role in proof.REUSABLE else self.source)
        self.assertEqual((self.root/'shadow'/proof.JAR_PATH).read_bytes(),(self.root/'auto'/proof.JAR_PATH).read_bytes())
        package=self.root/'flat'
        assembled=material.prepare_release(self.root/'auto',output_root=package,source_commit=self.source,version='v3.0.0-rc.1',
            source_root=self.repo,change_notes='Synthetic T2 chain\n')
        self.assertEqual(assembled.status,'MATERIAL_READY');self.assertEqual(material.verify_release(package).status,'MATERIAL_READY')
        self.assertEqual(proof.artifact_source(package,'frontend-image'),old_source)
        self.assertEqual(proof.artifact_source(package,'guacamole-extension-jar'),old_source)
        self.assertEqual(proof.artifact_source(package,'backend-image'),self.source)
        loaded=self.provenance(package);self.assertEqual(loaded.returncode,0,loaded.stdout+loaded.stderr)
        cli=subprocess.run(['/bin/bash',str(package/'scripts/remoteops'),'--version-directory',str(package),'artifact','source','--role','frontend-image'],capture_output=True,text=True)
        self.assertEqual(cli.returncode,0,cli.stderr);self.assertEqual(json.loads(cli.stdout)['source_commit'],old_source)
        export=os.environ.get('REMOTEOPS_T2_SYNTHETIC_EXPORT')
        if export:
            target=Path(export);target.mkdir(exist_ok=True)
            with tarfile.open(target/'synthetic-flat.tar','w') as stream:
                for p in sorted(package.rglob('*')):
                    if p.is_file():stream.add(p,arcname=p.relative_to(package).as_posix(),recursive=False)
            subprocess.run(['git','-C',str(self.repo),'bundle','create',str(target/'synthetic-source.bundle'),'--all'],check=True,capture_output=True)
        # Completed output mutation never passes just because PLAN matches.
        (self.root/'auto'/proof.JAR_PATH).write_bytes(b'changed')
        with self.assertRaises((NativeBuildError,proof.ProofError,ValueError,OSError)):
            self.build('auto','auto',self.root/'shadow',resume=second['run_id'])

    def test_bad_reference_refused_not_silent_build_and_full_stays_legacy(self):
        full,result=self.build('full','full');self.assertFalse((self.root/'full'/proof.PROOF_FILE).exists())
        self.doc_child();auto,result=self.build('legacy-auto','auto',self.root/'full')
        entries=proof.decode((self.root/'legacy-auto'/proof.PROOF_FILE).read_bytes())['artifacts']
        self.assertTrue(all(e['build_status']=='BUILT' for e in entries))
        self.assertEqual(auto.reuse_session.components['frontend-image']['reason'],'NO_T2_PROOF')
        before=(self.runner.maven_builds,self.runner.frontend_builds)
        (self.root/'legacy-auto'/proof.PROOF_FILE).write_bytes(b'{"schema_version":2,"schema_version":2}')
        with self.assertRaises(NativeBuildError):self.build('bad-source','auto',self.root/'legacy-auto')
        self.assertEqual(before,(self.runner.maven_builds,self.runner.frontend_builds))

    def test_copy_receipt_loss_resumes_same_inputs_without_rebuild(self):
        from native_build.receipt import ReceiptJournal
        self.build('shadow');self.doc_child()
        original_write=ReceiptJournal.write;fired=False
        def lost_return(journal):
            nonlocal fired
            result=original_write(journal)
            if not fired and any(a.get('kind')=='t2-copy' for a in journal.data['artifacts']):
                fired=True;raise OSError('SYNTHETIC_COPY_RECEIPT_LOST_RETURN')
            return result
        with patch.object(ReceiptJournal,'write',lost_return):
            with self.assertRaises(OSError):self.build('interrupted','auto',self.root/'shadow')
        failed=self.last_builder;identity=failed.journal.data['input_digest'];counts=(self.runner.maven_builds,self.runner.frontend_builds)
        completed,result=self.build('interrupted','auto',self.root/'shadow',resume=failed.run_id)
        self.assertEqual(result['input_digest'],identity)
        self.assertEqual(counts,(self.runner.maven_builds,self.runner.frontend_builds))

    def test_real_proof_negative_group_and_revoked_reference(self):
        import copy
        self.build('shadow');self.doc_child();builder,result=self.build('auto','auto',self.root/'shadow')
        doc=proof.decode((self.root/'auto'/proof.PROOF_FILE).read_bytes());rows=proof.decode((self.root/'auto/MANIFEST.json').read_bytes())
        for kind in ('role','input','tool','extra','origin','image'):
            with self.subTest(kind=kind):
                value=copy.deepcopy(doc)
                entry=next(e for e in value['artifacts'] if e['artifact_id']=='backend-image')
                if kind=='role':entry['build_status']='REUSED'
                if kind=='input':entry['input_files'][0]['blob']='a'*40
                if kind=='tool':entry['toolchain_identity']['unexpected']=True
                if kind=='extra':entry['unexpected']=True
                if kind=='origin':entry['artifact_source_commit']='a'*40
                if kind=='image':entry['image_id']='sha256:'+'a'*64
                with self.assertRaises((proof.ProofError,TypeError,ValueError)):
                    proof.validate_document(value,self.source,rows)
        revocations=self.repo/'tools/artifact-revocations.json';value=proof.decode(revocations.read_bytes())
        value['revoked_artifact_sha256'].append(rows[0]['sha256']);revocations.write_bytes(canonical_json(value))
        subprocess.run(['git','-C',str(self.repo),'add',str(revocations)],check=True,capture_output=True)
        subprocess.run(['git','-C',str(self.repo),'commit','-qm','revoke artifact'],check=True,capture_output=True)
        self.source=subprocess.check_output(['git','-C',str(self.repo),'rev-parse','HEAD'],text=True).strip()
        with self.assertRaisesRegex(NativeBuildError,'T2_REVOKED'):self.build('revoked','auto',self.root/'auto')

    def test_actual_cache_identity_change_builds_jar_only_and_lock_change_builds_frontend(self):
        self.build('shadow');self.doc_child();self.runner.cache_digest='c'*64
        builder,result=self.build('dependency-changed','auto',self.root/'shadow')
        self.assertEqual(builder.reuse_session.components['guacamole-extension-jar']['reason'],'TOOLCHAIN_CHANGED')
        self.assertEqual(builder.reuse_session.components['frontend-image']['action'],'REUSE')
        self.assertEqual((self.runner.maven_builds,self.runner.frontend_builds),(2,1))
        self.runner.cache_digest='b'*64
        path=self.repo/'frontend/package-lock.json';path.write_bytes(path.read_bytes()+b'\n')
        subprocess.run(['git','-C',str(self.repo),'add',str(path)],check=True,capture_output=True)
        subprocess.run(['git','-C',str(self.repo),'commit','-qm','frontend input change'],check=True,capture_output=True)
        self.source=subprocess.check_output(['git','-C',str(self.repo),'rev-parse','HEAD'],text=True).strip();self.runner.source_commit=self.source
        for component in ('api','gateway'):self.runner.metadata.update(original._metadata_reference(self.repo,self.source,component))
        builder,result=self.build('lock-changed','auto',self.root/'shadow')
        self.assertEqual(builder.reuse_session.components['frontend-image']['reason'],'INPUT_CHANGED')
        self.assertEqual(builder.reuse_session.components['guacamole-extension-jar']['action'],'REUSE')
        self.assertEqual((self.runner.maven_builds,self.runner.frontend_builds),(2,2))
