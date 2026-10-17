"""Use the bound active material's original fixed-source verifier.

The target helper closure must not be imposed retroactively on an old source.
Only a registry SourceIdentity with its immutable material digest can use this.
"""

from __future__ import annotations
import ast
import json
import re
import subprocess
import sys
import tempfile
import uuid
import stat
from pathlib import Path
from types import SimpleNamespace
from .core import ReleaseError, canonical_bytes, read_ordinary, sha256
from .layout import resolve_layout


def verify_native_enable_capture(bound, binding_path, parent_path, parent_sha256):
    """Consume the exact native child evidence, never infer a missing effect."""
    from .application import _trusted_directory
    from .core import read_private_json
    from .locks import DEFAULT_HIGH_LOCK_PATH, DEFAULT_CONTROL_LOCK_PATH

    def reject():
        raise ReleaseError("ENABLE_FORWARD_NATIVE_UNCONFIRMED")

    try:
        directory = Path("/var/lib/remote-ops/native-control-captures") / bound["native_invocation_id"]
        _trusted_directory(directory)
        if directory.stat().st_mode & 0o777 != 0o700:
            reject()
        result = read_private_json(directory / "native-return.json")
        script = Path(bound["controller_root"]) / "deploy/p2-003/scripts/proxmox-refresh-control.sh"
        expected = {"contract": "C2_NATIVE_CAPTURE_CHAIN_V1", "actual_script_path": str(script),
                    "actual_script_sha256": bound["native_script_sha256"],
                    "binding_path": str(binding_path), "binding_sha256": sha256(read_ordinary(Path(binding_path), private=True)),
                    "controller_source": bound["controller_source"], "operation_id": bound["operation_id"],
                    "plan_sha256": bound["plan_sha256"], "parent_journal": str(parent_path),
                    "parent_sha256": parent_sha256, "material_root": bound["material_root"],
                    "source_commit": bound["material_source"], "native_invocation_id": bound["native_invocation_id"],
                    "action": "enable", "result": "PASS", "code": "ENABLE_CONFIRMED", "fence_state": "CONFIRMED_TRUE"}
        if any(result.get(key) != value for key, value in expected.items()) or result.get("control_code") not in {"CONTROL_CHANGED", "CONTROL_NOOP"}:
            reject()
        source = read_ordinary(script)
        if sha256(source) != bound["native_script_sha256"]:
            reject()
        # Execute only the approved pure parser's source, never import shell code.
        embedded = source.decode().split("<<'PY'\n")[-1].rsplit("\nPY", 1)[0]
        parser = next(n for n in ast.parse(embedded).body if isinstance(n, ast.FunctionDef) and n.name == "parse_cli")
        namespace = {"Path": Path, "re": re}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[parser], type_ignores=[])), str(script), "exec"), namespace)
        plan = read_private_json(Path(parent_path))["plan"]
        if sha256(canonical_bytes(plan)) != bound["plan_sha256"]:
            reject()
        image = plan["metadata"]["schema_transition"]["target"]["image_id"]
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
            reject()
        prefix = ["docker", "compose", "--project-name", plan["project"],
                  "--project-directory", bound["material_root"], "--env-file", str(Path(bound["material_root"]) / ".env"),
                  "-f", str(Path(bound["material_root"]) / "docker-compose.yml")]
        previous_worker, container_names = None, set()

        def authorized_argv(argv, phase):
            nonlocal previous_worker
            # Literal docker is resolved by the approved run_external's fixed
            # PATH. Match its producer protocol, not alternative CLI spellings.
            if not all(isinstance(x, str) for x in argv) or argv[:len(prefix)] != prefix:
                reject()
            options = argv[len(prefix):len(prefix) + 14]
            name = options[9]
            if (str(uuid.UUID(name.removeprefix("remote-ops-p2-003-control-"))) != name.removeprefix("remote-ops-p2-003-control-")
                    or not name.startswith("remote-ops-p2-003-control-") or name in container_names
                    or options != ["--profile", "admin", "run", "--rm", "--pull", "never", "--no-deps", "-T",
                                   "--name", name, "--label", "org.opencontainers.image.created_by=remote-ops-proxmox-refresh-control",
                                   "--label", "org.opencontainers.image.invocation=" + bound["native_invocation_id"]]):
                reject()
            keys = ("ACTION", "REASON", "OPERATION_ID", "REQUEST_HASH", "SOURCE_COMMIT", "API_IMAGE_DIGEST",
                    "WORKER_CONTAINER_ID", "WORKER_ENV_STATE", "PHASE", "INVOCATION_ID", "INPUT_FINGERPRINT",
                    "PREFLIGHT_OK", "PREFLIGHT_WORKER_ID", "ATTESTATION_PATH")
            cursor, environment = len(prefix) + 14, {}
            for key in keys:
                key = "REMOTE_OPS_CONTROL_" + key
                if argv[cursor] != "-e" or not argv[cursor + 1].startswith(key + "="):
                    reject()
                environment[key.removeprefix("REMOTE_OPS_CONTROL_")] = argv[cursor + 1].split("=", 1)[1]
                cursor += 2
            worker, state = environment["WORKER_CONTAINER_ID"], environment["WORKER_ENV_STATE"]
            if (not re.fullmatch(r"[0-9a-f]{64}|NONE", worker)
                    or state not in ({"DISABLED", "STOPPED", "ENABLED"} if phase == "PREFLIGHT" else {"ENABLED"})
                    or not re.fullmatch(r"[0-9a-f]{64}", environment["INPUT_FINGERPRINT"])):
                reject()
            if phase == "PREFLIGHT":
                previous_worker = worker
            request = {"action": "enable", "api_image_digest": image, "hash_version": "proxmox-refresh-control-request-v1",
                       "reason": "ACTIVATION_BEGIN", "requested_enabled": True, "source_commit": bound["material_source"],
                       "worker_container_id": worker, "worker_env_state": state}
            expected_env = {"ACTION": "enable", "REASON": "ACTIVATION_BEGIN", "OPERATION_ID": bound["native_invocation_id"],
                            "REQUEST_HASH": sha256(json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()),
                            "SOURCE_COMMIT": bound["material_source"], "API_IMAGE_DIGEST": image,
                            "WORKER_CONTAINER_ID": worker, "WORKER_ENV_STATE": state, "PHASE": phase,
                            "INVOCATION_ID": bound["native_invocation_id"], "INPUT_FINGERPRINT": environment["INPUT_FINGERPRINT"],
                            "PREFLIGHT_OK": str(phase == "APPLY").lower(), "PREFLIGHT_WORKER_ID": previous_worker,
                            "ATTESTATION_PATH": "/run/remote-ops/proxmox-refresh-control-attestation"}
            proof = directory / ("proof.1" if phase == "PREFLIGHT" else "proof.2")
            suffix = ["--volume", str(proof) + ":" + expected_env["ATTESTATION_PATH"] + ":ro",
                      "--volume", str(DEFAULT_CONTROL_LOCK_PATH) + ":" + str(DEFAULT_CONTROL_LOCK_PATH) + ":ro",
                      "--entrypoint", "/usr/local/bin/remote-ops-runtime-env", "admin-cli", "python", "-m", "app.cli",
                      "proxmox-refresh-control"] + (["inspect", "--mode", "preflight"] if phase == "PREFLIGHT" else ["enable", "--reason", "ACTIVATION_BEGIN"])
            if environment != expected_env or argv[cursor:] != suffix:
                reject()
            container_names.add(name)

        children = result["children"]
        if not isinstance(children, list) or not children:
            reject()
        names, authorized = set(), []
        for sequence, child in enumerate(children, 1):
            if child.get("sequence") != sequence or set(child["files"]) != {"intent", "result", "stdout", "stderr"}:
                reject()
            raw = {}
            for kind, suffix in {"intent": ".intent.json", "result": ".result.json", "stdout": "", "stderr": ".stderr"}.items():
                ref = child["files"][kind]
                name = f"out.{sequence}" + suffix
                if ref.get("name") != name:
                    reject()
                payload = read_ordinary(directory / name, private=True)
                if len(payload) != ref.get("bytes") or sha256(payload) != ref.get("sha256"):
                    reject()
                raw[kind] = payload
                names.add(name)
            intent, execution = json.loads(raw["intent"]), json.loads(raw["result"])
            if (any(intent.get(key) != value for key, value in {
                    "action": "enable", "native_invocation_id": bound["native_invocation_id"],
                    "source_commit": bound["material_source"], "material_root": bound["material_root"],
                    "parent_journal": str(parent_path), "plan_sha256": bound["plan_sha256"],
                    "high_lock_path": str(DEFAULT_HIGH_LOCK_PATH), "control_lock_path": str(DEFAULT_CONTROL_LOCK_PATH),
                    "control_fd": 9}.items())
                    or type(intent.get("parent_fd")) is not int or intent["parent_fd"] < 0
                    or not isinstance(intent.get("argv"), list) or not intent["argv"]
                    or not isinstance(intent.get("phase"), str) or not intent["phase"]
                    or type(execution.get("exit")) is not int or type(execution.get("timeout")) is not bool
                    or execution.get("stdout") != str(directory / f"out.{sequence}")
                    or execution.get("stderr") != str(directory / f"out.{sequence}.stderr")
                    or execution.get("stdout_sha256") != sha256(raw["stdout"])
                    or execution.get("stderr_sha256") != sha256(raw["stderr"])):
                reject()
            kind, mode = intent.get("protocol_kind"), intent.get("protocol_mode")
            if kind in {"inspect", "apply", "status"}:
                values = namespace["parse_cli"](directory / f"out.{sequence}", kind=kind, mode=mode, action="enable")
                if execution["exit"] != 0 or execution["timeout"] is not False or values["RESULT"] != "PASS":
                    reject()
                if (kind, mode, intent["phase"]) in {("inspect", "preflight", "PREFLIGHT"), ("apply", "", "APPLY")}:
                    authorized_argv(intent["argv"], intent["phase"])
                    authorized.append(intent["phase"])
            elif kind not in {"", "scheduler"}:
                reject()
        if authorized != ["PREFLIGHT", "APPLY"] or {p.name for p in directory.glob("out.*")} != names:
            reject()
        return {"native_children_sha256": sha256(canonical_bytes(children)), "native_child_count": len(children)}
    except (OSError, ValueError, KeyError, IndexError, TypeError, StopIteration, RuntimeError, SyntaxError) as exc:
        raise ReleaseError("ENABLE_FORWARD_NATIVE_UNCONFIRMED") from exc


