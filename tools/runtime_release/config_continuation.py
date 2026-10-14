"""One PM-approved continuation of the 04L published config failure."""
from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import replace
from pathlib import Path

from .core import ReleaseError, atomic_write, canonical_bytes, read_ordinary, read_private_json, sha256
from .config import parse_env, validate_pve_host_projection
from .operations import OperationPlan

FAILED_OPERATION = 'bbe2ff2f-86f1-4e39-9cb9-ab36903051a3'
CONTRACT = 'GOV-V2-04L-CONFIG-CONTINUATION-v1'


def fail(code):
    raise ReleaseError(code)


def completed_link(journal_dir, old_raw):
    """Follow just the explicit link beneath this fixed failed operation."""
    root=Path(journal_dir)
    link=read_private_json(root/FAILED_OPERATION/'config-continuation-completed.json')
    child_id=str(uuid.UUID(link['operation_id']))
    if child_id==FAILED_OPERATION:fail('CONFIG_CONTINUATION_LINK_INVALID')
    child=read_private_json(root/(child_id+'.json'))
    plan=OperationPlan.from_value(child['plan'])
    original=OperationPlan.from_value(json.loads(old_raw)['plan'])
    approval_raw=read_ordinary(root/child_id/'continuation-approval.json',private=True)
    approval=json.loads(approval_raw)
    effects=read_ordinary(root/child_id/'effects.json',private=True)
    native_raw=read_ordinary(root/child_id/'native-enable-return.json',private=True)
    native=json.loads(native_raw)
    effect=json.loads(effects)
    expected_metadata={**original.metadata,'continued_failed_operation_id':FAILED_OPERATION,'continuation_contract':CONTRACT}
    if (link.get('contract')!=CONTRACT or link.get('failed_operation_id')!=FAILED_OPERATION
            or link.get('failed_journal_sha256')!=sha256(old_raw) or json.loads(old_raw).get('status')!='FAILED'
            or link.get('approval_sha256')!=sha256(approval_raw) or approval.get('approved_by')!='PM'
            or approval.get('contract')!=CONTRACT or approval.get('operation_id')!=child_id
            or approval.get('failed_journal_sha256')!=sha256(old_raw)
            or approval.get('original_plan_sha256')!=sha256(canonical_bytes(original.as_dict()))
            or child.get('status')!='COMMITTED' or child.get('effect_completed') is not True
            or child.get('continuation_contract')!=CONTRACT or child.get('continued_failed_operation_id')!=FAILED_OPERATION
            or child.get('failed_journal_sha256')!=sha256(old_raw) or child.get('enable_state')!='CONFIRMED'
            or plan.as_dict()!=replace(original,operation_id=child_id,metadata=expected_metadata).as_dict()
            or link.get('plan_sha256')!=sha256(canonical_bytes(plan.as_dict()))
            or link.get('effects_sha256')!=sha256(effects) or effect.get('status')!='EFFECTS_CONFIRMED'
            or link.get('native_return_sha256')!=sha256(native_raw)
            or native.get('operation_id')!=child_id or native.get('action')!='enable'
            or native.get('plan_sha256')!=sha256(canonical_bytes(plan.as_dict()))
            or native.get('status')!='PASS' or native.get('code')!='ENABLE_CONFIRMED'
            or native.get('source_commit')!=plan.source_commit or native.get('version_root')!=plan.version_root
            or native.get('fields',{}).get('RESULT')!='PASS' or native.get('fields',{}).get('FENCE_STATE')!='CONFIRMED_TRUE'
            or effect.get('operation_id')!=child_id or effect.get('target_revision')!=plan.target_revision
            or effect.get('source_commit')!=plan.source_commit or effect.get('version_root')!=plan.version_root):
        fail('CONFIG_CONTINUATION_LINK_INVALID')
    origin_raw=read_ordinary(root.parent/'config-origins'/(plan.target_revision+'.json'),private=True)
    origin=json.loads(origin_raw)
    if (link.get('origin_sha256')!=sha256(origin_raw) or origin.get('operation_id')!=child_id
            or origin.get('revision')!=plan.target_revision or origin.get('source_commit')!=plan.source_commit
            or origin.get('version_root')!=plan.version_root or origin.get('project')!=plan.project
            or origin.get('revision_fingerprint')!=approval.get('target_fingerprint')
            or origin.get('plan_sha256')!=link['plan_sha256'] or origin.get('effects_sha256')!=link['effects_sha256']):
        fail('CONFIG_CONTINUATION_LINK_INVALID')
    return True


