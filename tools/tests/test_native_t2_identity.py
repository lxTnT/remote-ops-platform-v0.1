"""Production Git identity, one shared rejection matrix, no Docker required."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).parents[1]))
from runtime_release import artifact_proof as proof


class GitIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.git('init','-q');self.git('config','user.name','fixture')
        self.git('config','user.email','fixture@example.invalid');self.git('config','core.autocrlf','false')
        (self.root/'frontend').mkdir();(self.root/'tools/artifact-inputs').mkdir(parents=True)
        (self.root/'docs').mkdir();(self.root/'frontend/main.js').write_bytes(b'export const a=1;\n')
        (self.root/'docs/note.md').write_text('docs\n')
        descriptor={'schema_version':1,'artifact_id':'frontend-image','artifact_type':'docker-image',
            'tracked_roots':['frontend'],'tracked_files':[]}
        (self.root/'tools/artifact-inputs/frontend-image.json').write_text(json.dumps(descriptor))
        self.commit()

    def git(self,*args):return subprocess.check_output(['git','-C',str(self.root),*args],stderr=subprocess.STDOUT).decode().strip()
    def commit(self):self.git('add','.');self.git('commit','-qm','fixture');return self.git('rev-parse','HEAD')
    def rows(self):return proof.git_inputs(self.root,self.git('rev-parse','HEAD'),'frontend-image')

    def test_actual_git_doc_source_descriptor_and_mode_identity(self):
        before=self.rows();digest=proof.input_digest(before)
        self.assertIn('tools/artifact-inputs/frontend-image.json',[r['path'] for r in before])
        (self.root/'docs/note.md').write_text('changed docs\n');self.commit()
        self.assertEqual(self.rows(),before)
        (self.root/'frontend/main.js').write_bytes(b'export const a=2;\n');self.commit()
        self.assertNotEqual(proof.input_digest(self.rows()),digest)
        source_rows=self.rows();self.git('update-index','--chmod=+x','frontend/main.js');self.git('commit','-qm','executable mode')
        self.assertNotEqual(self.rows(),source_rows)
        self.assertEqual(next(x['mode'] for x in self.rows() if x['path']=='frontend/main.js'),'100755')

    def test_one_shared_ambiguous_path_matrix_before_serialization(self):
        base={'mode':'100644','blob':'a'*40}
        for name in ('a\tb','a\nb','a\rb','a\0b','a\x7fb','../x','/x','x//y','x\\y','x/./y','', 'x\ud800'):
            with self.subTest(path=repr(name)):
                with self.assertRaises(proof.ProofError):proof.input_digest([dict(path=name,**base)])
        # Distinct old TSV interpretations are both rejected at the path gate.
        for rows in ([dict(path='a\t100644\t'+'b'*40+'\nb',**base)],
                     [dict(path='a\n'+'b'*40,**base)]):
            with self.assertRaisesRegex(proof.ProofError,'T2_PATH_INVALID'):proof.input_digest(rows)
        for rows in ([dict(path='x',**base)]*2,[dict(path='x',mode='120000',blob='a'*40)],
                     [dict(path='x',mode='100644',blob='A'*40)]):
            with self.assertRaises(proof.ProofError):proof.input_digest(rows)
        self.assertTrue(proof.input_digest([dict(path='正常/x',**base)]).startswith('sha256:'))

    def test_strict_json_and_reference_stable_read(self):
        with self.assertRaisesRegex(proof.ProofError,'T2_JSON_DUPLICATE'):proof.decode(b'{"x":1,"x":2}')
        path=self.root/'ordinary';path.write_bytes(b'ordinary')
        self.assertEqual(proof.read_file(path),b'ordinary')
        link=self.root/'linked';os.link(path,link)
        with self.assertRaises(proof.ProofError):proof.read_file(path)
