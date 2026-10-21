"""Production Git identity, one shared rejection matrix, no Docker required."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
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

    def test_lock_nginx_pom_and_descriptor_change_only_selected_component(self):
        jar=self.root/'gateway/guacamole-extension/production';jar.mkdir(parents=True)
        (jar/'pom.xml').write_text('<project/>')
        (self.root/'frontend/package-lock.json').write_text('{}')
        (self.root/'frontend/nginx.conf').write_text('server {}')
        descriptor=self.root/'tools/artifact-inputs/guacamole-extension-jar.json'
        descriptor.write_text(json.dumps({'schema_version':1,'artifact_id':'guacamole-extension-jar','artifact_type':'jar',
            'tracked_roots':['gateway/guacamole-extension/production'],'tracked_files':[]}));self.commit()
        def current():
            head=self.git('rev-parse','HEAD')
            return {role:proof.git_inputs(self.root,head,role) for role in ('frontend-image','guacamole-extension-jar')}
        for path,changed in ((self.root/'frontend/package-lock.json','frontend-image'),
                (self.root/'frontend/nginx.conf','frontend-image'),(jar/'pom.xml','guacamole-extension-jar'),
                (descriptor,'guacamole-extension-jar')):
            before=current()
            if path==descriptor:
                value=json.loads(path.read_text());value['tracked_file_metadata']=[];path.write_text(json.dumps(value))
            else:path.write_text(path.read_text()+'\nchanged\n')
            self.commit();after=current()
            self.assertNotEqual(after[changed],before[changed])
            other=next(role for role in before if role!=changed);self.assertEqual(after[other],before[other])

    def test_strict_json_and_reference_stable_read(self):
        with self.assertRaisesRegex(proof.ProofError,'T2_JSON_DUPLICATE'):proof.decode(b'{"x":1,"x":2}')
        path=self.root/'ordinary';path.write_bytes(b'ordinary')
        self.assertEqual(proof.read_file(path),b'ordinary')
        link=self.root/'linked';os.link(path,link)
        with self.assertRaises(proof.ProofError):proof.read_file(path)

    def test_actual_source_producer_blob_invalidates_both_reusable_identities(self):
        repository=Path(__file__).parents[2]
        roles=('frontend-image','guacamole-extension-jar')
        # Actual production descriptors and their selected files, committed to
        # a temporary Git tree. No hand-written selector or digest substitute.
        for role in roles:
            relative='tools/artifact-inputs/'+role+'.json'
            descriptor=json.loads((repository/relative).read_text(encoding='utf-8'))
            (self.root/relative).write_bytes((repository/relative).read_bytes())
            for name in descriptor['tracked_files']:
                path=self.root/name;path.parent.mkdir(parents=True,exist_ok=True)
                path.write_bytes((repository/name).read_bytes())
            for name in descriptor['tracked_roots']:
                folder=self.root/name;folder.mkdir(parents=True,exist_ok=True)
                (folder/'selector-fixture.txt').write_bytes(b'unchanged component input\n')
        old=self.commit()
        before={role:proof.git_inputs(self.root,old,role) for role in roles}
        source=self.root/'tools/native_build/source.py'
        source.write_bytes(source.read_bytes()+b'\n# changed build-attempt producer fixture\n')
        new=self.commit()
        for role in roles:
            with self.subTest(role=role):
                after=proof.git_inputs(self.root,new,role)
                self.assertEqual([r['path'] for r in before[role]],[r['path'] for r in after])
                changed=[a['path'] for a,b in zip(after,before[role]) if a!=b]
                self.assertEqual(changed,['tools/native_build/source.py'])
                self.assertNotEqual(proof.input_digest(before[role]),proof.input_digest(after))

    @unittest.skipUnless(os.name=='posix' and os.geteuid()==0,'real Linux private journal/process required')
    def test_new_process_adopts_completed_owned_copy_without_digest_rewrite(self):
        from native_build.reuse import ReuseSession
        from native_build.receipt import ReceiptJournal
        source=self.root/'source-bytes';source.write_bytes(b'proven copied bytes')
        destination=self.root/'owned/copied';journal=ReceiptJournal(self.root/'journal.json',run_id='1'*32,source_commit='a'*40)
        original_digest='b'*64;journal.data['input_digest']=original_digest
        session=ReuseSession.__new__(ReuseSession);session.builder=SimpleNamespace(journal_required=journal)
        session.original_files={str(source):proof.digest(source.read_bytes())}
        session.original_identities={str(source):session._identity(source)}
        original_write=ReceiptJournal.write
        def lost(j):
            result=original_write(j)
            if j.data['artifacts'][-1].get('kind')=='t2-copy':raise OSError('LOST_COPY_RETURN')
            return result
        with patch.object(ReceiptJournal,'write',lost):
            with self.assertRaises(OSError):session.copy(source,destination,session.original_files[str(source)],'FINITE_COPY')
        binding=self.root/'copy-context.json'
        binding.write_bytes(proof.canonical({'source':str(source),'target':str(destination),'journal':str(journal.path),
            'digest':original_digest,'files':session.original_files,'identities':session.original_identities}))
        code='''import json,sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0,sys.argv[1])
from native_build.reuse import ReuseSession
from native_build.receipt import ReceiptJournal
v=json.loads(Path(sys.argv[2]).read_text());j=ReceiptJournal.load(Path(v['journal']))
s=ReuseSession.__new__(ReuseSession);s.builder=SimpleNamespace(journal_required=j);s.original_files=v['files'];s.original_identities=v['identities']
s.copy(Path(v['source']),Path(v['target']),v['files'][v['source']],'FINITE_COPY')
assert j.data['input_digest']==v['digest'] and j.data['artifacts'][-1]['recovered_completed_copy'] is True
print('NEW_PROCESS_OWNED_COPY_CONFIRMED')
'''
        result=subprocess.run([sys.executable,'-I','-B','-c',code,str(Path(__file__).parents[1]),str(binding)],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertEqual(destination.read_bytes(),source.read_bytes())