def verify_controller_source(value):
    """Verify an approved complete controller tree, including real Git modes."""
    from .application import _trusted_directory
    root = _trusted_directory(Path(value["controller_root"]))
    manifest_raw = read_ordinary(Path(value["controller_manifest"]))
    manifest = json.loads(manifest_raw)
    if (sha256(manifest_raw) != value["controller_manifest_sha256"]
            or manifest.get("source") != value["controller_source"]
            or not re.fullmatch(r"[0-9a-f]{40}", value["controller_source"])):
        raise ReleaseError("NATIVE_CONTROLLER_SOURCE_INVALID")
    expected = {}
    expected_directories = {root}
    for row in manifest["files"]:
        relative = Path(row["path"])
        if (relative.is_absolute() or any(p in {".", ".."} for p in relative.parts)
                or row["path"] in expected or row["mode"] not in {"100644", "100755"}):
            raise ReleaseError("NATIVE_CONTROLLER_SOURCE_INVALID")
        target = root / relative
        expected_directories.update(p for p in target.parents if p == root or root in p.parents)
        raw = read_ordinary(target)
        info = target.lstat()
        if (len(raw) != row["bytes"] or sha256(raw) != row["sha256"]
                or __import__("hashlib").sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest() != row["git_blob"]
                or stat.S_IMODE(info.st_mode) != (0o755 if row["mode"] == "100755" else 0o644)):
            raise ReleaseError("NATIVE_CONTROLLER_SOURCE_INVALID")
        expected[row["path"]] = row
    actual = set()
    actual_directories = {root}
    for item in root.rglob("*"):
        if item.is_symlink():
            raise ReleaseError("NATIVE_CONTROLLER_SOURCE_INVALID")
        if item.is_file():
            actual.add(item.relative_to(root).as_posix())
        elif item.is_dir():
            _trusted_directory(item)
            actual_directories.add(item)
    if actual != set(expected) or actual_directories != expected_directories:
        raise ReleaseError("NATIVE_CONTROLLER_SOURCE_INVALID")
    required = {"tools/remoteops.py", "tools/runtime_release/core.py",
                "tools/runtime_release/operations.py", "tools/runtime_release/schema_transition.py",
                "tools/runtime_release/schema_native.py", "tools/runtime_release/source_material.py",
                "deploy/p2-003/scripts/proxmox-refresh-control.sh"}
    if not required <= actual:
        raise ReleaseError("NATIVE_CONTROLLER_SOURCE_INVALID")
    return root


RC4_PRE_EFFECT_SCOPE = {
    'operation_id': '25eb41c9-80dc-4581-ba9c-09e6660aa66a',
    'target_source': '717538c9295cf525e7b9d0d679accbbc199860a7',
    'source_source': '3ab8a1d228192363d96efe1db25dc34ad18b8541',
    'target_root': '/opt/remote-ops-platform/v0.12.0-rc.4',
    'source_root': '/opt/remote-ops-platform/v0.12.0-rc.3',
    'base_revision': 'fe013-c2-rc3-pre-rc4-staged-717538c',
    'target_revision': 'fe013-c2-rc4-staged-717538c',
    'environment': 'company-dev',
    'registry_root': '/etc/remote-ops/environments/company-dev',
    'execution_root': '/var/lib/remote-ops-fe013-c2-execution/717538c-36dfcf7d-64a8-4728-86df-f530de6e62e9',
    'python': '/usr/bin/python3',
    'gate': '/var/lib/remote-ops/proxmox-refresh-control/inflight.json',
}
RC4_PRE_EFFECT_CONTRACT = 'C2_RC4_PRE_EFFECT_DEPLOY_CONTINUATION_V1'
RC4_TARGET_UP_CONTRACT = 'C2_RC4_TARGET_UP_CONFIRM_FORWARD_V1'
RC4_TARGET_UP_SCOPE = {
    'post_up_root': RC4_PRE_EFFECT_SCOPE['execution_root']+'/pre-effect-continuation-db36795',
    'seal_root': RC4_PRE_EFFECT_SCOPE['execution_root']+'/pre-effect-post-up-seal-b128a886-451e-491a-9f37-9ead5d7a470b',
    'disable_child': '95e4fe27-813e-416e-90b1-da558017de3e',
    'native_capture_root': '/var/lib/remote-ops/native-control-captures',
}


def _verify_forward_seal(reference, count, journal_path, journal_bytes):
    from .application import _trusted_file, _trusted_directory
    path=Path(reference['path']);rows=json.loads(verify_pre_effect_file(reference));originals={}
    _trusted_directory(path.parent);names=set();matched=False
    for row in rows:
        relative=Path(row['copy'])
        if relative.is_absolute() or '..' in relative.parts or row['copy'] in names:
            raise ReleaseError('TARGET_UP_SEAL_INVALID')
        names.add(row['copy']);raw=read_ordinary(_trusted_file(path.parent/relative),private=True)
        if len(raw)!=row['bytes'] or sha256(raw)!=row['sha256_private']:
            raise ReleaseError('TARGET_UP_SEAL_INVALID')
        if row['original']==str(journal_path):matched=raw==journal_bytes
        originals[row['original']]=raw
    if len(rows)!=count or not matched:raise ReleaseError('TARGET_UP_SEAL_INVALID')
    return originals


