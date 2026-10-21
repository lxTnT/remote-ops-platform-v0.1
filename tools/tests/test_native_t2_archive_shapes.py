"""T2 graph selection and the real proof publisher; no build/daemon IO."""
import io
import json
import sys
import tarfile
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).parents[1]))
from native_build.reuse import ReuseSession
from runtime_release import artifact_proof as proof

SOURCE='a'*40
OTHER='b'*40
MANIFEST='application/vnd.oci.image.manifest.v1+json'
INDEX='application/vnd.oci.image.index.v1+json'


def image_archive(path,shape,*,component='frontend',broken=None):
    blobs={}
    def add(raw):
        oid='sha256:'+proof.digest(raw);blobs['blobs/sha256/'+oid[7:]]=raw;return oid
    def descriptor(oid,media,**extra):
        return {'digest':oid,'size':len(blobs['blobs/sha256/'+oid[7:]]),'mediaType':media,**extra}
    layer=add(b'real file IO fixture layer')
    config=add(proof.canonical({'architecture':'amd64','os':'linux',
        'config':{'Labels':{'org.opencontainers.image.revision':OTHER if broken=='source' else SOURCE}},
        'rootfs':{'type':'layers','diff_ids':[layer]}}))
    config_descriptor=descriptor(config,'application/vnd.oci.image.config.v1+json')
    layer_descriptor=descriptor(layer,'application/vnd.oci.image.layer.v1.tar')
    if broken=='config':config_descriptor=descriptor(add(b'{}'),'application/vnd.oci.image.config.v1+json')
    if broken=='config-size':config_descriptor['size']+=1
    if broken=='layer-digest':layer_descriptor['digest']='sha256:'+'f'*64
    if broken=='layer-size':layer_descriptor['size']+=1
    leaf=add(proof.canonical({'schemaVersion':2,'mediaType':MANIFEST,'config':config_descriptor,'layers':[layer_descriptor]}))
    target=descriptor(leaf,MANIFEST,platform={'os':'linux','architecture':'amd64'})
    if broken=='leaf-size':target['size']+=1
    if shape=='direct':
        index=descriptor(leaf,MANIFEST,schemaVersion=2);root=leaf
    else:
        children=[target]
        if broken=='no-target':target['platform']['architecture']='arm64'
        if broken=='multiple-targets':children.append(dict(target))
        if shape=='attested':
            attestation_layer=add(b'attestation fixture bytes')
            attestation_config=add(proof.canonical({'architecture':'unknown','os':'unknown'}))
            attestation=add(proof.canonical({'schemaVersion':2,'mediaType':MANIFEST,
                'config':descriptor(attestation_config,'application/vnd.oci.image.config.v1+json'),
                'layers':[descriptor(attestation_layer,'application/vnd.in-toto+json')]}))
            children.insert(0,descriptor(attestation,MANIFEST,platform={'os':'unknown','architecture':'unknown'},
                annotations={'vnd.docker.reference.type':'attestation-manifest','vnd.docker.reference.digest':leaf}))
        root=add(proof.canonical({'schemaVersion':2,'mediaType':INDEX,'manifests':children}))
        index={'schemaVersion':2,'mediaType':INDEX,'manifests':[descriptor(root,INDEX)]}
    image='remote-ops/'+component+':shape'
    legacy=[{'Config':'blobs/sha256/'+config[7:],'RepoTags':[image],'Layers':['blobs/sha256/'+layer[7:]]}]
    if broken=='blob-digest':blobs['blobs/sha256/'+leaf[7:]]+=b' '
    if broken=='layer-blob':blobs['blobs/sha256/'+layer[7:]]+=b'changed'
    members=blobs|{'manifest.json':proof.canonical(legacy),'index.json':proof.canonical(index)}
    path.parent.mkdir(parents=True,exist_ok=True)
    with tarfile.open(path,'w:') as t:
        for name,raw in members.items():
            m=tarfile.TarInfo(name);m.size=len(raw);t.addfile(m,io.BytesIO(raw))
    path.chmod(0o644)
    return {'image':image,'image_id':'sha256:'+'f'*64 if broken=='root-id' else root,
            'archive':path.name,'sha256':proof.digest(path.read_bytes())}


