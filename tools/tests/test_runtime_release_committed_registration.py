"""D-117 historical binding: real private files and production approval loader."""
import copy
import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).parents[1]))
from runtime_release import legacy
from runtime_release.core import canonical_bytes, ReleaseError, sha256
from test_runtime_release_default_actual import ApprovalFixture, OPERATION
from test_runtime_release_first_migration import _WindowsLock


class CommittedRegistrationTests(unittest.TestCase):
    def setUp(self):
        self.fixture=ApprovalFixture();self.addCleanup(self.fixture.close)
        f=self.fixture;now=datetime.now(timezone.utc)
        f.payload['manifest_sha256']='c'*64
        f.payload['window'].update(opens_at=(now-timedelta(hours=3)).isoformat(),
            expires_at=(now-timedelta(hours=1)).isoformat())
        f.rewrite_approval(lambda approval:approval.update(sampled_at=(now-timedelta(hours=2)).isoformat(),
            expires_at=(now-timedelta(hours=1)).isoformat()))
        self.registry=f.approval_root.parent.parent/'synthetic';self.registry.mkdir(mode=0o700)
        self.plan=SimpleNamespace(kind='deploy',environment='synthetic',project='synthetic',
            operation_id='22222222-2222-2222-2222-222222222222',source_commit='a'*40,
            version_root=str(f.root/'target'),metadata={'previous_version_root':str(f.package),
                'previous_source_commit':legacy.LEGACY_SOURCE,'profile':'legacy-migrate'})
        self.window={**f.payload['window'],'operation_id':self.plan.operation_id,
            'opens_at':(now-timedelta(minutes=1)).isoformat(),'expires_at':(now+timedelta(minutes=30)).isoformat(),
            'target_source_commit':self.plan.source_commit,'target_version_root':self.plan.version_root}
        self.write(self.registry/'legacy-maintenance-window.json',self.window)
        self.input=f.root/'registration.json';self.write(self.input,f.payload)
        approval=json.loads((f.approval_root/(f.payload['actual_binding']['approval_id']+'.json')).read_bytes())
        receipt={'approval_id':f.payload['actual_binding']['approval_id'],
            'approval_sha256':f.payload['actual_binding']['approval_sha256'],
            'source_bindings_sha256':sha256(canonical_bytes(approval['sources'])),
            'values_sha256':approval['values']['sha256'],'sampled_at':approval['sampled_at']}
        self.sample={'actual_binding':receipt,'objects':{role:{'id':cid} for role,cid in f.payload['container_ids'].items()},
            'role_values':{},'values':f.actual_values,'guac_schema_sha256':'b'*64}
        self.accepted={'status':'ACCEPTED','source_commit':legacy.LEGACY_SOURCE,'version_root':str(f.package),
            'manifest_sha256':'c'*64,'operation_id':OPERATION,'guac_schema_sha256':'b'*64,'sample':self.sample}
        self.targets={'legacy-acceptance.json':self.accepted,
            'revisions/legacy-'+OPERATION+'.json':{'source':{'source_commit':legacy.LEGACY_SOURCE,
                'version_root':str(f.package),'material_digest':'c'*64},'revision':'legacy-'+OPERATION,
                'environment':'synthetic','role_values':{},'config_digest':'d'*64},
            'owner/owned-'+OPERATION+'.json':{'source_commit':legacy.LEGACY_SOURCE,'version_root':str(f.package),
                'operation_id':OPERATION},'owner/current.json':{'source_commit':legacy.LEGACY_SOURCE,
                'version_root':str(f.package),'operation_id':OPERATION},
            'active-deployment.json':{'source_commit':legacy.LEGACY_SOURCE,'version_root':str(f.package),
                'operation_id':OPERATION,'project':'synthetic'},
            'current-config.json':{'revision':'legacy-'+OPERATION,'config_digest':'d'*64},
            'host-runtime.json':f.payload['host_runtime']}
        for name,value in self.targets.items():self.write(self.registry/name,value)
        self.journal={'kind':'legacy-register','status':'COMMITTED','phase':'REGISTERED','operation_id':OPERATION,
            'environment':'synthetic','project':'synthetic','version_root':str(f.package),'manifest_sha256':'c'*64,
            'input_path':str(self.input),'input_sha256':sha256(self.input.read_bytes()),
            'input_identity':legacy.file_identity(self.input),'sample':self.sample,'targets':self.targets,
            'published_identities':{name:legacy.file_identity(self.registry/name) for name in self.targets}}
        self.journal_path=self.registry/'journal'/(OPERATION+'.json');self.write(self.journal_path,self.journal)
    def write(self,path,value):
        path.parent.mkdir(mode=0o700,parents=True,exist_ok=True);path.write_bytes(canonical_bytes(value));path.chmod(0o600)
    def load(self):
        context=legacy._CommittedRegistrationApproval(self.registry,self.plan)
        return legacy.load_actual_binding(self.fixture.payload,self.fixture.layout,self.fixture.approval_root,
            _registration=context)
    def test_expired_committed_registration_current_window_is_separate(self):
        with self.assertRaises(ReleaseError):
            legacy.load_actual_binding(self.fixture.payload,self.fixture.layout,self.fixture.approval_root)
        result=self.load()
        self.assertEqual(result['receipt'],self.sample['actual_binding'])
        self.assertEqual(result['migration_authorization']['registration_operation_id'],OPERATION)
        self.assertEqual(result['migration_authorization']['migration_operation_id'],self.plan.operation_id)
        self.assertEqual(result['migration_authorization']['maintenance_window_sha256'],
            sha256((self.registry/'legacy-maintenance-window.json').read_bytes()))
    def test_expired_registration_and_unfinished_resume_remain_strict(self):
        static={'SOURCE-COMMIT.txt':(legacy.LEGACY_SOURCE+'\n').encode(),
            'deploy/p2-003/docker-compose.yml':b'services: {}\n',
            'deploy/p2-003/scripts/proxmox-refresh-control.sh':b'#!/bin/sh\nexit 0\n',
            'deploy/p2-003/scripts/proxmox-refresh-env.py':b'# fixture\n',
            'deploy/p2-003/scripts/runtime-env.sh':b'#!/bin/sh\nexit 0\n'}
        for name,raw in static.items():
            path=self.fixture.package/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(raw)
        (self.fixture.package/'MANIFEST-SHA256.txt').write_bytes(
            ''.join(sha256(raw)+'  '+name+'\n' for name,raw in sorted(static.items())).encode())
        journal=copy.deepcopy(self.journal);journal['status']='REGISTERING'
        self.write(self.journal_path,journal)
        registration=legacy.LegacyRegistration(self.registry.parent,'synthetic',
            high_lock_path=self.fixture.root/'high.lock',control_lock_path=self.fixture.root/'low.lock')
        patches=[]
        if os.name!='posix':patches.append(patch.object(legacy,'HighMutex',_WindowsLock))
        for item in patches:item.start();self.addCleanup(item.stop)
        before=self.journal_path.read_bytes()
        for call in (lambda:registration.register(self.input,OPERATION),lambda:registration.resume(OPERATION)):
            with self.assertRaisesRegex(ReleaseError,'LEGACY_WINDOW_INVALID'):call()
        self.assertEqual(self.journal_path.read_bytes(),before)
        base=self.fixture.root/'fresh-registry';base.mkdir(mode=0o700)
        selector=self.fixture.payload['actual_binding']['approval_id']+'.json'
        approval=base/'actual-approvals'/'synthetic'/selector
        self.write(approval,json.loads((self.fixture.approval_root/selector).read_bytes()))
        fresh=legacy.LegacyRegistration(base,'synthetic',high_lock_path=self.fixture.root/'fresh-high.lock',
            control_lock_path=self.fixture.root/'fresh-low.lock')
        with self.assertRaisesRegex(ReleaseError,'LEGACY_ACTUAL_APPROVAL_INVALID'):
            fresh.register(self.input,OPERATION)
        self.assertFalse((fresh.root/'journal'/(OPERATION+'.json')).exists())
    def test_untrusted_or_drifted_chains_and_current_window_rejected(self):
        for case in ('not_committed','input_bytes','input_identity','approval_bytes','selector',
                     'acceptance','sample_receipt','current_expired','current_uuid','current_env',
                     'current_project','current_old_root','current_target_source','current_target_root'):
            with self.subTest(case=case):
                snapshots={p:p.read_bytes() for p in self.fixture.root.rglob('*') if p.is_file()}
                journal=copy.deepcopy(self.journal);window=copy.deepcopy(self.window)
                if case=='not_committed':journal['status']='REGISTERING'
                elif case=='input_bytes':self.input.write_bytes(self.input.read_bytes()+b' ')
                elif case=='input_identity':journal['input_identity']['ino']+=1
                elif case=='approval_bytes':
                    path=self.fixture.approval_root/(self.fixture.payload['actual_binding']['approval_id']+'.json')
                    path.write_bytes(path.read_bytes()+b' ')
                elif case=='selector':journal['sample']['actual_binding']['approval_sha256']='0'*64
                elif case=='acceptance':
                    accepted=copy.deepcopy(self.accepted);accepted['guac_schema_sha256']='e'*64
                    self.write(self.registry/'legacy-acceptance.json',accepted)
                elif case=='sample_receipt':journal['sample']['actual_binding']['sampled_at']=datetime.now(timezone.utc).isoformat()
                elif case=='current_expired':window['expires_at']=(datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat()
                else:
                    field={'current_uuid':'operation_id','current_env':'environment','current_project':'project',
                        'current_old_root':'version_root','current_target_source':'target_source_commit',
                        'current_target_root':'target_version_root'}[case];window[field]='wrong'
                self.write(self.journal_path,journal);self.write(self.registry/'legacy-maintenance-window.json',window)
                with self.assertRaises(ReleaseError):self.load()
                for path,raw in snapshots.items():path.write_bytes(raw)
                # Rewrite restoration changes mtime, so rebind the synthetic original ledger.
                self.journal['input_identity']=legacy.file_identity(self.input)
                self.journal['published_identities']={name:legacy.file_identity(self.registry/name) for name in self.targets}
                self.write(self.journal_path,self.journal)


if __name__=='__main__':unittest.main()