def verify_target_up_approval(app, context, approval_path, *, confirming):
    """Bind original failures and actual executor; never reconstruct an up return."""
    from .application import _trusted_file
    from .core import read_private_json, file_identity
    from .operations import OperationPlan
    try:
        scope=RC4_PRE_EFFECT_SCOPE;extra=RC4_TARGET_UP_SCOPE
        path=_trusted_file(Path(approval_path));raw=read_ordinary(path,private=True);approval=json.loads(raw)
        plan=OperationPlan.from_value(context['plan'])
        if (approval.get('version')!=1 or approval.get('approved_by')!='PM'
                or approval.get('contract')!=RC4_TARGET_UP_CONTRACT
                or approval.get('operation_id')!=scope['operation_id'] or plan.operation_id!=scope['operation_id']
                or context.get('operation_id')!=plan.operation_id or app.environment!=scope['environment']
                or str(app.registry_root)!=scope['registry_root'] or str(app.version_root)!=scope['target_root']
                or plan.kind!='deploy' or plan.environment!=scope['environment']
                or plan.version_root!=scope['target_root'] or plan.source_commit!=scope['target_source']
                or plan.base_revision!=scope['base_revision'] or plan.target_revision!=scope['target_revision']
                or plan.metadata.get('previous_version_root')!=scope['source_root']
                or plan.metadata.get('previous_source_commit')!=scope['source_source']
                or plan.metadata.get('profile')!='ordinary' or plan.metadata.get('schema_transition')
                or plan.need_drain!=('pve',) or plan.final_state!='preserve'
                or plan.services!=('api','sync-worker','revoke-worker','proxmox-refresh-worker',
                                   'frontend','gateway','gateway-worker','guacamole')
                or approval.get('plan_sha256')!=sha256(canonical_bytes(plan.as_dict()))):
            raise ReleaseError('TARGET_UP_SCOPE_INVALID')
        base=Path(extra['post_up_root']);history=approval['history'];journal=app.engine._journal_path(plan.operation_id)
        expected_paths={'pre_effect_approval':base/'approval.private.json',
            'resume_invocation':base/'resume-invocation.private.json','resume_stdout':base/'resume.stdout.private',
            'resume_stderr':base/'resume.stderr.private','resume_launch_intent':base/'resume-launch-intent.private.json',
            'target_snapshot':base/'strict-target-confirm-readonly-v3/full-private.json',
            'post_up_seal':Path(extra['seal_root'])/'manifest.private.json'}
        if set(history)!=set(expected_paths)|{'post_up_unknown','disable_intent','disable_outcome','disable_stdout','disable_stderr'}:
            raise ReleaseError('TARGET_UP_HISTORY_INVALID')
        loaded={key:verify_pre_effect_file(ref,expected_path=expected_paths.get(key)) for key,ref in history.items()}
        previous=json.loads(loaded['pre_effect_approval'])
        if (previous.get('contract')!=RC4_PRE_EFFECT_CONTRACT or previous.get('approved_by')!='PM'
                or previous.get('operation_id')!=plan.operation_id or previous.get('plan_sha256')!=approval['plan_sha256']
                or approval['bindings']!=previous['bindings']):raise ReleaseError('TARGET_UP_HISTORY_INVALID')
        for key,ref in previous['history'].items():verify_pre_effect_file(ref)
        first_raw=verify_pre_effect_file(previous['history']['original_unknown']);first=json.loads(first_raw)
        expected=app.engine._initial_context(plan)
        expected.update(status='UNKNOWN',phase='UNKNOWN',detail='CONTROL_STATE_UNKNOWN',precondition_receipt=first.get('precondition_receipt'))
        if first!=expected:raise ReleaseError('TARGET_UP_HISTORY_INVALID')
        # Retain PE-1 semantics: formal ordinary producer has a False N/A field.
        receipt=first.get('precondition_receipt');required={'source_verified','schema_verified','dependencies_verified'}
        if (not isinstance(receipt,dict) or not required<=receipt.keys()
                or not receipt.keys()<=required|{'images_verified','healthy','retained_data_verified'}
                or any(v is not True for k,v in receipt.items() if k!='retained_data_verified')
                or 'retained_data_verified' in receipt and type(receipt['retained_data_verified']) is not bool):
            raise ReleaseError('TARGET_UP_HISTORY_INVALID')
        _verify_forward_seal(previous['history']['seal_manifest'],125,journal,first_raw)
        original=json.loads(loaded['post_up_unknown'])
        expected.update(detail='SERVICE_ACTION_UNKNOWN',admission_before=True,
            pre_effect_continuation={'contract':RC4_PRE_EFFECT_CONTRACT,'original_unknown_sha256':sha256(first_raw),
                'approval_sha256':sha256(loaded['pre_effect_approval']),
                'reservation':str(journal.parent/plan.operation_id/'pre-effect-deploy-continuation')})
        if original!=expected:raise ReleaseError('TARGET_UP_HISTORY_INVALID')
        sealed=_verify_forward_seal(history['post_up_seal'],64,journal,loaded['post_up_unknown'])
        for key in set(history)-{'post_up_seal','post_up_unknown'}:
            if sealed.get(history[key]['path'])!=loaded[key]:raise ReleaseError('TARGET_UP_HISTORY_CHANGED')
        reservation=journal.parent/plan.operation_id/'pre-effect-deploy-continuation'
        if (read_ordinary(reservation/'original-unknown.json',private=True)!=first_raw
                or read_private_json(reservation/'approval-consumed.json')!={'path':str(base/'approval.private.json'),
                    'sha256':sha256(loaded['pre_effect_approval']),'operation_id':plan.operation_id}
                or read_private_json(reservation/'intent.json').get('approval_sha256')!=sha256(loaded['pre_effect_approval'])):
            raise ReleaseError('TARGET_UP_HISTORY_INVALID')
        invocation=json.loads(loaded['resume_invocation']);pid=invocation.get('pid')
        oldroot=previous['executor']['controller_root']
        argv=['/usr/bin/python3','-I','-B',oldroot+'/tools/remoteops.py','--registry-root',str(app.registry_root.parent),
            '--environment',app.environment,'--version-directory',scope['target_root'],'deploy','resume',
            '--operation-id',plan.operation_id,'--pre-effect-deploy-approval',str(base/'approval.private.json')]
        if (invocation.get('argv')!=argv or invocation.get('operation_id')!=plan.operation_id
                or invocation.get('single_issue') is not True or type(pid) is not int or pid<=1 or Path('/proc',str(pid)).exists()):
            raise ReleaseError('TARGET_UP_CALLER_UNCONFIRMED')
        launch=json.loads(loaded['resume_launch_intent'])
        if (launch.get('argv')!=argv or launch.get('operation_id')!=plan.operation_id
                or launch.get('approval_sha256')!=sha256(loaded['pre_effect_approval'])
                or type(launch.get('created_ns')) is not int or launch['created_ns']<=0):
            raise ReleaseError('TARGET_UP_HISTORY_INVALID')
        returned=json.loads(loaded['resume_stdout'])
        if returned.get('status')!='UNKNOWN' or returned.get('operation_id')!=plan.operation_id:
            raise ReleaseError('TARGET_UP_HISTORY_INVALID')
        intent=json.loads(loaded['disable_intent']);outcome=json.loads(loaded['disable_outcome'])
        capture=Path(history['disable_intent']['path']).parent
        if (capture.parent!=journal.parent/plan.operation_id/'native-control-captures'
                or Path(history['disable_intent']['path'])!=capture/'intent.json'
                or intent.get('action')!='disable' or intent.get('parent_journal')!=str(journal)
                or intent.get('plan_sha256')!=approval['plan_sha256'] or intent.get('root')!=scope['source_root']
                or intent.get('argv')[:3]!=[scope['source_root']+'/scripts/proxmox-refresh-control.sh','disable','--reason']
                or intent.get('argv')[3:6]!=['MAINTENANCE_DISABLE','--parent-fd',str(intent.get('parent_fd'))]
                or intent.get('argv')[6:]!=['--parent-journal',str(journal)]
                or intent.get('high_lock_path')!=context['high_lock_path'] or type(intent.get('parent_fd')) is not int
                or intent['parent_fd']<0 or outcome.get('status')!='PASS' or outcome.get('code')!='DISABLE_DRAIN_CONFIRMED'
                or outcome.get('exit')!=0 or outcome.get('timeout') is not False
                or outcome.get('fields',{}).get('FENCE_STATE')!='CONFIRMED_FALSE'
                or outcome.get('stdout_sha256')!=sha256(loaded['disable_stdout'])
                or outcome.get('stderr_sha256')!=sha256(loaded['disable_stderr'])
                or intent.get('actual_script')!=scope['source_root']+'/scripts/proxmox-refresh-control.sh'
                or sha256(read_ordinary(Path(intent['actual_script'])))!=intent['actual_script_sha256']):
            raise ReleaseError('TARGET_UP_DISABLE_INVALID')
        for key,suffix in {'disable_outcome':'outcome.json','disable_stdout':'stdout.private','disable_stderr':'stderr.private'}.items():
            if Path(history[key]['path'])!=capture/suffix:raise ReleaseError('TARGET_UP_DISABLE_INVALID')
        root=verify_controller_source(approval['executor'])
        modules={n:str(Path(m.__file__).resolve()) for n,m in sys.modules.items() if n.startswith('runtime_release') and getattr(m,'__file__',None)}
        if (Path(__file__).resolve()!=root/'tools/runtime_release/source_material.py'
                or not all(Path(p).is_relative_to(root/'tools/runtime_release') for p in modules.values())
                or sys.flags.isolated!=1 or not sys.dont_write_bytecode):raise ReleaseError('TARGET_UP_EXECUTOR_INVALID')
        python=_trusted_file(Path(scope['python']).resolve())
        interpreter={'path':scope['python'],'resolved':str(python),'sha256':sha256(read_ordinary(python)),
                     'identity':file_identity(python.lstat())}
        if Path(sys.executable).resolve()!=python or approval['interpreter']!=interpreter:
            raise ReleaseError('TARGET_UP_EXECUTOR_INVALID')
        for key,ref in approval['bindings'].items():
            if confirming and key in {'current','active','owner'}:continue
            verify_pre_effect_file(ref,private=not key.endswith(('_version','_manifest')))
        verify_pre_effect_file(approval['target_native_script'],expected_path=Path(scope['target_root'])/'scripts/proxmox-refresh-control.sh',private=False)
        directory=journal.parent/plan.operation_id/'target-up-confirm-forward'
        if not confirming:
            if context!=original:raise ReleaseError('TARGET_UP_HISTORY_CHANGED')
        else:
            marker={'contract':RC4_TARGET_UP_CONTRACT,'approval_sha256':sha256(raw),
                'original_post_up_sha256':sha256(loaded['post_up_unknown']),'reservation':str(directory)}
            frozen_intent=read_private_json(directory/'intent.json')
            frozen_target=read_private_json(directory/'target-confirmed.json')
            if (context.get('target_up_forward')!=marker or context.get('admission_before') is not True
                    or read_ordinary(directory/'original-post-up-unknown.json',private=True)!=loaded['post_up_unknown']
                    or read_private_json(directory/'approval-consumed.json')!={'path':str(path),'sha256':sha256(raw),'operation_id':plan.operation_id}):
                raise ReleaseError('TARGET_UP_HISTORY_CHANGED')
            if (frozen_intent.get('approval_sha256')!=sha256(raw) or frozen_intent.get('executor')!=approval['executor']
                    or frozen_intent.get('interpreter')!=interpreter or frozen_intent.get('original_post_up_sha256')!=sha256(loaded['post_up_unknown'])
                    or frozen_target!={'confirmation':'TARGET_UP_CONFIRMED_BY_ACTUAL_PLAN',
                        'formal_after':frozen_intent['formal_after'],'target_projection':frozen_intent['target_projection'],
                        'up_return_reconstructed':False}
                    or context.get('activation_receipt')!=frozen_intent['formal_after'] or context.get('active_published') is not True
                    or context.get('observation_target')!={'operation_id':plan.operation_id,'version_root':plan.version_root,
                        'source_commit':plan.source_commit,'project':plan.project}):raise ReleaseError('TARGET_UP_HISTORY_CHANGED')
        snapshot=json.loads(verify_pre_effect_file(previous['history']['source_snapshot']))
        old=json.loads(verify_pre_effect_file(previous['history']['old_complete']))
        return approval,{'approval_sha256':sha256(raw),'executor':approval['executor'],'interpreter':interpreter,
            'loaded_runtime_modules':modules,'actual_argv':list(sys.orig_argv),'disable_outer':intent,
            'disable_outer_outcome':outcome,'original_post_up_sha256':sha256(loaded['post_up_unknown']),
            'original_launch_ns':launch['created_ns'],'source_disable_capture':str(capture)},snapshot,old,json.loads(loaded['target_snapshot'])
    except ReleaseError:raise
    except (OSError,ValueError,TypeError,KeyError,IndexError) as exc:
        raise ReleaseError('TARGET_UP_APPROVAL_INVALID') from exc


