"""T2 qualification and finite reuse; all output facts stay out of input_digest."""
from __future__ import annotations

import json
import os
import shutil
import stat
import time
import io
import tarfile
from pathlib import Path

from runtime_release import artifact_proof as proof
from runtime_release.core import ReleaseError
from .contracts import NativeBuildError, MAVEN_CACHE_VOLUME, canonical_json, sha256_file
from .jar import MavenBuilder
from .archive import validate_archive


def rejected(exc):
    return NativeBuildError(getattr(exc,'code','T2_REFERENCE_INVALID'),'T2 input/proof rejected')


def cache_identity(docker, journal, image, run_id):
    script=r'''set -euo pipefail
test -d /root/.m2/repository
test -z "$(find /root/.m2 -type l -print -quit)"
test -z "$(find /root/.m2 -type f ! -links 1 -print -quit)"
find /root/.m2 -type f \( -name '*.jar' -o -name '*.pom' -o -name '*.xml' -o -name '*.properties' -o -name '_remote.repositories' \) -print0 | LC_ALL=C sort -z | xargs -0 -r sha256sum | sha256sum | cut -d' ' -f1
'''
    try:
        run=getattr(docker,'run_owned',None)
        if run is None:return None
        result=run(('--platform','linux/amd64','--network','none','--read-only','--name',
            'remote-ops-t2-cache-'+run_id+'-'+str(time.monotonic_ns()),'--mount',
            'type=volume,source='+MAVEN_CACHE_VOLUME+',target=/root/.m2,readonly',
            '--entrypoint','/bin/bash',image,'-ec',script),purpose='T2_MAVEN_IDENTITY',timeout=120)
        if result.returncode!=0:return None
        value=result.stdout.strip();proof.hex_value(value);return value
    except (proof.ProofError,NativeBuildError):
        # A timed out/unknown owned probe is never silently replayed.
        if getattr(docker,'pending_owned_containers',lambda:{})():raise
        return None


def prepare_qualified_retag(archive, old_tag):
    """Only an already validated owned copy; preserve every config/layer blob.

    The old controlled helper deliberately accepts untagged saves only. Strip
    precisely the proven source tag, then let that unchanged helper set the new
    tag. A direct OCI descriptor is wrapped without changing its digest/blob.
    """
    temporary=archive.with_name(archive.name+'.qualified-untagged')
    proof.require(not temporary.exists(),'T2_RETAG_STAGE_EXISTS')
    try:
        with tarfile.open(archive,'r:') as src,tarfile.open(temporary,'w:') as dst:
            for member in src:
                stream=src.extractfile(member) if member.isfile() else None
                if member.name in {'manifest.json','index.json'}:
                    proof.require(stream is not None,'T2_RETAG_INVALID');value=proof.decode(stream.read())
                    if member.name=='manifest.json':
                        proof.require(type(value) is list and len(value)==1 and value[0]['RepoTags']==[old_tag],'T2_RETAG_INVALID')
                        value[0]['RepoTags']=[]
                    else:
                        if value.get('mediaType')=='application/vnd.oci.image.manifest.v1+json':
                            value={'schemaVersion':2,'mediaType':'application/vnd.oci.image.index.v1+json','manifests':[value]}
                        proof.require(len(value.get('manifests',[]))==1,'T2_RETAG_INVALID')
                        descriptor=value['manifests'][0];annotations=dict(descriptor.get('annotations') or {})
                        repo,tag=old_tag.rsplit(':',1)
                        proof.require(annotations.get('org.opencontainers.image.ref.name')==tag
                            and annotations.get('io.containerd.image.name') in {'docker.io/'+old_tag,'docker.io/library/'+old_tag},'T2_RETAG_INVALID')
                        annotations.pop('org.opencontainers.image.ref.name');annotations.pop('io.containerd.image.name')
                        descriptor['annotations']=annotations
                    raw=json.dumps(value,separators=(',',':')).encode();member.size=len(raw);stream=io.BytesIO(raw)
                dst.addfile(member,stream)
        os.replace(temporary,archive)
    finally:temporary.unlink(missing_ok=True)