class T2ArchiveShapesTests(unittest.TestCase):
    def test_direct_single_nested_and_runtime_plus_attestation(self):
        with TemporaryDirectory() as temp:
            for shape in ('direct','nested','attested'):
                with self.subTest(shape=shape):
                    path=Path(temp)/('image-'+shape+'.tar');row=image_archive(path,shape)
                    proof.validate_image_source(path,row['image'],row['image_id'],SOURCE)

    def test_ambiguous_platforms_and_original_integrity_gates(self):
        with TemporaryDirectory() as temp:
            for broken in ('no-target','multiple-targets','root-id','config','config-size',
                           'source','layer-digest','layer-size','layer-blob','leaf-size','blob-digest'):
                with self.subTest(broken=broken):
                    path=Path(temp)/(broken+'.tar');row=image_archive(path,'attested',broken=broken)
                    with self.assertRaises(proof.ProofError):
                        proof.validate_image_source(path,row['image'],row['image_id'],SOURCE)

    def test_producer_validates_graphs_before_publishing_proof(self):
        with TemporaryDirectory() as temp:
            for broken in (None,'no-target'):
                with self.subTest(frontend=broken or 'attested'):
                    stage=Path(temp)/('valid' if broken is None else 'invalid');stage.mkdir()
                    manifest=[image_archive(stage/(component+'.tar'),shape,component=component,
                        broken=broken if component=='frontend' else None)
                        for component,shape in (('api','direct'),('gateway','nested'),('frontend','attested'))]
                    jar=stage/proof.JAR_PATH;jar.parent.mkdir();jar.write_bytes(b'publisher jar metadata fixture');jar.chmod(0o644)
                    session=ReuseSession.__new__(ReuseSession)
                    session.request=SimpleNamespace(source_commit=SOURCE,image_tag='shape')
                    session.builder=SimpleNamespace(journal_required=SimpleNamespace(data={}))
                    session.original_files={};session.entries={};session.inputs={};session.components={}
                    session.revocation_raw=proof.canonical({'schema_version':1,'revoked_artifact_sha256':[],
                        'revoked_source_package_sha256':[]});session.revoked=proof.revocations(session.revocation_raw)
                    for role in proof.ROLES:
                        inputs=[{'path':'recipe.py','mode':'100644','blob':'c'*40}]
                        tools={'recipe_digest':'d'*64}
                        if role=='frontend-image':tools.update(node='v24.18.0',npm='11.16.0',nginx_image_id='sha256:'+'e'*64)
                        elif role=='guacamole-extension-jar':tools.update(maven_image_id='sha256:'+'e'*64,cache_digest='e'*64)
                        else:tools['baseline_image_id']='sha256:'+'e'*64
                        session.inputs[role]=inputs
                        session.components[role]={'action':'BUILD','input_files':inputs,
                            'artifact_source_digest':proof.input_digest(inputs),
                            'toolchain_identity':{'platform':'linux/amd64','tools':tools}}
                    # Only unrelated live tool/cache IO is stubbed. Publisher, document,
                    # TAR parser, platform selection, file hashing and source checks are real.
                    with patch.object(session,'assert_dependencies'),patch.object(proof,'validate_image_source',wraps=proof.validate_image_source) as reader:
                        if broken:
                            with self.assertRaises(proof.ProofError):session.publish_proof(manifest,{'sha256':proof.digest(jar.read_bytes())},stage)
                            self.assertFalse((stage/proof.PROOF_FILE).exists())
                            self.assertNotIn('t2_manifest',session.builder.journal_required.data)
                        else:
                            session.publish_proof(manifest,{'sha256':proof.digest(jar.read_bytes())},stage)
                            doc=json.loads((stage/proof.PROOF_FILE).read_text())
                            self.assertEqual(len(doc['artifacts']),4)
                            self.assertEqual(session.builder.journal_required.data['t2_manifest']['sha256'],proof.digest((stage/proof.PROOF_FILE).read_bytes()))
                        self.assertEqual(reader.call_count,3)


if __name__=='__main__':unittest.main()