def verify_ordinary_enable_chain(plan, reservation, capture, approval, audit, roles):
    """Confirm the one actual target native success, including a lost outer return.

    The ordinary native's durable producer has no external controller binding.
    Its UUID is selected by the unique actual DB audit, never an ambient scan.
    """
    from .application import _trusted_directory, _trusted_file
    from .core import read_private_json
    from .locks import DEFAULT_HIGH_LOCK_PATH, DEFAULT_CONTROL_LOCK_PATH
    try:
        reservation=Path(reservation);capture=Path(capture)
        requested=read_private_json(reservation/'enable-intent.json')
        parent_raw=read_ordinary(reservation/'enable-parent.json',private=True);parent=json.loads(parent_raw)
        if (requested['operation_id']!=plan.operation_id or capture.name!=requested['capture_id']
                or sha256(parent_raw)!=requested['parent_sha256'] or parent['plan']!=plan.as_dict()
                or parent.get('phase')!='ACTIVE_SELECTED' or parent.get('admission_before') is not True
                or parent.get('active_published') is not True):raise ValueError()
        outer=read_private_json(capture/'intent.json');script=Path(plan.version_root)/'scripts/proxmox-refresh-control.sh'
        journal=Path(outer['parent_journal']);stamp,summary=audit;child=summary['operation_id']
        if str(uuid.UUID(child))!=child:raise ValueError()
        expected_argv=[str(script),'enable','--reason','ACTIVATION_BEGIN','--parent-fd',str(outer['parent_fd']),
                       '--parent-journal',str(journal)]
        if (outer.get('argv')!=expected_argv or outer.get('action')!='enable' or outer.get('root')!=plan.version_root
                or journal!=capture.parent.parent.parent/(plan.operation_id+'.json')
                or outer.get('actual_script')!=str(script) or outer.get('actual_script_sha256')!=approval['target_native_script']['sha256']
                or outer.get('parent_sha256')!=sha256(parent_raw) or outer.get('plan_sha256')!=approval['plan_sha256']
                or outer.get('high_lock_path')!=str(DEFAULT_HIGH_LOCK_PATH)
                or outer.get('control_lock_path')!=str(DEFAULT_CONTROL_LOCK_PATH)
                or type(outer.get('parent_fd')) is not int or outer['parent_fd']<0
                or not requested['issued_at_ns']<=outer['issued_at_ns']<=stamp*1e9
                or outer.get('host_runtime')!=approval['bindings']['host_runtime']):raise ValueError()
        api_image=roles['api']['Image'];worker=roles['proxmox-refresh-worker']['Id']
        request={'action':'enable','api_image_digest':api_image,'hash_version':'proxmox-refresh-control-request-v1',
            'reason':'ACTIVATION_BEGIN','requested_enabled':True,'source_commit':plan.source_commit,
            'worker_container_id':worker,'worker_env_state':'ENABLED'}
        request_hash=sha256(json.dumps(request,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode())
        if (summary.get('action')!='enable' or summary.get('reason')!='ACTIVATION_BEGIN'
                or summary.get('result')!='SUCCESS' or summary.get('requested_enabled') is not True
                or summary.get('effective_enabled') is not True or summary.get('request_hash')!=request_hash
                or any(summary.get(k)!=v for k,v in request.items())):
            raise ValueError()
        directory=_trusted_directory(Path(RC4_TARGET_UP_SCOPE['native_capture_root'])/child)
        if stat.S_IMODE(directory.stat().st_mode)!=0o700:raise ValueError()
        result=read_private_json(directory/'native-return.json')
        expected={'contract':'C2_NATIVE_CAPTURE_CHAIN_V1','native_invocation_id':child,'operation_id':plan.operation_id,
            'action':'enable','result':'PASS','code':'ENABLE_CONFIRMED','control_code':'CONTROL_CHANGED',
            'fence_state':'CONFIRMED_TRUE','material_root':plan.version_root,'source_commit':plan.source_commit,
            'actual_script_path':str(script),'actual_script_sha256':approval['target_native_script']['sha256'],
            'binding_path':None,'binding_sha256':None,'controller_source':None,
            'plan_sha256':approval['plan_sha256'],'parent_sha256':sha256(parent_raw),'parent_journal':str(journal)}
        if any(result.get(k)!=v for k,v in expected.items()):raise ValueError()
        source=read_ordinary(_trusted_file(script))
        if sha256(source)!=expected['actual_script_sha256']:raise ValueError()
        embedded=source.decode().split("<<'PY'\n")[-1].rsplit('\nPY',1)[0]
        parser=next(n for n in ast.parse(embedded).body if isinstance(n,ast.FunctionDef) and n.name=='parse_cli')
        namespace={'Path':Path,'re':re}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[parser],type_ignores=[])),str(script),'exec'),namespace)
        prefix=['docker','compose','--project-name',plan.project,'--project-directory',plan.version_root,
                '--env-file',str(Path(plan.version_root)/'.env'),'-f',str(Path(plan.version_root)/'docker-compose.yml')]
        phases=[];names=set();container_names=set();fingerprints=set()
        children=result['children']
        if not isinstance(children,list) or not children:raise ValueError()
        for sequence,record in enumerate(children,1):
            if record.get('sequence')!=sequence or set(record['files'])!={'intent','result','stdout','stderr'}:raise ValueError()
            payload={}
            for kind,suffix in {'intent':'.intent.json','result':'.result.json','stdout':'','stderr':'.stderr'}.items():
                ref=record['files'][kind];name=f'out.{sequence}'+suffix
                if ref.get('name')!=name:raise ValueError()
                data=read_ordinary(directory/name,private=True)
                if ref.get('bytes')!=len(data) or ref.get('sha256')!=sha256(data):raise ValueError()
                names.add(name);payload[kind]=data
            intent=json.loads(payload['intent']);outcome=json.loads(payload['result'])
            if (any(intent.get(k)!=v for k,v in {'action':'enable','native_invocation_id':child,
                    'material_root':plan.version_root,'source_commit':plan.source_commit,'parent_journal':str(journal),
                    'plan_sha256':approval['plan_sha256'],'high_lock_path':str(DEFAULT_HIGH_LOCK_PATH),
                    'control_lock_path':str(DEFAULT_CONTROL_LOCK_PATH),'control_fd':9,'parent_fd':outer['parent_fd']}.items())
                    or outcome.get('timeout') is not False or type(outcome.get('exit')) is not int
                    or outcome.get('stdout')!=str(directory/f'out.{sequence}')
                    or outcome.get('stderr')!=str(directory/f'out.{sequence}.stderr')
                    or outcome.get('stdout_sha256')!=sha256(payload['stdout'])
                    or outcome.get('stderr_sha256')!=sha256(payload['stderr'])):raise ValueError()
            kind,mode=intent.get('protocol_kind'),intent.get('protocol_mode')
            if kind in {'inspect','apply','status'}:
                parsed=namespace['parse_cli'](directory/f'out.{sequence}',kind=kind,mode=mode,action='enable')
                if outcome['exit']!=0 or parsed['RESULT']!='PASS':raise ValueError()
            elif kind not in {'','scheduler'}:raise ValueError()
            phase=intent.get('phase')
            if (kind,mode,phase) not in {('inspect','preflight','PREFLIGHT'),('apply','','APPLY')}:continue
            if phase=='APPLY' and not intent['issued_at_ns']<=stamp*1e9<=outcome['ended_at_ns']:raise ValueError()
            argv=intent['argv'];options=argv[len(prefix):len(prefix)+14]
            if argv[:len(prefix)]!=prefix or len(options)!=14:raise ValueError()
            name=options[9]
            if (not name.startswith('remote-ops-p2-003-control-') or name in container_names
                    or str(uuid.UUID(name.removeprefix('remote-ops-p2-003-control-')))!=name.removeprefix('remote-ops-p2-003-control-')
                    or options!=['--profile','admin','run','--rm','--pull','never','--no-deps','-T','--name',name,
                        '--label','org.opencontainers.image.created_by=remote-ops-proxmox-refresh-control',
                        '--label','org.opencontainers.image.invocation='+child]):raise ValueError()
            container_names.add(name);cursor=len(prefix)+14;environment={}
            keys=('ACTION','REASON','OPERATION_ID','REQUEST_HASH','SOURCE_COMMIT','API_IMAGE_DIGEST','WORKER_CONTAINER_ID',
                'WORKER_ENV_STATE','PHASE','INVOCATION_ID','INPUT_FINGERPRINT','PREFLIGHT_OK','PREFLIGHT_WORKER_ID','ATTESTATION_PATH')
            for key in keys:
                if argv[cursor]!='-e' or not argv[cursor+1].startswith('REMOTE_OPS_CONTROL_'+key+'='):raise ValueError()
                environment[key]=argv[cursor+1].split('=',1)[1];cursor+=2
            fingerprint=environment['INPUT_FINGERPRINT']
            if not re.fullmatch(r'[0-9a-f]{64}',fingerprint):raise ValueError()
            fingerprints.add(fingerprint)
            env={'ACTION':'enable','REASON':'ACTIVATION_BEGIN','OPERATION_ID':child,'REQUEST_HASH':request_hash,
                'SOURCE_COMMIT':plan.source_commit,'API_IMAGE_DIGEST':api_image,'WORKER_CONTAINER_ID':worker,
                'WORKER_ENV_STATE':'ENABLED','PHASE':phase,'INVOCATION_ID':child,'INPUT_FINGERPRINT':fingerprint,
                'PREFLIGHT_OK':str(phase=='APPLY').lower(),'PREFLIGHT_WORKER_ID':worker,
                'ATTESTATION_PATH':'/run/remote-ops/proxmox-refresh-control-attestation'}
            proof=directory/('proof.1' if phase=='PREFLIGHT' else 'proof.2')
            suffix=['--volume',str(proof)+':'+env['ATTESTATION_PATH']+':ro','--volume',str(DEFAULT_CONTROL_LOCK_PATH)+':'+str(DEFAULT_CONTROL_LOCK_PATH)+':ro',
                '--entrypoint','/usr/local/bin/remote-ops-runtime-env','admin-cli','python','-m','app.cli','proxmox-refresh-control']
            suffix+=(['inspect','--mode','preflight'] if phase=='PREFLIGHT' else ['enable','--reason','ACTIVATION_BEGIN'])
            if environment!=env or argv[cursor:]!=suffix:raise ValueError()
            attestation=read_private_json(proof);digest=attestation.pop('attestation_hash')
            if digest!=sha256(json.dumps(attestation,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()):raise ValueError()
            if any(attestation.get(k)!=v for k,v in {'action':'enable','operation_id':child,'invocation_id':child,
                    'reason':'ACTIVATION_BEGIN','source_commit':plan.source_commit,'api_image_digest':api_image,
                    'worker_container_id':worker,'worker_env_state':'ENABLED','request_hash':request_hash,'phase':phase,
                    'preflight_ok':phase=='APPLY','preflight_worker_id':worker,'input_fingerprint':fingerprint,
                    'lock_path':str(DEFAULT_CONTROL_LOCK_PATH),'version':'proxmox-refresh-control-attestation-v2'}.items()):raise ValueError()
            lock=DEFAULT_CONTROL_LOCK_PATH.stat()
            if attestation.get('lock_inode')!=f'{lock.st_dev}:{lock.st_ino}':raise ValueError()
            phases.append(phase)
        if phases!=['PREFLIGHT','APPLY'] or len(fingerprints)!=1 or {p.name for p in directory.glob('out.*')}!=names:raise ValueError()
        return {'native_invocation_id':child,'native_children':len(children),'native_return_sha256':sha256(read_ordinary(directory/'native-return.json',private=True)),
                'outer_return_reconstructed':False,'actual_success_confirmed':True}
    except (OSError,ValueError,KeyError,TypeError,IndexError,StopIteration,SyntaxError,RuntimeError,ReleaseError) as exc:
        raise ReleaseError('TARGET_UP_ENABLE_UNCONFIRMED') from exc


def verify_pre_effect_file(reference, *, expected_path=None, private=True):
    from .application import _trusted_file
    from .core import file_identity
    path = Path(reference['path'])
    if expected_path is not None and path != Path(expected_path):
        raise ReleaseError('PRE_EFFECT_DEPLOY_FILE_SCOPE_INVALID')
    _trusted_file(path, code='PRE_EFFECT_DEPLOY_FILE_INVALID')
    raw = read_ordinary(path, private=private)
    if (sha256(raw) != reference['sha256']
            or file_identity(path.lstat()) != reference['identity']):
        raise ReleaseError('PRE_EFFECT_DEPLOY_FILE_CHANGED')
    return raw


def verify_rc4_pre_effect_approval(app, context, approval_path):
    """Verify sealed history and the actual interpreter/complete host source.

    Live business facts and mutexes are independently checked by the facade.
    There is no production test switch: the single company scope is fixed.
    """
    from .application import _trusted_directory, _trusted_file
    from .core import read_private_json, file_identity
    from .operations import OperationPlan
    import sys
    try:
        scope = RC4_PRE_EFFECT_SCOPE
        path = _trusted_file(Path(approval_path), code='PRE_EFFECT_DEPLOY_APPROVAL_INVALID')
        raw = read_ordinary(path, private=True)
        approval = json.loads(raw)
        plan = OperationPlan.from_value(context['plan'])
        if (approval.get('version') != 1 or approval.get('approved_by') != 'PM'
                or approval.get('contract') != RC4_PRE_EFFECT_CONTRACT
                or approval.get('operation_id') != scope['operation_id']
                or context.get('operation_id') != scope['operation_id']
                or app.environment != scope['environment']
                or str(app.registry_root) != scope['registry_root']
                or str(app.version_root) != scope['target_root']
                or plan.kind != 'deploy' or plan.environment != scope['environment']
                or plan.version_root != scope['target_root']
                or plan.source_commit != scope['target_source']
                or plan.base_revision != scope['base_revision']
                or plan.target_revision != scope['target_revision']
                or plan.metadata.get('previous_version_root') != scope['source_root']
                or plan.metadata.get('previous_source_commit') != scope['source_source']
                or plan.metadata.get('profile') != 'ordinary'
                or plan.metadata.get('schema_transition')
                or plan.need_drain != ('pve',) or plan.final_state != 'preserve'
                or plan.services != ('api','sync-worker','revoke-worker','proxmox-refresh-worker',
                                     'frontend','gateway','gateway-worker','guacamole')
                or approval.get('plan_sha256') != sha256(canonical_bytes(plan.as_dict()))):
            raise ReleaseError('PRE_EFFECT_DEPLOY_SCOPE_INVALID')
        expected = app.engine._initial_context(plan)
        expected.update(status='UNKNOWN', phase='UNKNOWN', detail='CONTROL_STATE_UNKNOWN',
                        precondition_receipt=context.get('precondition_receipt'))
        precondition = context.get('precondition_receipt')
        required = {'source_verified','schema_verified','dependencies_verified'}
        defined = required | {'images_verified','healthy','retained_data_verified'}
        if (context != expected or not isinstance(precondition, dict)
                or not required <= precondition.keys() or not precondition.keys() <= defined
                or any(value is not True for key,value in precondition.items()
                       if key != 'retained_data_verified')
                # Ordinary before does not perform supersession retained-data
                # verification. Preserve its actual False, and old True fixtures.
                or ('retained_data_verified' in precondition
                    and type(precondition['retained_data_verified']) is not bool)):
            raise ReleaseError('PRE_EFFECT_DEPLOY_NOT_PRE_EFFECT')
        execution = Path(scope['execution_root'])
        history = approval['history']
        original = verify_pre_effect_file(history['original_unknown'])
        if original != read_ordinary(app.engine._journal_path(plan.operation_id), private=True):
            raise ReleaseError('PRE_EFFECT_DEPLOY_HISTORY_CHANGED')
        original_plan = json.loads(verify_pre_effect_file(history['plan'],
            expected_path=execution/'upgrade/deploy-plan.private.json'))
        if original_plan != {'operation_plan': plan.as_dict()}:
            raise ReleaseError('PRE_EFFECT_DEPLOY_PLAN_CHANGED')
        invocation = json.loads(verify_pre_effect_file(history['invocation'],
            expected_path=execution/'upgrade/apply-invocation.private.json'))
        argv = ['/usr/bin/bash', str(Path(scope['target_root'])/'scripts/remoteops'),
                '--registry-root', str(app.registry_root.parent), '--environment', app.environment,
                '--version-directory', scope['target_root'], 'deploy','apply','--plan',
                str(execution/'upgrade/deploy-plan.private.json')]
        pid = invocation.get('pid')
        if (invocation.get('argv') != argv or invocation.get('operation_id') != plan.operation_id
                or invocation.get('source_commit') != plan.source_commit
                or invocation.get('single_issue') is not True
                or type(pid) is not int or pid <= 1 or Path('/proc',str(pid)).exists()):
            raise ReleaseError('PRE_EFFECT_DEPLOY_CALLER_UNCONFIRMED')
        stdout = verify_pre_effect_file(history['stdout'], expected_path=execution/'upgrade/apply.stdout.private')
        verify_pre_effect_file(history['stderr'], expected_path=execution/'upgrade/apply.stderr.private')
        returned = json.loads(stdout)
        if returned.get('status') != 'UNKNOWN' or returned.get('operation_id') != plan.operation_id:
            raise ReleaseError('PRE_EFFECT_DEPLOY_RETURN_INVALID')
        seal_path = Path(history['seal_manifest']['path'])
        seal = json.loads(verify_pre_effect_file(history['seal_manifest']))
        _trusted_directory(seal_path.parent)
        sealed_original = False
        names = set()
        for row in seal:
            relative = Path(row['copy'])
            if (relative.is_absolute() or '..' in relative.parts or row['copy'] in names):
                raise ReleaseError('PRE_EFFECT_DEPLOY_SEAL_INVALID')
            names.add(row['copy'])
            copied = read_ordinary(_trusted_file(seal_path.parent/relative), private=True)
            if len(copied) != row['bytes'] or sha256(copied) != row['sha256_private']:
                raise ReleaseError('PRE_EFFECT_DEPLOY_SEAL_INVALID')
            if row['original'] == str(app.engine._journal_path(plan.operation_id)):
                sealed_original = copied == original
        if not sealed_original or len(seal) != 125:
            raise ReleaseError('PRE_EFFECT_DEPLOY_SEAL_INVALID')
        root = verify_controller_source(approval['executor'])
        if Path(__file__).resolve() != root/'tools/runtime_release/source_material.py':
            raise ReleaseError('PRE_EFFECT_DEPLOY_EXECUTOR_ROOT_INVALID')
        modules = {name:str(Path(module.__file__).resolve()) for name,module in sys.modules.items()
                   if name.startswith('runtime_release') and getattr(module,'__file__',None)}
        if (not all(Path(value).is_relative_to(root/'tools/runtime_release') for value in modules.values())
                or sys.flags.isolated != 1 or not sys.dont_write_bytecode):
            raise ReleaseError('PRE_EFFECT_DEPLOY_EXECUTOR_ROOT_INVALID')
        python = Path(scope['python'])
        resolved = _trusted_file(python.resolve(), code='PRE_EFFECT_DEPLOY_INTERPRETER_INVALID')
        interpreter = {'path':str(python),'resolved':str(resolved),
                       'sha256':sha256(read_ordinary(resolved)), 'identity':file_identity(resolved.lstat())}
        if (Path(sys.executable).resolve() != resolved or approval['interpreter'] != interpreter):
            raise ReleaseError('PRE_EFFECT_DEPLOY_INTERPRETER_INVALID')
        bindings = approval['bindings']
        paths = {
            'source_env': Path(scope['source_root'])/'.env',
            'source_compose': Path(scope['source_root'])/'docker-compose.yml',
            'target_env': Path(scope['target_root'])/'.env',
            'target_compose': Path(scope['target_root'])/'docker-compose.yml',
            'current': app.registry_root/'current-config.json',
            'active': app.registry_root/'active-deployment.json',
            'owner': app.registry_root/'owner/current.json',
            'host_runtime': app.registry_root/'host-runtime.json',
            'source_version': Path(scope['source_root'])/'VERSION.json',
            'source_manifest': Path(scope['source_root'])/'MANIFEST-SHA256.txt',
            'target_version': Path(scope['target_root'])/'VERSION.json',
            'target_manifest': Path(scope['target_root'])/'MANIFEST-SHA256.txt',
            'target_configured': Path(scope['target_root'])/'config/CONFIGURED.json',
        }
        if set(bindings) != set(paths):
            raise ReleaseError('PRE_EFFECT_DEPLOY_FILE_SCOPE_INVALID')
        for key,target in paths.items():
            verify_pre_effect_file(bindings[key], expected_path=target,
                                   private=not key.endswith(('_version','_manifest')))
        snapshot = json.loads(verify_pre_effect_file(history['source_snapshot'],
            expected_path=execution/'upgrade/preflight.private.json'))
        cleanup = json.loads(verify_pre_effect_file(history['cleanup_after'],
            expected_path=execution/'upgrade/own4a-orphan-cleanup-v2/after.private.json'))
        if (snapshot['plan'] != original_plan or snapshot['plan_sha256'] != history['plan']['sha256']
                or cleanup.get('business_unchanged') is not True or cleanup.get('evidence_error') is not None
                or cleanup.get('original_unknown_unchanged') is not True):
            raise ReleaseError('PRE_EFFECT_DEPLOY_HISTORY_INVALID')
        old_complete = json.loads(verify_pre_effect_file(history['old_complete']))
        if (old_complete.get('operation_id') != '4a20507c-d9c5-4cfb-b585-84eeaa2dc7b2'
                or old_complete.get('status') != 'COMPLETE' or old_complete.get('schema_phase') != 'COMMITTED'
                or old_complete['plan']['source_commit'] != scope['source_source']
                or old_complete['plan']['version_root'] != scope['source_root']
                or old_complete['plan']['project'] != plan.project):
            raise ReleaseError('PRE_EFFECT_DEPLOY_HISTORY_INVALID')
        return approval, {'approval_path':str(path),'approval_sha256':sha256(raw),
                          'executor':approval['executor'],'interpreter':interpreter,
                          'loaded_runtime_modules':modules,'actual_argv':list(sys.orig_argv),
                          'original_unknown_sha256':sha256(original),'plan_sha256':approval['plan_sha256']}, snapshot, cleanup, old_complete
    except ReleaseError:
        raise
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise ReleaseError('PRE_EFFECT_DEPLOY_APPROVAL_INVALID') from exc


def trusted_system_bash():
    from .application import _trusted_directory
    from .core import file_identity
    path = Path("/usr/bin/bash")
    _trusted_directory(path.parent)
    raw = read_ordinary(path)
    info = path.lstat()
    if info.st_mode & 0o022 or not info.st_mode & 0o111:
        raise ReleaseError("NATIVE_BASH_IDENTITY_INVALID")
    return {"path": str(path), "sha256": sha256(raw), "identity": file_identity(info)}


def verify_native_controller_binding(path, *, script=None, parent_journal=None):
    """Explicit immutable controller code and read-only business material binding."""
    from .core import read_private_json
    from .application import _trusted_directory
    from .locks import DEFAULT_HIGH_LOCK_PATH, DEFAULT_CONTROL_LOCK_PATH

    _trusted_directory(Path(path).parent)
    value = read_private_json(Path(path))
    if (value.get("version") != 1 or value.get("approved_by") != "PM"
            or value.get("contract") != "C2_NATIVE_CONTROLLER_MATERIAL_V1"):
        raise ReleaseError("NATIVE_CONTROLLER_BINDING_INVALID")
    root = verify_controller_source(value)
    native = root / "deploy/p2-003/scripts/proxmox-refresh-control.sh"
    if (script is not None and Path(script) != native
            or sha256(read_ordinary(native)) != value["native_script_sha256"]):
        raise ReleaseError("NATIVE_CONTROLLER_SCRIPT_INVALID")
    material = _trusted_directory(Path(value["material_root"]))
    version = json.loads(read_ordinary(material / "VERSION.json"))
    material_manifest = read_ordinary(material / "MANIFEST-SHA256.txt")
    original = read_ordinary(material / "scripts/proxmox-refresh-control.sh")
    if (version.get("source_commit") != value["material_source"]
            or sha256(material_manifest) != value["material_manifest_sha256"]
            or sha256(original) != value["material_native_script_sha256"]
            or (sha256(original) + "  scripts/proxmox-refresh-control.sh") not in material_manifest.decode().splitlines()
            or value["high_lock_path"] != str(DEFAULT_HIGH_LOCK_PATH)
            or value["control_lock_path"] != str(DEFAULT_CONTROL_LOCK_PATH)):
        raise ReleaseError("NATIVE_CONTROLLER_MATERIAL_INVALID")
    parent = Path(value["parent_journal"])
    journal = read_private_json(parent)
    plan = journal["plan"]
    if (parent_journal is not None and Path(parent_journal) != parent
            or journal["operation_id"] != value["operation_id"]
            or sha256(canonical_bytes(plan)) != value["plan_sha256"]
            or plan["version_root"] != str(material)
            or plan["source_commit"] != value["material_source"]
            or journal["high_lock_path"] != value["high_lock_path"]):
        raise ReleaseError("NATIVE_CONTROLLER_PARENT_INVALID")
    if str(uuid.UUID(value["native_invocation_id"])) != value["native_invocation_id"]:
        raise ReleaseError("NATIVE_CONTROLLER_BINDING_INVALID")
    return value


def verify_bound_source(root: Path, identity):
    root = Path(root)
    if str(root) != identity.version_root or identity.material_digest is None:
        raise ReleaseError("SCHEMA_SOURCE_MATERIAL_PROOF_REQUIRED")
    layout = resolve_layout(root, expected_source=identity.source_commit)
    version = json.loads(read_ordinary(root / "VERSION.json"))
    if (
        version.get("source_commit") != identity.source_commit
        or sha256(canonical_bytes(version)) != identity.material_digest
    ):
        raise ReleaseError("SCHEMA_SOURCE_MATERIAL_CHANGED")
    entries = {}
    for line in (
        read_ordinary(root / "MANIFEST-SHA256.txt").decode("ascii").splitlines()
    ):
        if not line:
            continue
        match = re.fullmatch(r"([0-9a-f]{64})  ([^/].*)", line)
        if match is None:
            raise ReleaseError("SCHEMA_SOURCE_MANIFEST_INVALID")
        digest, relative = match.groups()
        if relative in entries or any(
            x in {"", "..", "."} for x in relative.split("/")
        ):
            raise ReleaseError("SCHEMA_SOURCE_MANIFEST_INVALID")
        entries[relative] = digest
    modules = {}
    for path in (root / "scripts" / "runtime_release").glob("*.py"):
        raw = read_ordinary(path)
        if sha256(raw) != entries.get(path.relative_to(root).as_posix()):
            raise ReleaseError("SCHEMA_SOURCE_HELPER_CHANGED")
        modules[path.name] = raw
    if not {"__init__.py", "core.py", "material.py", "layout.py"} <= set(modules):
        raise ReleaseError("SCHEMA_SOURCE_HELPER_CHANGED")
    if entries.get("VERSION.json") != sha256(read_ordinary(root / "VERSION.json")):
        raise ReleaseError("SCHEMA_SOURCE_MATERIAL_CHANGED")
    code = (
        "import json,sys\nfrom pathlib import Path\n"
        "sys.path.insert(0,sys.argv[3])\n"
        "from runtime_release.material import verify_release\n"
        "r=verify_release(Path(sys.argv[1]),expected_source=sys.argv[2])\n"
        "print(json.dumps(r.version_record,sort_keys=True))\n"
    )
    try:
        # Import only the verified .py bytes, never an old unmanifested pyc.
        with tempfile.TemporaryDirectory(
            prefix="remoteops-source-verify-"
        ) as directory:
            temporary = Path(directory).resolve()
            if temporary.parent != Path(tempfile.gettempdir()).resolve():
                raise ValueError()
            package = temporary / "runtime_release"
            package.mkdir(mode=0o700)
            for name, raw in modules.items():
                (package / name).write_bytes(raw)
            r = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    "-c",
                    code,
                    str(root),
                    identity.source_commit,
                    str(temporary),
                ],
                capture_output=True,
                timeout=120,
            )
            if r.returncode != 0 or json.loads(r.stdout) != version:
                raise ValueError()
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise ReleaseError("SCHEMA_SOURCE_NATIVE_VERIFIER_FAILED") from None
    return SimpleNamespace(layout=layout, version_record=version)