class ReuseSession:
    def __init__(self,builder,frozen,snapshot):
        self.builder,self.frozen,self.snapshot=builder,frozen,snapshot
        self.request=builder.request;self.reference=None;self.reference_doc=None;self.reference_images=None
        self.entries={};self.copy_archives={};self.original_files={};self.original_identities={}
        try:
            self.revocation_raw=proof.read_file(frozen.context/'tools/artifact-revocations.json')
            self.revoked=proof.revocations(self.revocation_raw)
            self.inputs={role:proof.archive_inputs(frozen.archive,role) for role in proof.ROLES}
            self._load_reference()
            self.components=self._components()
        except (OSError,ValueError,KeyError,TypeError,ReleaseError) as exc:raise rejected(exc) from None

    def _file(self,path):
        identity=self._identity(path);raw=proof.read_file(path);key=str(path)
        proof.require(self._identity(path)==identity,'T2_REFERENCE_CHANGED')
        if key in self.original_identities:proof.require(self.original_identities[key]==identity,'T2_REFERENCE_CHANGED')
        self.original_files[key]=proof.digest(raw)
        self.original_identities[key]=identity
        return raw

    @staticmethod
    def _identity(path):
        s=Path(path).lstat()
        return [s.st_dev,s.st_ino,s.st_size,s.st_mode,s.st_uid,s.st_gid,s.st_nlink,s.st_mtime_ns]+([s.st_ctime_ns] if os.name=='posix' else [])

    def _load_reference(self):
        req=self.request
        if req.reuse_from is None:return
        root=req.reuse_from
        result_raw=self._file(root/'result.json');proof.require(proof.digest(result_raw)==req.reuse_from_sha256,'T2_REFERENCE_HASH_CHANGED')
        doc=proof.decode(result_raw)
        proof.require(doc.get('status')=='COMPLETE' and doc.get('cleanup_state')=='COMPLETE'
            and doc.get('output_published') is True and doc.get('publication_state')=='published'
            and doc.get('primary_failure') is None,'T2_REFERENCE_INCOMPLETE')
        proof.hex_value(doc['run_id'],32);proof.hex_value(doc['source_commit'],40)
        proof.require(doc['input_digest']==proof.digest(canonical_json(doc['input_snapshot'])),'T2_REFERENCE_INPUT_CHANGED')
        for phase in ('SOURCE','JAR','IMAGES','EXPORT_VALIDATE','PUBLISH'):
            proof.require(doc['phase_results'][phase]['state']=='COMPLETE','T2_REFERENCE_INCOMPLETE')
        proof.require(doc['phase_results']['PUBLISH']['output']==str(root),'T2_REFERENCE_OUTPUT_MISMATCH')
        journal=root.parent/('.'+root.name+'.native-run-'+doc['run_id'])/'journal.json'
        private=proof.decode(self._file(journal))
        for key in ('run_id','source_commit','input_digest','input_snapshot','phase_results','artifacts','status','cleanup_state'):
            proof.require(private.get(key)==doc.get(key),'T2_REFERENCE_JOURNAL_MISMATCH')
        expected_hashes=doc['phase_results']['EXPORT_VALIDATE']['public_file_hashes']
        for relative,digest in expected_hashes.items():
            proof.path_value(relative);proof.require(proof.digest(self._file(root/relative))==digest,'T2_REFERENCE_FILE_CHANGED')
        images=proof.decode(self._file(root/'MANIFEST.json'));proof.require(len(images)==8)
        proof.require(images==doc['phase_results']['EXPORT_VALIDATE']['manifest'],'T2_REFERENCE_MANIFEST_CHANGED')
        for row in images:
            proof.path_value(row['archive']);proof.require(proof.digest(self._file(root/row['archive']))==row['sha256'],'T2_REFERENCE_ARTIFACT_CHANGED')
            proof.require(row['sha256'] not in self.revoked['revoked_artifact_sha256'],'T2_REVOKED')
            if row['image'].startswith('remote-ops/'):
                component=row['image'].split('/',1)[1].split(':',1)[0]
                original=next(x for x in doc['artifacts'] if x.get('kind')=='image' and x.get('component')==component)
                planned=original['inspect']
            else:planned=doc['input_snapshot']['official_images'][row['image']]['inspect']
            validate_archive(root/row['archive'],row['image'],custom=row['image'].startswith('remote-ops/'),planned=planned)
        proof.require(req.reuse_from_sha256 not in self.revoked['revoked_source_package_sha256'],'T2_REVOKED')
        self.reference=doc;self.reference_images=images
        has_proof=proof.PROOF_FILE in expected_hashes
        proof.require(has_proof==bool(doc.get('t2_manifest')) and has_proof==(root/proof.PROOF_FILE).exists(),'T2_REFERENCE_PROOF_MISSING')
        if has_proof:
            raw=self._file(root/proof.PROOF_FILE)
            proof.require(doc['t2_manifest']=={'path':proof.PROOF_FILE,'sha256':proof.digest(raw)},'T2_REFERENCE_PROOF_CHANGED')
            self.reference_doc=proof.decode(raw)
            self.entries=proof.validate_document(self.reference_doc,doc['source_commit'],images,root=root,
                jar_path=root/proof.JAR_PATH,revoked=self.revoked)
            planned=doc['input_snapshot']['reuse']['components']
            source_receipt=doc['phase_results']['SOURCE']['source']
            source_archive=Path(source_receipt['archive']);proof.require(proof.digest(self._file(source_archive))==source_receipt['archive_digest'],'T2_REFERENCE_SOURCE_CHANGED')
            for role,entry in self.entries.items():
                proof.require(entry['input_files']==planned[role]['input_files'] and entry['toolchain_identity']==planned[role]['toolchain_identity'],'T2_REFERENCE_INPUT_CHANGED')
                proof.require(entry['input_files']==proof.archive_inputs(source_archive,role),'T2_REFERENCE_SOURCE_CHANGED')
                if proof.ROLES[role] is not None:
                    row=next(r for r in images if r['archive']==entry['artifact_path'])
                    proof.validate_image_source(root/row['archive'],row['image'],entry['image_id'],entry['artifact_source_commit'])
                else:
                    proof.validate_jar(root/proof.JAR_PATH,entry['artifact_source_commit'])
        from runtime_release.material import _validate_native
        _validate_native(doc,root,doc['source_commit'])
        expected=set(expected_hashes)|{'result.json'}|{row['archive'] for row in images}
        actual=set()
        for path in root.rglob('*'):
            proof.require(not path.is_symlink(),'T2_REFERENCE_FILE_CHANGED')
            if path.is_file():actual.add(path.relative_to(root).as_posix())
            elif path!=root/'jar':proof.require(False,'T2_REFERENCE_FILE_CHANGED')
        proof.require(actual==expected,'T2_REFERENCE_FILE_CHANGED')
        self.assert_reference()

    def _components(self):
        from .images import resolve_frontend_toolchain
        self.initial_frontend_paths=resolve_frontend_toolchain()
        b=self.builder;s=self.snapshot;result={}
        cache=cache_identity(b.docker,b.journal_required,s['maven']['image_id'],b.run_id)
        self.cache_digest=cache
        for role in proof.ROLES:
            recipe=proof.digest(proof.canonical([r for r in self.inputs[role] if not r['path'].startswith(('frontend/','backend/','gateway/'))]))
            tools={'recipe_digest':recipe}
            if role=='frontend-image':tools.update(node=s['toolchain'].get('node'),npm=s['toolchain'].get('npm'),nginx_image_id=s['official_images']['nginx:1.27-alpine']['image_id'])
            elif role=='guacamole-extension-jar':tools.update(maven_image_id=s['maven']['image_id'],cache_digest=cache)
            else:tools.update(baseline_image_id=s['api_baseline' if role=='backend-image' else 'gateway_baseline']['image_id'])
            identity={'platform':'linux/amd64','tools':tools};action='BUILD'
            reason='ROLE_REUSE_NOT_ENABLED' if role not in proof.REUSABLE else 'NO_REFERENCE'
            old=self.entries.get(role)
            if role in proof.REUSABLE:
                if self.request.reuse_mode=='shadow':reason='SHADOW_BUILD'
                elif self.reference is not None and not self.entries:reason='NO_T2_PROOF'
                elif any(v is None or v=='MISSING' for v in tools.values()):reason='TOOLCHAIN_IDENTITY_UNAVAILABLE'
                elif old is not None:
                    if old['input_files']!=self.inputs[role]:reason='INPUT_CHANGED'
                    elif old['toolchain_identity']!=identity:reason='TOOLCHAIN_CHANGED'
                    else:action,reason='REUSE','INPUT_EQUIVALENT'
            result[role]={'input_files':self.inputs[role],'artifact_source_digest':proof.input_digest(self.inputs[role]),
                'toolchain_identity':identity,'action':action,'reason':reason}
        return result

    def plan(self):
        official={}
        for image,metadata in self.snapshot['official_images'].items():
            source=self.archive_source(image,metadata)
            official[image]={'action':'COPY' if source else 'SAVE','source':str(source[0]) if source else None,'sha256':source[1] if source else None}
        return {'mode':self.request.reuse_mode,'reference':str(self.request.reuse_from) if self.request.reuse_from else None,
            'reference_result_sha256':self.request.reuse_from_sha256,'reference_files':dict(self.original_files),
            'reference_identities':dict(self.original_identities),
            'components':self.components,'official_copy_policy':'SAME_ID_DIGEST_PLATFORM_VALIDATED_ARCHIVE',
            'official_archives':official,
            'archive_target_tag':self.request.image_tag,'revocation_blob':proof.blob(self.revocation_raw)}

    def assert_reference(self):
        for path,digest in self.original_files.items():
            proof.require(self._identity(path)==self.original_identities[path],'T2_REFERENCE_CHANGED')
            proof.require(proof.digest(proof.read_file(Path(path)))==digest,'T2_REFERENCE_CHANGED')

    def assert_dependencies(self):
        m=self.snapshot['maven']['image_id']
        value=cache_identity(self.builder.docker,self.builder.journal_required,m,self.builder.run_id)
        proof.require(value==self.cache_digest,'T2_DEPENDENCY_CHANGED')
        from .images import resolve_frontend_toolchain
        # Version paths/values are re-read by the normal input snapshot on resume;
        # this final check rejects a tool binary selection drift in the run.
        proof.require(resolve_frontend_toolchain()==self.initial_frontend_paths,'T2_DEPENDENCY_CHANGED')
        current=self.builder._toolchain_snapshot()
        proof.require(all(current.get(k)==self.snapshot['toolchain'].get(k) for k in ('node','npm')),'T2_DEPENDENCY_CHANGED')

    def copy(self,source,destination,expected,purpose):
        self.assert_reference();start=time.monotonic();destination.parent.mkdir(parents=True,exist_ok=True)
        journal=self.builder.journal_required
        if destination.exists() or destination.is_symlink():
            proof.require(any(x.get('kind')=='t2-copy-intent' and x.get('source')==str(source)
                and x.get('target')==str(destination) and x.get('expected_sha256')==expected for x in journal.data['artifacts']),'T2_COPY_NOT_OWNED')
            proof.require(proof.digest(proof.read_file(destination))==expected,'T2_COPY_CHANGED')
            journal.record_artifact(kind='t2-copy',path=str(destination),sha256=expected,purpose=purpose,
                recovered_completed_copy=True,wall_seconds=time.monotonic()-start)
            return
        journal.record_artifact(kind='t2-copy-intent',source=str(source),target=str(destination),expected_sha256=expected,purpose=purpose)
        identity=self._identity(source);hasher=__import__('hashlib').sha256()
        fd=os.open(source,os.O_RDONLY|getattr(os,'O_NOFOLLOW',0))
        with os.fdopen(fd,'rb') as reader,destination.open('xb') as stream:
            opened=os.fstat(reader.fileno());proof.require((opened.st_dev,opened.st_ino)==tuple(identity[:2]),'T2_REFERENCE_CHANGED')
            for chunk in iter(lambda:reader.read(8*1024*1024),b''):hasher.update(chunk);stream.write(chunk)
            stream.flush();os.fsync(stream.fileno())
            proof.require(self._identity(source)==identity and hasher.hexdigest()==expected,'T2_REFERENCE_CHANGED')
        destination.chmod(0o644)
        proof.require(sha256_file(destination)==expected,'T2_COPY_CHANGED');self.assert_reference()
        journal.record_artifact(kind='t2-copy',path=str(destination),sha256=expected,purpose=purpose,wall_seconds=time.monotonic()-start)

    def jar(self):
        role='guacamole-extension-jar';old=self.entries[role];source=self.request.reuse_from/proof.JAR_PATH
        proof.validate_jar(source,old['artifact_source_commit'])
        validation=proof.decode(self._file(self.request.reuse_from/'jar/validation.json'))
        receipt=validation['test_receipt'] if validation.get('schema_version')==2 else validation['source_receipt']
        proof.require(type(receipt.get('surefire_tests')) is int and receipt['surefire_tests']>=125
            and receipt.get('surefire_skipped')==0 and type(receipt.get('reports')) is int and receipt['reports']>0
            and receipt['sha256']==old['artifact_sha256'],'T2_JAR_TEST_RECEIPT_INVALID')
        destination=self.builder.run_root_required/'reused-jar'/Path(proof.JAR_PATH).name
        self.copy(source,destination,old['artifact_sha256'],'JAR_REUSE')
        return {'path':str(destination),'sha256':old['artifact_sha256'],'artifact_source_commit':old['artifact_source_commit'],
            'test_receipt':receipt,'t2_reused':True,'origin_validation_sha256':proof.digest(proof.read_file(self.request.reuse_from/'jar/validation.json'))}

    def frontend(self,stage_tag):
        old=self.entries['frontend-image'];docker=self.builder.docker
        original=next(x for x in self.reference['artifacts'] if x.get('kind')=='image' and x.get('component')=='frontend')
        inspect=original['inspect']
        proof.require(inspect['Id']==old['image_id'],'T2_IMAGE_ID_INVALID')
        row=next(r for r in self.reference_images if r['image'].startswith('remote-ops/frontend:'))
        validate_archive(self.request.reuse_from/row['archive'],row['image'],custom=True,planned=inspect)
        self.builder.journal_required.record_owned('image',stage_tag,image_id=old['image_id'],component='frontend',state='INTENT')
        if docker.image_present(old['image_id']):docker.image_tag(old['image_id'],stage_tag)
        else:
            path=self.builder.run_root_required/'reused-frontend'/row['archive']
            self.copy(self.request.reuse_from/row['archive'],path,row['sha256'],'FRONTEND_LOAD_COPY')
            prepare_qualified_retag(path,row['image'])
            helper=self.frozen.context/'tools/rewrite-docker-archive-tag.py'
            result=docker.run_external([__import__('sys').executable,str(helper),'--archive',str(path),'--tag',stage_tag],purpose='T2_FRONTEND_STAGE_RETAG',timeout=600)
            proof.require(result.returncode==0,'T2_RETAG_FAILED')
            validate_archive(path,stage_tag,custom=True,planned=inspect)
            docker.run(('load','--input',str(path)),timeout=600)
        proof.require(docker.image_id(stage_tag)==old['image_id'],'T2_IMAGE_ID_INVALID')
        self.builder.journal_required.record_owned('image',stage_tag,image_id=old['image_id'],component='frontend',state='CONFIRMED')
        return {'component':'frontend','image':'remote-ops/frontend','image_id':old['image_id'],'inspect':inspect,
            'stage_tag':stage_tag,'source_commit':self.request.source_commit,'build_mode':row['build_mode'],
            'artifact_source_commit':old['artifact_source_commit'],'t2_reused':True,'platform':'linux/amd64'}

    def archive_source(self,image,metadata):
        if self.reference is None or self.request.reuse_mode!='auto':return None
        component='frontend' if image.startswith('remote-ops/frontend:') else None
        if component and self.components['frontend-image']['action']!='REUSE':return None
        old=next((r for r in self.reference_images if r['image']==image or component and r['image'].startswith('remote-ops/frontend:')),None)
        if old is None or old['image_id']!=metadata['image_id'] or old['platform']!='linux/amd64':return None
        if not component and old['repo_digest']!=metadata['repo_digest']:return None
        path=self.request.reuse_from/old['archive']
        validate_archive(path,old['image'],custom=bool(component),planned=metadata['inspect'])
        return path,old['sha256']

    def stage_jar(self,row,stage):
        role='guacamole-extension-jar';reused=row.get('t2_reused') is True
        source=Path(row['path']);dest=stage/proof.JAR_PATH;dest.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(source,dest);dest.chmod(0o644);sha=sha256_file(dest)
        if reused:test_receipt=dict(row['test_receipt']);origin=row['artifact_source_commit']
        else:
            test_receipt={k:row[k] for k in ('image','image_id','sha256','reports','surefire_tests','surefire_skipped')}
            test_receipt.update(path=proof.JAR_PATH,source_path=source.relative_to(self.builder.run_root_required).as_posix(),
                validation_path='jar/validation.json',jar_sha256_path='jar/JAR.sha256');origin=self.request.source_commit
        proof.validate_jar(dest,origin)
        document={'schema_version':2,'release_source_commit':self.request.source_commit,'artifact_source_commit':origin,
            'sha256':sha,'build_status':'REUSED' if reused else 'BUILT','test_receipt':test_receipt,
            'origin_validation_sha256':row.get('origin_validation_sha256'),'input_digest':self.builder.journal_required.data['input_digest']}
        (dest.parent/'validation.json').write_bytes(canonical_json(document));(dest.parent/'validation.json').chmod(0o644)
        (dest.parent/'JAR.sha256').write_bytes((sha+'  '+dest.name+'\n').encode());(dest.parent/'JAR.sha256').chmod(0o644)
        staged={'path':proof.JAR_PATH,'sha256':sha,'validation':document}
        self.builder.journal_required.record_artifact(kind='jar-export',**staged);return staged

    def publish_proof(self,manifest,jar_export,stage):
        self.assert_reference();self.assert_dependencies();entries=[]
        for role,component in proof.ROLES.items():
            plan=self.components[role];reuse=plan['action']=='REUSE';old=self.entries.get(role)
            row=next(r for r in manifest if component and r['image'].startswith('remote-ops/'+component+':')) if component else None
            ref=None
            if reuse:
                ref={'native_run_id':self.reference['run_id'],'result_sha256':self.request.reuse_from_sha256,
                    'proof_sha256':self.original_files[str(self.request.reuse_from/proof.PROOF_FILE)],'artifact_sha256':old['artifact_sha256'],
                    'source_image_tags':[],'validation_sha256':None}
                if role=='guacamole-extension-jar':ref['validation_sha256']=self.original_files[str(self.request.reuse_from/'jar/validation.json')]
                if role=='frontend-image':
                    tags=list(old['reused_from_package']['source_image_tags']) if old['reused_from_package'] else []
                    tags.append(next(r['image'] for r in self.reference_images if r['image'].startswith('remote-ops/frontend:')))
                    ref['source_image_tags']=sorted(set(tags))
            entries.append({'artifact_id':role,'artifact_type':'docker-image' if component else 'jar',
                'artifact_version':self.request.image_tag,'artifact_path':row['archive'] if row else proof.JAR_PATH,
                'release_source_commit':self.request.source_commit,'artifact_source_commit':old['artifact_source_commit'] if reuse else self.request.source_commit,
                'artifact_source_digest':plan['artifact_source_digest'],'artifact_sha256':row['sha256'] if row else jar_export['sha256'],
                'toolchain_identity':plan['toolchain_identity'],'build_status':'REUSED' if reuse else 'BUILT',
                'reused_from_package':ref,'input_files':plan['input_files'],'image_id':row['image_id'] if row else None})
        doc={'schema_version':2,'input_identity_algorithm':proof.ALGORITHM,'release_source_commit':self.request.source_commit,'artifacts':entries}
        proof.validate_document(doc,self.request.source_commit,manifest,root=stage,jar_path=stage/proof.JAR_PATH,inputs=self.inputs,revoked=self.revoked)
        for entry in entries:
            if proof.ROLES[entry['artifact_id']] is not None:
                row=next(r for r in manifest if r['archive']==entry['artifact_path'])
                proof.validate_image_source(stage/entry['artifact_path'],row['image'],entry['image_id'],entry['artifact_source_commit'])
        (stage/proof.PROOF_FILE).write_bytes(canonical_json(doc));(stage/proof.PROOF_FILE).chmod(0o644)
        (stage/proof.REVOCATIONS_FILE).write_bytes(self.revocation_raw);(stage/proof.REVOCATIONS_FILE).chmod(0o644)
        self.builder.journal_required.data['t2_manifest']={'path':proof.PROOF_FILE,'sha256':sha256_file(stage/proof.PROOF_FILE)}
