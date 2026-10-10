"""Synthetic artifacts with the actual native producer's sidecar serialization."""
import copy
import hashlib
import json
import shutil
from types import SimpleNamespace
from native_build.pipeline import NativeCandidateBuilder
from native_build.transaction import canonical_json


def install_native_receipts(fixture):
    output=fixture.native
    jar=output/'jar/remote-ops-guacamole-extension-0.1.0.jar'
    run_root=fixture.root/('.synthetic-native.native-run-'+'1'*32)
    source=run_root/'attempts/jar-1/gateway/guacamole-extension/production/target'/jar.name
    source.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(jar,source)
    digest=hashlib.sha256(source.read_bytes()).hexdigest()
    row={'image':'maven:remote-ops-offline-b595d844','image_id':'sha256:'+'9'*64,
         'path':str(source),'validation_path':str(source.parent/'validation.json'),
         'jar_sha256_path':str(source.parent/'JAR.sha256'),'sha256':digest,
         'surefire_tests':182,'surefire_skipped':0,'reports':17}
    class Journal:
        def __init__(self):self.data={'artifacts':[{'kind':'jar',**row}]}
        def record_artifact(self,kind,**values):self.data['artifacts'].append({'kind':kind,**values})
    journal=Journal()
    builder=NativeCandidateBuilder.__new__(NativeCandidateBuilder)
    builder.request=SimpleNamespace(source_commit=fixture.record_source)
    builder.run_root=run_root;builder.journal=journal
    staged=builder._stage_jar(row,output)
    # Native executes on Linux; keep its text sidecar LF in a Windows fixture.
    sidecar=output/'jar/JAR.sha256'
    sidecar.write_bytes(sidecar.read_bytes().replace(b'\r\n',b'\n'))
    record=json.loads((output/'result.json').read_bytes())
    record.update(schema_version=1,run_id='1'*32,status='COMPLETE',cleanup_state='COMPLETE',
                  publication_state='published',output_published=True,primary_failure=None)
    record['artifacts']=[item for item in record['artifacts'] if item.get('kind') not in {'jar','jar-export'}]+journal.data['artifacts']
    record['phase_results']['JAR']['artifact']=copy.deepcopy(row)
    hashes={path:hashlib.sha256((output/path).read_bytes()).hexdigest() for path in (
        'MANIFEST.json','MANIFEST.sha256','ARCHIVES.sha256','SOURCE-COMMIT.txt',
        'jar/'+jar.name,'jar/validation.json','jar/JAR.sha256')}
    record['phase_results']['EXPORT_VALIDATE'].update(jar=staged,
        manifest=json.loads((output/'MANIFEST.json').read_bytes()),public_file_hashes=hashes)
    record['phase_results']['PUBLISH']['output']=str(output)
    record['input_snapshot']={'source_commit':fixture.record_source,'image_tag':'synthetic-native'}
    record['input_digest']=hashlib.sha256(canonical_json(record['input_snapshot'])).hexdigest()
    (output/'result.json').write_bytes(canonical_json(record))
    return record