def approved_role_values(registry_root, revision, *, require_published_compose=False):
    """Read the same completed config projection used by application consumers."""
    from .config import RoleSnapshot, map_database_clients
    from .core import read_private_json

    accepted = None
    approved_compose = None
    for path in (Path(registry_root) / "journal").glob("*.json"):
        try:
            if str(uuid.UUID(path.stem)) != path.stem:
                continue
        except ValueError:
            continue
        journal = read_private_json(path)
        plan = journal.get("plan", {})
        if (journal.get("status") != "COMMITTED" or plan.get("kind") != "config"
                or plan.get("target_revision") != revision.revision):
            continue
        if (journal.get("effect_completed") is not True
                or plan.get("source_commit") != revision.source.source_commit
                or plan.get("version_root") != revision.source.version_root):
            raise ReleaseError("CONFIG_ROLE_PROVENANCE_INVALID")
        stage = Path(registry_root) / "journal" / path.stem / "files"
        metadata = read_private_json(stage / "metadata.json")
        raw = read_ordinary(stage / "compose-render.json", private=True)
        if (metadata.get("status") != "PUBLISHED" or sha256(raw) != metadata.get("render_sha256")
                or metadata.get("target_revision") != revision.revision):
            raise ReleaseError("CONFIG_ROLE_PROVENANCE_INVALID")
        rendered = json.loads(raw)
        if require_published_compose:
            compose = read_ordinary(stage / "docker-compose.yml", private=True)
            if (metadata.get("operation_id") != path.stem
                    or metadata.get("version_root") != revision.source.version_root
                    or metadata.get("source_commit") != revision.source.source_commit
                    or metadata.get("compose_sha256") != sha256(compose)
                    or rendered.get("compose_text") != compose.decode()
                    or approved_compose is not None and approved_compose != compose):
                raise ReleaseError("CONFIG_ROLE_PROVENANCE_INVALID")
            approved_compose = compose
        roles = {name: RoleSnapshot.from_mapping(name, item)
                 for name, item in rendered["role_values"].items()}
        clients = {client.client: client for client in map_database_clients(revision.values)}
        roles = {name: role.with_database_client(clients[name]) if name in clients else role
                 for name, role in roles.items()}
        if accepted is not None and accepted != roles:
            raise ReleaseError("CONFIG_ROLE_PROVENANCE_INVALID")
        accepted = roles
    if require_published_compose:
        if accepted is None or approved_compose is None:
            raise ReleaseError("SCHEMA_SOURCE_PUBLISHED_PROJECTION_REQUIRED")
        return accepted, approved_compose
    return accepted if accepted is not None else revision.role_values


