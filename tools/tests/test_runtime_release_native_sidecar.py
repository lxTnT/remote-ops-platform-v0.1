import copy
import hashlib
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).parents[1]))
from runtime_release.material import _validate_native,ReleaseError
from runtime_release.core import canonical_bytes
import test_runtime_release_material as existing
from runtime_release_native_fixture import install_native_receipts


class NativeSidecarTests(unittest.TestCase):
    def setUp(self):
        self.fixture=existing.MaterialTests();self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)
        self.fixture.record_source=existing.SOURCE
        self.record=install_native_receipts(self.fixture)
        self.sidecar=self.fixture.native/'jar/validation.json'

    def test_actual_stage_jar_serialization_is_consumed(self):
        validation=json.loads(self.sidecar.read_bytes())
        self.assertEqual(set(validation),{'schema_version','source_commit','sha256','source_receipt'})
        self.assertNotIn('status',validation)
        value=_validate_native(self.record,self.fixture.native,existing.SOURCE)
        self.assertEqual(value['jar_sha256'],validation['sha256'])

    def test_missing_wrong_type_source_hash_or_receipts_refuse(self):
        original=self.sidecar.read_bytes()
        for mutation in ('empty','schema','boolean-schema','source','hash','missing-receipt','receipt-type',
                         'count-bool','count-string','receipt-hash','receipt-image','receipt-path',
                         'top-unknown','phase-unknown','missing-export','export-hash','export-validation',
                         'jar-artifact','published-artifact','missing-publish','wrong-run','input-digest',
                         'missing-top-source','cleanup','publication','false-published','missing-sidecar','legacy-pass'):
            with self.subTest(mutation=mutation):
                self.sidecar.write_bytes(original)
                data=json.loads(original);record=copy.deepcopy(self.record)
                if mutation=='empty':data={}
                elif mutation=='schema':data['schema_version']=2
                elif mutation=='boolean-schema':data['schema_version']=True
                elif mutation=='source':data['source_commit']='b'*40
                elif mutation=='hash':data['sha256']='b'*64
                elif mutation=='missing-receipt':data.pop('source_receipt')
                elif mutation=='receipt-type':data['source_receipt']=[]
                elif mutation=='count-bool':data['source_receipt']['surefire_tests']=True
                elif mutation=='count-string':data['source_receipt']['reports']='17'
                elif mutation=='receipt-hash':data['source_receipt']['sha256']='b'*64
                elif mutation=='receipt-image':data['source_receipt']['image_id']='invalid'
                elif mutation=='receipt-path':data['source_receipt']['path']='../foreign.jar'
                elif mutation=='top-unknown':record['status']='UNKNOWN'
                elif mutation=='phase-unknown':record['phase_results']['JAR']['state']='UNKNOWN'
                elif mutation=='missing-export':record['phase_results'].pop('EXPORT_VALIDATE')
                elif mutation=='export-hash':record['phase_results']['EXPORT_VALIDATE']['public_file_hashes']['jar/validation.json']='b'*64
                elif mutation=='export-validation':record['phase_results']['EXPORT_VALIDATE']['jar']['validation']['sha256']='b'*64
                elif mutation=='jar-artifact':record['phase_results']['JAR']['artifact']['sha256']='b'*64
                elif mutation=='published-artifact':record['artifacts']=[x for x in record['artifacts'] if x.get('kind')!='jar']
                elif mutation=='missing-publish':record['phase_results'].pop('PUBLISH')
                elif mutation=='wrong-run':record['run_id']='2'*32
                elif mutation=='input-digest':record['input_digest']='b'*64
                elif mutation=='missing-top-source':record.pop('source_commit')
                elif mutation=='cleanup':record['cleanup_state']='PENDING'
                elif mutation=='publication':record['publication_state']='unknown'
                elif mutation=='false-published':record['output_published']=False
                elif mutation=='legacy-pass':data={'status':'PASS','sha256':data['sha256'],'source_commit':existing.SOURCE}
                else:self.sidecar.unlink()
                if mutation!='missing-sidecar':self.sidecar.write_bytes(canonical_bytes(data))
                with self.assertRaises(ReleaseError):_validate_native(record,self.fixture.native,existing.SOURCE)