class ConfigContinuation:
    def __init__(self, app, approval):
        self.app = app
        self.engine = app.engine
        self.approval = approval

    def _publish_link(self,plan,old_raw):
        root=self.app.registry_root/'journal'
        approval_raw=canonical_bytes(self.approval)
        effects=read_ordinary(root/plan.operation_id/'effects.json',private=True)
        origin=read_ordinary(self.app.registry_root/'config-origins'/(plan.target_revision+'.json'),private=True)
        native=read_ordinary(root/plan.operation_id/'native-enable-return.json',private=True)
        link={'contract':CONTRACT,'failed_operation_id':FAILED_OPERATION,'operation_id':plan.operation_id,
            'failed_journal_sha256':sha256(old_raw),'approval_sha256':sha256(approval_raw),
            'plan_sha256':sha256(canonical_bytes(plan.as_dict())),'effects_sha256':sha256(effects),'origin_sha256':sha256(origin),
            'native_return_sha256':sha256(native)}
        path=root/FAILED_OPERATION/'config-continuation-completed.json';raw=canonical_bytes(link)
        if path.exists():
            if read_ordinary(path,private=True)!=raw:fail('CONFIG_CONTINUATION_LINK_INVALID')
        else:atomic_write(path,raw,replace=False)
        completed_link(root,old_raw)

    def _inputs(self):
        from .application import _trusted_file, _trusted_directory
        a = self.approval
        if (a.get('contract') != CONTRACT or a.get('approved_by') != 'PM'
                or a.get('failed_operation_id') != FAILED_OPERATION
                or a.get('environment') != self.app.environment):
            fail('CONFIG_CONTINUATION_APPROVAL_INVALID')
        operation = str(uuid.UUID(a['operation_id']))
        if operation == FAILED_OPERATION:
            fail('CONFIG_CONTINUATION_APPROVAL_INVALID')
        old_path = self.app.registry_root/'journal'/(FAILED_OPERATION+'.json')
        raw = read_ordinary(_trusted_file(old_path), private=True)
        old = json.loads(raw)
        original = OperationPlan.from_value(old['plan'])
        if (sha256(raw) != a['failed_journal_sha256'] or old.get('status') != 'FAILED'
                or old.get('detail') != 'CONTROL_PRECONDITION_CHANGED' or old.get('admission_before') is not True
                or original.kind != 'config' or original.operation_id != FAILED_OPERATION
                or sha256(canonical_bytes(original.as_dict())) != a['original_plan_sha256']
                or original.source_commit != a['source_commit'] or original.version_root != a['version_root']
                or original.project != a['project'] or original.target_revision != a['target_revision']
                or original.base_revision != a['base_revision']
                or set(original.services) != {'api','revoke-worker','proxmox-refresh-worker'}):
            fail('CONFIG_CONTINUATION_BINDING_INVALID')
        evidence = _trusted_directory(Path(a['evidence_root']))
        receipt = read_private_json(_trusted_file(evidence/'results/failed-config-objects.private.json'))
        if sha256(canonical_bytes(receipt)) != a['objects_sha256']:
            fail('CONFIG_CONTINUATION_BINDING_INVALID')
        baseline_raw = read_ordinary(_trusted_file(evidence/'input/baseline.private.json'), private=True)
        if sha256(baseline_raw) != a['baseline_sha256']:
            fail('CONFIG_CONTINUATION_BINDING_INVALID')
        baseline = json.loads(baseline_raw)
        target = self.app.store.read_revision(original.target_revision)
        if target.fingerprint != a['target_fingerprint']:
            fail('CONFIG_CONTINUATION_BINDING_INVALID')
        stage = self.app.registry_root/'journal'/FAILED_OPERATION/'files'
        metadata_raw = read_ordinary(_trusted_file(stage/'metadata.json'), private=True)
        metadata = json.loads(metadata_raw)
        if (sha256(metadata_raw) != a['publication_sha256'] or metadata.get('status') != 'PUBLISHED'
                or metadata.get('operation_id') != FAILED_OPERATION or metadata.get('target_revision') != target.revision
                or metadata.get('version_root') != original.version_root or metadata.get('source_commit') != original.source_commit
                or metadata.get('env_published') is not True or metadata.get('compose_published') is not True):
            fail('CONFIG_CONTINUATION_PUBLICATION_INVALID')
        for name,key in (('.env','env'),('docker-compose.yml','compose'),('compose-render.json','render')):
            payload = read_ordinary(_trusted_file(stage/name), private=True)
            if sha256(payload) != metadata[key+'_sha256']:
                fail('CONFIG_CONTINUATION_PUBLICATION_INVALID')
        plan = replace(original, operation_id=operation,
            metadata={**original.metadata, 'continued_failed_operation_id':FAILED_OPERATION,
                      'continuation_contract':CONTRACT})
        return raw, original, plan, baseline, receipt, stage, metadata

    def _confirm(self, plan, baseline, receipt, *, enable_state):
        from .application import _trusted_file
        from .legacy import MigrationRuntime, container_identity
        current = self.app.store.current()
        if current is None or current.revision not in {plan.base_revision, plan.target_revision}:
            fail('CONFIG_CONTINUATION_CURRENT_INVALID')
        revision = self.app.store.read_revision(plan.target_revision)
        root = Path(plan.version_root)
        self.app._validate_target_layout(revision, root)
        values = parse_env(read_ordinary(_trusted_file(root/'.env'), private=True).decode())
        capability = values.pop('APP_PROXMOX_BACKGROUND_REFRESH_ENABLED')
        if capability != 'true' or values != dict(revision.values):
            fail('CONFIG_CONTINUATION_CONFIG_DRIFT')
        self.app._ensure_renderer()
        rendered = self.app.renderer.render_json(read_ordinary(_trusted_file(root/'docker-compose.yml'), private=True).decode(),
            {**values, 'APP_PROXMOX_BACKGROUND_REFRESH_ENABLED':capability}, project_directory=str(root))
        validate_pve_host_projection(rendered, revision.pve_host_mapping)
        external = MigrationRuntime(self.app.adapter, plan, self.app.registry_root)
        external.current_views = baseline['data_receipt']['objects']
        external.assert_data(baseline['data_receipt'])
        for role, expected in receipt.items():
            row = external._service(role)
            if (container_identity(row) != container_identity(expected) or row['State'].get('Running') is not True
                    or row['State'].get('OOMKilled') is not False):
                fail('CONFIG_CONTINUATION_OBJECT_DRIFT')
            healthcheck=rendered['services'][role].get('healthcheck')
            needs_health=isinstance(healthcheck,dict) and healthcheck.get('disable') is not True
            if role in plan.services and needs_health and row['State'].get('Health',{}).get('Status') != 'healthy':
                fail('CONFIG_CONTINUATION_HEALTH_PENDING')
            if role in plan.services and not needs_health and row['State'].get('Health') is not None:
                fail('CONFIG_CONTINUATION_OBJECT_DRIFT')
        if enable_state:
            observed = self.app.adapter.observe()
            if (observed.env_enabled is not True or observed.db_enabled is not True
                    or observed.admission is not True or observed.inflight is not False or observed.worker_state != 'RUNNING'):
                fail('CONFIG_CONTINUATION_CONTROL_UNKNOWN')
        else:
            # The published worker is running with a false DB fence. This is
            # the actual enable precondition, not a stopped/drained observer.
            gate=Path('/var/lib/remote-ops/proxmox-refresh-control/inflight.json')
            if os.path.lexists(gate):fail('CONFIG_CONTINUATION_CONTROL_UNKNOWN')
            status=self.app.adapter._control('status',reason='STATUS')
            if (status.status!='PASS' or status.code!='STATUS_OK'
                    or status.fields.get('FENCE_STATE')!='CONFIRMED_FALSE'):
                fail('CONFIG_CONTINUATION_CONTROL_UNKNOWN')
            code=('from app.cli import _control_session_factory\n'
                'import sys\nfrom datetime import datetime\nfrom sqlalchemy import select\nfrom app.db.models import AuditLog\n'
                'from app.proxmox.control import locked_control,database_now,_owner_state,_pending_state,_activity_reason\n'
                'engine,sessions=_control_session_factory()\n'
                'try:\n with sessions() as s:\n'
                '  c=locked_control(s);now=database_now(s)\n'
                '  ok=(c.enabled is False and c.time_block is False and _pending_state(c)=="empty" '
                'and (_owner_state(c)=="empty" or (_owner_state(c)=="present" and c.claim_until<=now)) '
                'and (c.circuit_until is None or c.circuit_until<=now) and _activity_reason(s) is None)\n'
                '  logs=s.scalars(select(AuditLog).where(AuditLog.action=="PROXMOX_REFRESH_CONTROL_CHANGED",'
                'AuditLog.occurred_at>=datetime.fromisoformat(sys.argv[1]).replace(tzinfo=None)).limit(33)).all()\n'
                '  ok=ok and len(logs)==1 and logs[0].result=="SUCCESS" and '
                'logs[0].change_summary.get("action")=="disable" and logs[0].change_summary.get("effective_enabled") is False\n'
                '  print("CONFIRMED_FALSE_IDLE" if ok else "BLOCKED");s.rollback()\n'
                'finally:\n engine.dispose()\n')
            api=external._service('api')
            result=external.reader.run(['docker','exec',api['Id'],'/usr/local/bin/remote-ops-runtime-env',
                'python','-c',code,self.approval['audit_start_vm_utc']],timeout=30)
            if result.strip()!=b'CONFIRMED_FALSE_IDLE' or os.path.lexists(gate):
                fail('CONFIG_CONTINUATION_CONTROL_UNKNOWN')
        return external

    def run(self):
        with self.engine._operation_lock() as high:
            old_raw, original, plan, baseline, receipt, source_stage, metadata = self._inputs()
            path = self.engine._journal_path(plan.operation_id)
            exists = path.exists()
            self.engine._assert_no_pending_except({FAILED_OPERATION, *({plan.operation_id} if exists else set())})
            if exists:
                context = self.engine._read_journal(path)
                if (context.get('continuation_contract') != CONTRACT or context.get('plan') != plan.as_dict()
                        or context.get('failed_journal_sha256') != sha256(old_raw)):
                    fail('CONFIG_CONTINUATION_BINDING_INVALID')
                if context.get('status') == 'COMMITTED':
                    self._publish_link(plan,old_raw)
                    return self.engine._result(context)
            else:
                if self.app.store.current().revision != plan.base_revision:
                    fail('CONFIG_CONTINUATION_CURRENT_INVALID')
                context = self.engine._initial_context(plan)
                context.update({'continuation_contract':CONTRACT,'continued_failed_operation_id':FAILED_OPERATION,
                    'failed_journal_sha256':sha256(old_raw),'admission_before':True,
                    'enable_state':'NOT_STARTED','confirmed_existing_effects':['disable','publish','up']})
                self.engine._write_journal(context)
            approval_path=self.app.registry_root/'journal'/plan.operation_id/'continuation-approval.json'
            approval_path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            approval_raw=canonical_bytes(self.approval)
            if approval_path.exists():
                if read_ordinary(approval_path,private=True)!=approval_raw:fail('CONFIG_CONTINUATION_APPROVAL_INVALID')
            else:atomic_write(approval_path,approval_raw,replace=False)
            self.engine._bind_target(context)
            proof_path=self.app.registry_root/'journal'/plan.operation_id/'native-enable-return.json'
            proof_path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            def receipt_sink(action,journal_path,outcome,stdout_sha256):
                if (action!='enable' or journal_path!=path or outcome.status!='PASS'
                        or outcome.code!='ENABLE_CONFIRMED' or outcome.fields.get('RESULT')!='PASS'
                        or outcome.fields.get('FENCE_STATE')!='CONFIRMED_TRUE'):
                    return
                proof={'version':1,'operation_id':plan.operation_id,'plan_sha256':sha256(canonical_bytes(plan.as_dict())),
                    'action':action,'journal_path':str(path),'source_commit':plan.source_commit,
                    'version_root':plan.version_root,'project':plan.project,'target_revision':plan.target_revision,
                    'status':outcome.status,'code':outcome.code,'fields':dict(outcome.fields),'stdout_sha256':stdout_sha256}
                raw=canonical_bytes(proof)
                if proof_path.exists():
                    if read_ordinary(proof_path,private=True)!=raw:fail('CONFIG_CONTINUATION_RECEIPT_INVALID')
                else:atomic_write(proof_path,raw,replace=False)
            self.app.adapter.control_receipt_sink=receipt_sink
            root=Path(plan.version_root)
            for name,key in (('.env','env'),('docker-compose.yml','compose')):
                if sha256(read_ordinary(root/name,private=True))!=metadata[key+'_sha256']:
                    fail('CONFIG_CONTINUATION_CONFIG_DRIFT')
            if context['enable_state'] in {'INTENT','UNKNOWN','CONFIRMED'}:
                try:
                    proof=read_private_json(proof_path)
                    if (proof.get('operation_id')!=plan.operation_id or proof.get('action')!='enable'
                            or proof.get('plan_sha256')!=sha256(canonical_bytes(plan.as_dict()))
                            or proof.get('journal_path')!=str(path) or proof.get('source_commit')!=plan.source_commit
                            or proof.get('version_root')!=plan.version_root or proof.get('project')!=plan.project
                            or proof.get('target_revision')!=plan.target_revision or proof.get('status')!='PASS'
                            or proof.get('code')!='ENABLE_CONFIRMED' or proof.get('fields',{}).get('RESULT')!='PASS'
                            or proof.get('fields',{}).get('FENCE_STATE')!='CONFIRMED_TRUE'):
                        fail('CONFIG_CONTINUATION_RECEIPT_INVALID')
                    self._confirm(plan,baseline,receipt,enable_state=True)
                except (OSError,ReleaseError,KeyError,ValueError,TypeError):
                    self.engine._unknown(context,'CONFIG_CONTINUATION_ENABLE_UNKNOWN')
                    return self.engine._result(context)
                context['enable_state']='CONFIRMED'
                context['status']='IN_PROGRESS'
                self.engine._write_journal(context)
            else:
                # Actual target identities and original publication are proved
                # before this sole remaining native action. No disable/up runs.
                deadline=time.monotonic()+120
                while True:
                    try:
                        self._confirm(plan,baseline,receipt,enable_state=False)
                        break
                    except ReleaseError as error:
                        if error.code!='CONFIG_CONTINUATION_HEALTH_PENDING' or time.monotonic()>=deadline:
                            raise
                        time.sleep(1)
                context['phase']='SERVICES_APPLIED'
                context['enable_state']='INTENT'
                self.engine._write_journal(context)
                returned=self.engine._control_call('enable',high,path)
                # Non-subprocess injected adapters expose the same explicit
                # external native-response boundary in isolated fixtures.
                if returned.status=='PASS' and returned.code=='ENABLE_CONFIRMED' and not proof_path.exists():
                    receipt_sink('enable',path,returned,sha256(canonical_bytes(returned.fields)))
                context['enable_returned']={'status':returned.status,'code':returned.code,'fields':dict(returned.fields)}
                if returned.status!='PASS' or returned.code!='ENABLE_CONFIRMED':
                    context['enable_state']='UNKNOWN'
                    self.engine._unknown(context,'CONFIG_CONTINUATION_ENABLE_UNKNOWN')
                    return self.engine._result(context)
                self._confirm(plan,baseline,receipt,enable_state=True)
                context['enable_state']='CONFIRMED'
                self.engine._write_journal(context)
            destination=self.app.registry_root/'journal'/plan.operation_id/'files'
            destination.mkdir(mode=0o700,parents=True,exist_ok=True)
            for name in ('.env','docker-compose.yml','compose-render.json'):
                raw=read_ordinary(source_stage/name, private=True)
                target=destination/name
                if target.exists():
                    if read_ordinary(target,private=True)!=raw:fail('CONFIG_CONTINUATION_PUBLICATION_INVALID')
                else:atomic_write(target,raw,replace=False)
            copied={**metadata,'operation_id':plan.operation_id,
                'env_stage':str(destination/'.env'),'compose_stage':str(destination/'docker-compose.yml'),
                'render_stage':str(destination/'compose-render.json')}
            target=destination/'metadata.json';raw=canonical_bytes(copied)
            if target.exists():
                if read_ordinary(target,private=True)!=raw:fail('CONFIG_CONTINUATION_PUBLICATION_INVALID')
            else:atomic_write(target,raw,replace=False)
            context['phase']='FEATURES_RESTORED';context['external_effects_confirmed']=True
            self.engine._write_journal(context)
            if self.engine._complete_effects(context,plan):self.engine._publish_revision(context)
            if context.get('status')=='COMMITTED':self._publish_link(plan,old_raw)
            if read_ordinary(self.app.registry_root/'journal'/(FAILED_OPERATION+'.json'),private=True)!=old_raw:
                fail('CONFIG_CONTINUATION_HISTORY_CHANGED')
            return self.engine._result(context)