def validate_projected_container(row, *, role, project, root, config_files, rendered, image):
    """Add execution provenance to the existing exact legacy role comparison."""
    from .legacy import validate_container

    service = rendered["services"][role]
    config = row.get("Config", {})
    labels = config.get("Labels") or {}
    expected_workdir = service.get("working_dir", image.get("Config", {}).get("WorkingDir", ""))
    if (labels.get("com.docker.compose.project.working_dir") != str(root)
            or labels.get("com.docker.compose.project.config_files") != config_files
            or config.get("WorkingDir", "") != expected_workdir):
        raise ReleaseError("SCHEMA_SOURCE_EXECUTION_SCOPE_INVALID")
    validate_container(row, role=role, project=project, service=service,
                       rendered=rendered, image=image, cid=row["Id"])


def verify_source_workers(native, rows):
    """Authorize actual workers from the registry source/config, never a sample."""
    from .config import CurrentConfigStore, SubprocessComposeRenderer, _validate_role_render_projection

    root = Path(native.spec["source"]["root"])
    store = CurrentConfigStore(native.directory.parents[2], environment=native.plan.environment)
    current = store.read_current()
    if current is None or current.revision != native.plan.base_revision:
        raise ReleaseError("SCHEMA_SOURCE_CONFIG_REVISION_CHANGED")
    revision = store.read_revision(current.revision)
    if (revision.config_digest != current.config_digest
            or revision.source.version_root != str(root)
            or revision.source.source_commit != native.spec["source"]["source_commit"]):
        raise ReleaseError("SCHEMA_SOURCE_CONFIG_IDENTITY_INVALID")
    verify_bound_source(root, revision.source)
    compose = read_ordinary(root / "docker-compose.yml", private=True)
    from .config import parse_env
    values = parse_env(read_ordinary(root / ".env", private=True).decode())
    semantic = dict(values)
    semantic.pop("APP_PROXMOX_BACKGROUND_REFRESH_ENABLED", None)
    if (sha256(compose) != native.spec["source"]["compose_sha256"]
            or sha256(canonical_bytes(semantic)) != native.spec["source"]["semantic_env_sha256"]
            or values.get("COMPOSE_PROJECT_NAME") != native.plan.project):
        raise ReleaseError("SCHEMA_SOURCE_CONFIG_CHANGED")
    roles, approved_compose = approved_role_values(store.root, revision, require_published_compose=True)
    if compose != approved_compose:
        raise ReleaseError("SCHEMA_SOURCE_COMPOSE_NOT_APPROVED")
    selected = {role: roles[role] for role in rows}
    rendered = SubprocessComposeRenderer(native.docker).render_json(
        compose.decode(), values, project_directory=str(root))
    _validate_role_render_projection(rendered, selected, project_directory=str(root), env_values=values)
    for role, row in rows.items():
        image = native.inspect(row["Image"])
        validate_projected_container(row, role=role, project=native.plan.project, root=root,
                                     config_files=str(root / "docker-compose.yml"),
                                     rendered=rendered, image=image)
        # This exact old image must execute its immutable code. A code-covering
        # mount or tmpfs is forbidden even if a sampled config happened to carry it.
        execution = ("/app", "/workspace/backend", "/usr/local", "/usr/bin", "/bin",
                     "/lib", "/lib64", "/usr/lib", "/sbin", "/usr/sbin")
        paths = [m["Destination"] for m in row.get("Mounts", [])]
        paths += list((row.get("HostConfig", {}).get("Tmpfs") or {}))
        for path in paths:
            if any(path == "/" or path == p or path.startswith(p + "/")
                   or p.startswith(path.rstrip("/") + "/") for p in execution):
                raise ReleaseError("SCHEMA_SOURCE_CODE_OVERLAY_FORBIDDEN")
    return {"revision": revision.revision, "fingerprint": revision.fingerprint,
            "material_digest": revision.source.material_digest,
            "compose_sha256": sha256(compose),
            "roles_sha256": sha256(canonical_bytes({k: v.to_mapping() for k, v in selected.items()}))}
