"""Stdlib T2 identity and proof ABI shared by producer and sealed consumers."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tarfile
import unicodedata
import zipfile
from pathlib import Path

ALGORITHM = 'git-path-mode-blob-v1'
PROOF_FILE = 'ARTIFACT-MANIFEST-V2.json'
REVOCATIONS_FILE = 'artifact-revocations.json'
ROLES = {'backend-image': 'api', 'gateway-image': 'gateway', 'frontend-image': 'frontend',
         'guacamole-extension-jar': None}
REUSABLE = {'frontend-image', 'guacamole-extension-jar'}
JAR_PATH = 'jar/remote-ops-guacamole-extension-0.1.0.jar'
ENTRY_FIELDS = {'artifact_id', 'artifact_type', 'artifact_version', 'artifact_path', 'release_source_commit',
    'artifact_source_commit', 'artifact_source_digest', 'artifact_sha256', 'toolchain_identity',
    'build_status', 'reused_from_package', 'input_files', 'image_id'}
REF_FIELDS = {'native_run_id', 'result_sha256', 'proof_sha256', 'artifact_sha256','source_image_tags','validation_sha256'}


class ProofError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def require(value, code='T2_PROOF_INVALID'):
    if not value:
        raise ProofError(code)


def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False)+'\n').encode('utf-8')


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def blob(raw):
    return hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()


def hex_value(value, length=64):
    require(type(value) is str and re.fullmatch('[0-9a-f]{'+str(length)+'}', value), 'T2_IDENTITY_INVALID')
    return value


def path_value(value):
    require(type(value) is str and value and '\\' not in value and not value.startswith('/')
            and not re.match(r'^[A-Za-z]:', value), 'T2_PATH_INVALID')
    try:
        value.encode('utf-8', 'strict')
    except UnicodeError:
        raise ProofError('T2_PATH_INVALID') from None
    require(not any(unicodedata.category(c) in {'Cc', 'Cs'} for c in value)
            and not any(p in {'', '.', '..'} for p in value.split('/')), 'T2_PATH_INVALID')
    return value


def exact(value, keys):
    require(type(value) is dict and set(value) == set(keys), 'T2_SCHEMA_INVALID')


def decode(raw):
    def pairs(items):
        result = {}
        for k, v in items:
            require(k not in result, 'T2_JSON_DUPLICATE')
            result[k] = v
        return result
    try:
        if isinstance(raw,bytes):raw=raw.decode('utf-8','strict')
        return json.loads(raw, object_pairs_hook=pairs, parse_constant=lambda _: require(False, 'T2_JSON_INVALID'))
    except (UnicodeError, ValueError) as exc:
        if isinstance(exc, ProofError):raise
        raise ProofError('T2_JSON_INVALID') from None


def read_file(path, *, limit=None):
    path = Path(path)
    require(path.is_absolute() and path.resolve() == path, 'T2_FILE_UNTRUSTED')
    for p in path.parents:
        s = p.lstat()
        require(stat.S_ISDIR(s.st_mode) and not p.is_symlink(), 'T2_FILE_UNTRUSTED')
        if os.name == 'posix':
            require(s.st_uid == 0 and (not s.st_mode & 0o022 or s.st_mode & stat.S_ISVTX), 'T2_FILE_UNTRUSTED')
    before = path.lstat()
    require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1, 'T2_FILE_UNTRUSTED')
    if os.name == 'posix':require(before.st_uid == 0 and not before.st_mode & 0o022, 'T2_FILE_UNTRUSTED')
    if limit is not None:require(before.st_size <= limit, 'T2_FILE_TOO_LARGE')
    def identity(s):
        return (s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_mode,s.st_uid,s.st_gid,s.st_nlink,
                s.st_ctime_ns if os.name=='posix' else None)
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    with os.fdopen(fd, 'rb') as stream:
        require(identity(os.fstat(stream.fileno())) == identity(before), 'T2_FILE_CHANGED')
        raw = stream.read()
        require(identity(before) == identity(os.fstat(stream.fileno())) == identity(path.lstat()), 'T2_FILE_CHANGED')
    return raw


def input_digest(rows):
    require(type(rows) is list and rows, 'T2_INPUTS_INVALID')
    names = []
    data = []
    for row in rows:
        exact(row, {'path', 'mode', 'blob'})
        name = path_value(row['path'])
        require(type(row['mode']) is str and row['mode'] in {'100644', '100755'}, 'T2_INPUT_MODE_INVALID')
        oid = hex_value(row['blob'],40)
        names.append(name);data.append(f"{name}\t{row['mode']}\t{oid}\n")
    require(names == sorted(set(names)), 'T2_INPUT_ORDER_INVALID')
    return 'sha256:'+digest(''.join(data).encode('utf-8'))


def select_inputs(entries, descriptor, descriptor_path):
    require(type(descriptor) is dict and type(descriptor.get('schema_version')) is int and descriptor.get('schema_version') == 1
            and type(descriptor.get('artifact_id')) is str and descriptor.get('artifact_id') in ROLES, 'T2_DESCRIPTOR_INVALID')
    require(set(descriptor) <= {'schema_version','artifact_id','artifact_type','tracked_roots','tracked_files','tracked_file_metadata'},'T2_DESCRIPTOR_INVALID')
    selected = {path_value(descriptor_path)}
    for key in ('tracked_roots', 'tracked_files'):
        values = descriptor.get(key)
        require(type(values) is list and len(values) == len(set(values)), 'T2_DESCRIPTOR_INVALID')
        for value in values:
            value = path_value(value)
            matches = [p for p in entries if p.startswith(value+'/') and not set(p.split('/')) & {'target','dist','node_modules','__pycache__'}] if key == 'tracked_roots' else [value]
            require(matches and all(p in entries for p in matches), 'T2_SELECTOR_MISSING')
            selected.update(matches)
    rows = [dict(path=p, **entries[p]) for p in sorted(selected)]
    input_digest(rows)
    return rows


def git_inputs(repository, source, role):
    hex_value(source,40);require(role in ROLES)
    env={**os.environ,'GIT_NO_LAZY_FETCH':'1','GIT_NO_REPLACE_OBJECTS':'1','GIT_OPTIONAL_LOCKS':'0'}
    def git(*args):
        r=subprocess.run(['git','-C',str(repository),*args],capture_output=True,env=env)
        require(r.returncode == 0,'T2_GIT_INVALID');return r.stdout
    entries={}
    for raw in git('ls-tree','-rz',source).split(b'\0'):
        if not raw:continue
        header,name=raw.split(b'\t',1)
        try:name=name.decode('utf-8','strict')
        except UnicodeError:raise ProofError('T2_PATH_INVALID') from None
        path_value(name);mode,kind,oid=header.decode('ascii').split()
        require(kind=='blob' and mode in {'100644','100755'},'T2_INPUT_MODE_INVALID')
        require(name not in entries,'T2_INPUTS_INVALID');entries[name]={'mode':mode,'blob':oid}
    descriptor_path='tools/artifact-inputs/'+role+'.json'
    descriptor=decode(git('show',source+':'+descriptor_path))
    return select_inputs(entries,descriptor,descriptor_path)


def archive_inputs(archive, role):
    entries={};descriptor_path='tools/artifact-inputs/'+role+'.json';descriptor=None
    with tarfile.open(archive,'r:') as stream:
        for member in stream:
            if member.isdir():continue
            path_value(member.name)
            require(member.isfile() and member.name not in entries,'T2_INPUT_MODE_INVALID')
            raw=stream.extractfile(member).read()
            entries[member.name]={'mode':'100755' if member.mode & 0o111 else '100644','blob':blob(raw)}
            if member.name==descriptor_path:descriptor=decode(raw)
    require(descriptor is not None,'T2_DESCRIPTOR_INVALID')
    return select_inputs(entries,descriptor,descriptor_path)


def revocations(raw):
    doc=decode(raw);exact(doc,{'schema_version','revoked_artifact_sha256','revoked_source_package_sha256'})
    require(type(doc['schema_version']) is int and doc['schema_version']==1)
    for key in ('revoked_artifact_sha256','revoked_source_package_sha256'):
        require(type(doc[key]) is list and len(doc[key])==len(set(doc[key])))
        for value in doc[key]:hex_value(value)
    return doc


def validate_document(doc, release, images, *, root=None, jar_path=None, inputs=None, revoked=None):
    exact(doc,{'schema_version','input_identity_algorithm','release_source_commit','artifacts'})
    require(type(doc['schema_version']) is int and doc['schema_version']==2 and doc['input_identity_algorithm']==ALGORITHM
            and doc['release_source_commit']==hex_value(release,40))
    require(type(doc['artifacts']) is list and len(doc['artifacts'])==4)
    by_role={}
    image_by_component={}
    for row in images:
        for role,component in ROLES.items():
            if component and row['image'].startswith('remote-ops/'+component+':'):image_by_component[component]=row
    for entry in doc['artifacts']:
        exact(entry,ENTRY_FIELDS);role=entry['artifact_id']
        require(type(role) is str and role in ROLES and role not in by_role);by_role[role]=entry
        require(entry['artifact_type']==('jar' if ROLES[role] is None else 'docker-image'))
        require(type(entry['artifact_version']) is str and re.fullmatch(r'\S+',entry['artifact_version']))
        path_value(entry['artifact_path']);hex_value(entry['artifact_source_commit'],40);hex_value(entry['artifact_sha256'])
        require(entry['release_source_commit']==release and input_digest(entry['input_files'])==entry['artifact_source_digest'])
        if inputs is not None:require(entry['input_files']==inputs[role],'T2_CURRENT_INPUT_MISMATCH')
        require(type(entry['toolchain_identity']) is dict and entry['toolchain_identity'].get('platform')=='linux/amd64')
        require(set(entry['toolchain_identity'])=={'platform','tools'} and type(entry['toolchain_identity']['tools']) is dict)
        expected_tools={'recipe_digest','baseline_image_id'} if role not in REUSABLE else (
            {'recipe_digest','node','npm','nginx_image_id'} if role=='frontend-image' else {'recipe_digest','maven_image_id','cache_digest'})
        exact(entry['toolchain_identity']['tools'],expected_tools)
        require(entry['toolchain_identity']['tools'] and all(type(k) is str and (v is None or type(v) is str and v) for k,v in entry['toolchain_identity']['tools'].items()))
        require(type(entry['build_status']) is str and entry['build_status'] in {'BUILT','REUSED'})
        if entry['build_status']=='BUILT':
            require(entry['artifact_source_commit']==release and entry['reused_from_package'] is None)
        else:
            require(role in REUSABLE and all(v is not None for v in entry['toolchain_identity']['tools'].values()),'T2_ROLE_REUSE_FORBIDDEN')
            ref=entry['reused_from_package'];exact(ref,REF_FIELDS);hex_value(ref['native_run_id'],32)
            for key in REF_FIELDS-{'native_run_id','source_image_tags','validation_sha256'}:hex_value(ref[key])
            if role=='guacamole-extension-jar':hex_value(ref['validation_sha256'])
            else:require(ref['validation_sha256'] is None)
            tags=ref['source_image_tags'];require(type(tags) is list and tags==sorted(set(tags)))
            require(all(type(tag) is str and re.fullmatch(r'remote-ops/frontend:[A-Za-z0-9_.-]+',tag) for tag in tags))
            require(bool(tags) if role=='frontend-image' else not tags)
            if revoked is not None:
                require(ref['result_sha256'] not in revoked['revoked_source_package_sha256'] and ref['artifact_sha256'] not in revoked['revoked_artifact_sha256'],'T2_REVOKED')
        if revoked is not None:require(entry['artifact_sha256'] not in revoked['revoked_artifact_sha256'],'T2_REVOKED')
        if ROLES[role] is None:
            require(entry['image_id'] is None and entry['artifact_path']==JAR_PATH)
            path=Path(jar_path) if jar_path is not None else Path(root)/JAR_PATH if root is not None else None
        else:
            row=image_by_component[ROLES[role]]
            require(entry['image_id']==row['image_id'] and re.fullmatch(r'sha256:[0-9a-f]{64}',entry['image_id']))
            require(entry['artifact_path']==row['archive'] and entry['artifact_sha256']==row['sha256'])
            path=Path(root)/row['archive'] if root is not None else None
        if path is not None:require(digest(read_file(path))==entry['artifact_sha256'],'T2_ARTIFACT_CHANGED')
    return by_role


def validate_native_binding(doc,record):
    planned=record['input_snapshot']['reuse'];require(planned['mode'] in {'shadow','auto'})
    for entry in doc['artifacts']:
        role=entry['artifact_id'];component=planned['components'][role]
        require(component['action'] in {'BUILD','REUSE'},'T2_PLAN_PROOF_MISMATCH')
        require(entry['input_files']==component['input_files'] and entry['artifact_source_digest']==component['artifact_source_digest']
                and entry['toolchain_identity']==component['toolchain_identity'],'T2_PLAN_PROOF_MISMATCH')
        require(entry['build_status']==('REUSED' if component['action']=='REUSE' else 'BUILT'),'T2_PLAN_PROOF_MISMATCH')
        if entry['build_status']=='REUSED':
            ref=entry['reused_from_package'];require(ref['result_sha256']==planned['reference_result_sha256'])
            require(ref['proof_sha256']==planned['reference_files'][str(Path(planned['reference'])/PROOF_FILE)])
            if role=='guacamole-extension-jar':require(ref['validation_sha256']==planned['reference_files'][str(Path(planned['reference'])/'jar/validation.json')])


def validate_jar(path, source):
    # Same production class/POC contract, without inventing a new Surefire run.
    with zipfile.ZipFile(path) as stream:
        names=stream.namelist();manifests=[n for n in names if n.lower()=='meta-inf/manifest.mf']
        require(len(manifests)==1 and re.findall(r'(?im)^RemoteOps-Source-Commit:\s*([0-9a-f]{40})\s*$',stream.read(manifests[0]).decode())==[source],'T2_JAR_SOURCE_INVALID')
        require(names.count('guac-manifest.json')==1,'T2_JAR_INVALID')
        text=stream.read('guac-manifest.json').decode()
        for name in ('ProductionAuthenticationProvider','ProductionTunnelEventListener'):
            require('org.apache.guacamole.remoteops.'+name in text,'T2_JAR_INVALID')
        require(not re.search('remoteops.poc|fe012-04-poc|synthetic|companion',text,re.I),'T2_JAR_INVALID')
        for name in ('ProductionAuthenticationProvider','ProductionTunnelEventListener','LeaseTransferStatusMonitor',
                     'LeaseTransferRegistry','LeaseTransferPathResolver','LeaseTransferProtocol','LeaseTransferInterpreter'):
            require(names.count('org/apache/guacamole/remoteops/'+name+'.class')==1,'T2_JAR_INVALID')
        require(not any(re.search(r'^org/apache/guacamole/remoteops/poc/|Fe01204AuditStartFault|Companion|SyntheticLease|GenerationMarker|guac-manifest-fe012-04-poc\.json|remoteops-fe012-04-poc',name,re.I) for name in names),'T2_JAR_INVALID')


def validate_sidecar(value, release, origin, sha, *, input_identity=None):
    exact(value,{'schema_version','release_source_commit','artifact_source_commit','sha256','build_status',
                 'test_receipt','origin_validation_sha256','input_digest'})
    require(type(value['schema_version']) is int and value['schema_version']==2
            and value['release_source_commit']==release and value['artifact_source_commit']==origin
            and value['sha256']==sha,'T2_JAR_SIDECAR_INVALID')
    hex_value(value['input_digest'])
    if input_identity is not None:require(value['input_digest']==input_identity,'T2_JAR_SIDECAR_INVALID')
    require(value['build_status'] in {'BUILT','REUSED'})
    if value['build_status']=='BUILT':require(origin==release and value['origin_validation_sha256'] is None)
    else:hex_value(value['origin_validation_sha256'])
    receipt=value['test_receipt']
    exact(receipt,{'image','image_id','sha256','reports','surefire_tests','surefire_skipped','path','source_path','validation_path','jar_sha256_path'})
    require(type(receipt['image']) is str and receipt['image'] and re.fullmatch(r'sha256:[0-9a-f]{64}',receipt['image_id']))
    require(receipt['sha256']==sha and receipt['path']==JAR_PATH and receipt['validation_path']=='jar/validation.json'
            and receipt['jar_sha256_path']=='jar/JAR.sha256')
    path_value(receipt['source_path'])
    require(type(receipt['reports']) is int and receipt['reports']>0 and type(receipt['surefire_tests']) is int
            and receipt['surefire_tests']>=125 and type(receipt['surefire_skipped']) is int and receipt['surefire_skipped']==0,'T2_JAR_TEST_RECEIPT_INVALID')


def validate_image_source(path, image, image_id, source):
    with tarfile.open(path,'r:') as stream:
        members=stream.getmembers();names=[m.name for m in members]
        require(len(names)==len(set(names)),'T2_ARCHIVE_INVALID')
        by_name={m.name:m for m in members}
        for name in names:path_value(name.rstrip('/'))
        def member(name):
            require(name in by_name and by_name[name].isfile(),'T2_ARCHIVE_INVALID')
            return stream.extractfile(by_name[name]).read()
        def descriptor_payload(descriptor):
            require(type(descriptor) is dict,'T2_ARCHIVE_INVALID')
            oid=descriptor.get('digest');size=descriptor.get('size')
            require(type(oid) is str and re.fullmatch('sha256:[0-9a-f]{64}',oid)
                    and type(size) is int and size>0,'T2_ARCHIVE_INVALID')
            raw=member('blobs/sha256/'+oid[7:])
            require(digest(raw)==oid[7:] and len(raw)==size,'T2_ARCHIVE_INVALID')
            return raw
        legacy=decode(member('manifest.json'));require(type(legacy) is list and len(legacy)==1)
        row=legacy[0];require(row['RepoTags']==[image],'T2_ARCHIVE_INVALID')
        config_name=path_value(row['Config']);config_raw=member(config_name)
        require(config_name=='blobs/sha256/'+digest(config_raw),'T2_ARCHIVE_INVALID')
        config=decode(config_raw);require(config.get('architecture')=='amd64' and config.get('os')=='linux')
        require(config.get('config',{}).get('Labels',{}).get('org.opencontainers.image.revision')==source,'T2_IMAGE_SOURCE_INVALID')
        index=decode(member('index.json'));descriptors=index.get('manifests')
        require(index.get('schemaVersion')==2 and index.get('mediaType') in {
            'application/vnd.oci.image.index.v1+json','application/vnd.oci.image.manifest.v1+json'},'T2_ARCHIVE_INVALID')
        if index.get('mediaType')=='application/vnd.oci.image.manifest.v1+json':descriptors=[index]
        require(type(descriptors) is list and len(descriptors)==1 and descriptors[0]['digest']==image_id,'T2_IMAGE_ID_INVALID')
        descriptor=descriptors[0]
        for _ in range(4):
            value=decode(descriptor_payload(descriptor))
            require(value.get('schemaVersion')==2 and value.get('mediaType')==descriptor.get('mediaType'),'T2_ARCHIVE_INVALID')
            if value.get('mediaType')=='application/vnd.oci.image.index.v1+json':
                children=value.get('manifests');require(type(children) is list,'T2_ARCHIVE_INVALID')
                targets=[d for d in children if type(d) is dict and type(d.get('platform')) is dict
                         and d['platform'].get('os')=='linux' and d['platform'].get('architecture')=='amd64']
                require(len(targets)==1,'T2_ARCHIVE_INVALID');descriptor=targets[0];continue
            require(value.get('mediaType')=='application/vnd.oci.image.manifest.v1+json','T2_ARCHIVE_INVALID')
            require(value.get('config',{}).get('digest')=='sha256:'+digest(config_raw),'T2_IMAGE_ID_INVALID')
            require(descriptor_payload(value['config'])==config_raw,'T2_IMAGE_ID_INVALID')
            layers=value.get('layers');require(type(layers) is list and len(layers)==len(row['Layers']))
            for layer,name in zip(layers,row['Layers']):
                require(name=='blobs/sha256/'+layer['digest'][7:]);descriptor_payload(layer)
            return
        raise ProofError('T2_ARCHIVE_INVALID')


def load_runtime(root):
    """No Git in the runtime trust path: bind the entire proof to flat manifest."""
    root=Path(root).resolve();version=decode(read_file(root/'VERSION.json',limit=8*1024*1024))
    lines=read_file(root/'MANIFEST-SHA256.txt',limit=8*1024*1024).decode().splitlines();manifest={}
    for line in lines:
        sha,name=line.split('  ',1);path_value(name);hex_value(sha);require(name not in manifest);manifest[name]=sha
    require(manifest.get('VERSION.json')==digest(read_file(root/'VERSION.json')),'T2_MATERIAL_BINDING_INVALID')
    if 'artifact_manifest' not in version:
        require(not (root/PROOF_FILE).exists(),'T2_UNDECLARED_PROOF')
        return version, None
    summary=version['artifact_manifest']
    exact(summary,{'path','sha256'});require(summary['path']==PROOF_FILE)
    raw=read_file(root/PROOF_FILE,limit=8*1024*1024)
    require(digest(raw)==summary['sha256']==manifest.get(PROOF_FILE),'T2_MATERIAL_BINDING_INVALID')
    rev_raw=read_file(root/REVOCATIONS_FILE,limit=8*1024*1024)
    require(digest(rev_raw)==manifest.get(REVOCATIONS_FILE),'T2_MATERIAL_BINDING_INVALID')
    images_path=root/'offline-images/MANIFEST.json';images_raw=read_file(images_path)
    require(digest(images_raw)==manifest.get('offline-images/MANIFEST.json'),'T2_MATERIAL_BINDING_INVALID')
    images=decode(images_raw);doc=decode(raw);jar=root/'extensions/remote-ops-guacamole.jar'
    entries=validate_document(doc,version['source_commit'],images,root=root/'offline-images',jar_path=jar,revoked=revocations(rev_raw))
    for role,entry in entries.items():
        relative='extensions/remote-ops-guacamole.jar' if ROLES[role] is None else 'offline-images/'+entry['artifact_path']
        require(manifest.get(relative)==entry['artifact_sha256'],'T2_MATERIAL_BINDING_INVALID')
        require(any(r['path']=='tools/artifact-revocations.json' and r['blob']==blob(rev_raw) for r in entry['input_files']),'T2_REVOCATIONS_UNBOUND')
        if ROLES[role] is None:
            validate_jar(jar,entry['artifact_source_commit'])
            sidecar='extensions/remote-ops-guacamole.jar.validation.json';raw=read_file(root/sidecar,limit=8*1024*1024)
            require(digest(raw)==manifest.get(sidecar),'T2_MATERIAL_BINDING_INVALID')
            value=decode(raw);validate_sidecar(value,version['source_commit'],entry['artifact_source_commit'],entry['artifact_sha256'],input_identity=version['native_input_digest'])
            require(value['build_status']==entry['build_status'])
            if entry['reused_from_package'] is not None:require(value['origin_validation_sha256']==entry['reused_from_package']['validation_sha256'])
        else:
            image=next(r['image'] for r in images if r['archive']==entry['artifact_path'])
            validate_image_source(root/relative,image,entry['image_id'],entry['artifact_source_commit'])
    return version,entries


def artifact_source(root, role):
    version,entries=load_runtime(root)
    require(role in ROLES,'T2_ROLE_INVALID')
    return entries[role]['artifact_source_commit'] if entries is not None else version['source_commit']


def main(argv=None):
    parser=argparse.ArgumentParser();parser.add_argument('--root',required=True);parser.add_argument('--role',choices=tuple(ROLES),required=True)
    parser.add_argument('--field',choices=['source','source-tags'],default='source')
    try:
        args=parser.parse_args(argv)
        if args.field=='source':print(artifact_source(args.root,args.role))
        else:
            _,entries=load_runtime(args.root);entry=entries[args.role] if entries is not None else None
            if entry is not None and entry['reused_from_package'] is not None:
                print('\n'.join(entry['reused_from_package']['source_image_tags']))
        return 0
    except (ProofError,OSError,ValueError,KeyError,zipfile.BadZipFile):
        print('T2_PROOF_REJECTED',file=sys.stderr);return 1


if __name__=='__main__':raise SystemExit(main())
