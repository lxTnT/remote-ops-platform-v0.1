"""Real frozen SDK/locks/journals/publishers, synthetic Docker/PVE/DB I/O."""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

sys.dont_write_bytecode = True
ROOT = Path(__file__).parents[2]
sys.path.insert(0, str(ROOT / "tools/tests"))
spec = importlib.util.spec_from_file_location("confirm_tool", ROOT / "tools/maintenance/fe013d_confirm_existing_deploy.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

pytestmark = pytest.mark.skipif(os.name != "posix" or os.geteuid() != 0, reason="requires isolated root Linux fixture")


def write(path, value, mode=0o600):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    raw = value if isinstance(value, bytes) else tool.canonical(value)
    path.write_bytes(raw)
    path.chmod(mode)
    return raw


def reference(path):
    return {"path": str(path), "sha256": tool.digest(path.read_bytes())}


def h(value):
    return hashlib.sha256(value.encode()).hexdigest()


@pytest.fixture
def sdk():
    return tool.load_sdk(ROOT)


@pytest.fixture
def fixture(tmp_path, sdk):
    from test_runtime_release_config import actual_values, role_snapshots
    base = tmp_path
    source, target, private = (base / name for name in ("source", "target", "private"))
    for directory in (source, target, private):
        directory.mkdir(mode=0o700)
    catalog = private / "catalog.properties"
    write(catalog, b"".join((f"connection.synthetic{i}.protocol=rdp\nconnection.synthetic{i}.parameter.security=nla\nconnection.synthetic{i}.parameter.ignore-cert=true\n").encode() for i in range(9)))
    image_names = ["remote-ops/api:fixture-rc2", "remote-ops/gateway:fixture-rc2", "remote-ops/frontend:fixture-rc2", "mysql:8.4", "mysql:8.0", "guacamole/guacamole:1.6.0", "guacamole/guacd:1.6.0", "nginx:1.27-alpine"]
    images = [{"image": name, "image_id": "sha256:" + h(name), "source_commit": tool.BUSINESS} for name in image_names]
    def package(root, source_sha):
        (root / "scripts").mkdir(mode=0o700)
        write(root / "SOURCE-COMMIT.txt", (source_sha + "\n").encode(), 0o644)
        write(root / "scripts/sentinel.txt", b"synthetic static script identity\n", 0o644)
        write(root / "extensions/extension.jar", b"synthetic jar\n", 0o644)
        write(root / "offline-images/MANIFEST.json", images, 0o644)
        version = {"schema_version": 2, "layout": "flat-v2", "product_version": "v0.13.0-rc.2", "source_commit": source_sha,
                   "required_db_schemas": [{"service": key, "heads": value} for key, value in tool.HEADS.items()],
                   "image_manifest": {"path": "offline-images/MANIFEST.json", "sha256": tool.digest((root / "offline-images/MANIFEST.json").read_bytes())},
                   "jar": {"path": "extensions/extension.jar", "sha256": tool.digest((root / "extensions/extension.jar").read_bytes())}}
        write(root / "VERSION.json", version, 0o644)
        rows = []
        for path in sorted(root.rglob("*")):
            if path.is_file():
                rows.append(tool.digest(path.read_bytes()) + "  " + path.relative_to(root).as_posix())
        write(root / "MANIFEST-SHA256.txt", ("\n".join(rows) + "\n").encode(), 0o644)
    package(source, tool.SOURCE)
    package(target, tool.BUSINESS)
    values = actual_values()
    values.update(COMPOSE_PROJECT_NAME="synthetic", GUACAMOLE_CONNECTION_CATALOG_HOST_PATH=str(catalog), API_IMAGE=image_names[0], GATEWAY_IMAGE=image_names[1], FRONTEND_IMAGE=image_names[2])
    for key in ("APP_REGISTRATION_SOURCE_JSON", "APP_REGISTRATION_ENABLED", "REGISTRATION_SOURCE_PROOF_FILE", "REGISTRATION_SOURCE_PROOF_SHA256"):
        values.pop(key, None)
    values[tool.KEY] = "true"
    for root in (source, target):
        write(root / ".env", sdk.config._render_env_text(values).encode())
        write(root / "docker-compose.yml", b"services: {}\n")
    state_file = private / "external-control.json"
    write(state_file, {"enabled": False, "enable": 0, "disable": 0, "unknown": False})
    low = private / "control.lock"
    write(low, b"")
    driver = private / "pve-driver"
    driver.write_text("#!" + sys.executable + "\n" +
        "import fcntl,json,sys\nfrom pathlib import Path\n" +
        "p=Path(" + repr(str(state_file)) + ");v=json.loads(p.read_text());a=sys.argv[1]\n" +
        "if a in {'enable','disable'}:\n" +
        " f=open(" + repr(str(low)) + ",'r+');fcntl.flock(f,fcntl.LOCK_EX);v[a]+=1;v['enabled']=a=='enable';p.write_text(json.dumps(v))\n" +
        " if a=='enable' and v['unknown']:\n  print('RESULT: FAIL\\nCODE: CONTROL_COMMIT_UNKNOWN');raise SystemExit(1)\n" +
        "code='STATUS_OK' if a=='status' else 'ENABLE_CONFIRMED' if a=='enable' else 'DISABLE_DRAIN_CONFIRMED'\n" +
        "print('RESULT: PASS\\nCODE: '+code+'\\nCONTROL_CODE: CONTROL_CHANGED\\nFENCE_STATE: '+('CONFIRMED_TRUE' if v['enabled'] else 'CONFIRMED_FALSE')+'\\nDRAIN_STATE: '+('BLOCKED' if v['enabled'] else 'CONFIRMED')+'\\nRESIDUAL_PRESENT: false')\n")
    driver.chmod(0o755)
    registry = base / "registry"
    registry.mkdir(mode=0o700)
    env_root = registry / "synthetic"
    env_root.mkdir(mode=0o700)
    host = env_root / "host-runtime.json"
    host_paths=list(dict.fromkeys(str(Path(path).resolve()) for path in (str(Path(sys.executable).parent), "/usr/bin", "/bin")))
    write(host, {"python": sys.executable, "path": host_paths})
    f = SimpleNamespace(base=base, source=source, target=target, private=private, state_file=state_file, images=images, values=values, lose_return=False, unhealthy=False, extra_activity=False, sdk=sdk)
    class Native(sdk.operations.SubprocessActionAdapter):
        def up(self, *args, **kwargs):
            raise AssertionError("controller must never up")
        def disable(self, *args, **kwargs):
            raise AssertionError("controller must never disable")
        def validate_deployment(self, plan, phase):
            require_phase = phase == "after"
            assert require_phase and plan.kind == "deploy"
            return sdk.owner.ActionOutcome("PASS", "DEPLOYMENT_VERIFIED", fields={**{key: not f.unhealthy for key in tool.FIVE}, "retained_data_verified": False})
        def enable(self, **kwargs):
            result = super().enable(**kwargs)
            if f.lose_return:
                f.lose_return = False
                raise RuntimeError("synthetic lost return after actual captured child")
            return result
    native = Native(root=target, project="synthetic", control_script=driver, host_path=host_paths, host_runtime_descriptor=host)
    def layout_verifier(root, expected_source=None):
        layout = importlib.import_module("runtime_release.layout").resolve_layout(root, expected_source=expected_source)
        return SimpleNamespace(layout=layout, root=root)
    app = sdk.application.RuntimeApplication(registry, "synthetic", target, adapter=native, material_verifier=layout_verifier)
    app.engine.high_lock_path = private / "high.lock"
    app.engine.control_lock_path = low
    draft = sdk.config.import_actual(values, environment="synthetic", source=sdk.config.SourceIdentity(str(source), tool.SOURCE), role_values=role_snapshots(actual=True))
    base_revision = sdk.config.ConfigRevision.from_draft("source-staged", draft)
    target_revision = sdk.config.ConfigRevision.from_values("rc2-target", "synthetic", sdk.config.SourceIdentity(str(target), tool.BUSINESS), base_revision.values, role_values=base_revision.role_values, capability_rules=base_revision.capability_rules)
    app.store.bootstrap(base_revision)
    app.store._write_immutable_revision(target_revision)
    app.store.write_active_selection({"environment_ref": "synthetic", "project": "synthetic", "version_root": str(source), "source_commit": tool.SOURCE, "config_revision_at_selection": base_revision.revision, "previous_version_root": None, "operation_id": "11111111-1111-4111-8111-111111111111"})
    write(env_root / "owner/current.json", {"key": tool.KEY, "value": True, "raw_hex": (source / ".env").read_bytes().hex(), "raw_sha256": tool.digest((source / ".env").read_bytes()), "version_root": str(source), "source_commit": tool.SOURCE, "config_revision": base_revision.revision, "trusted": True, "completed": True, "producer": "config_apply", "accepted": True, "owner_uid": 0})
    plan = sdk.operations.OperationPlan(tool.OPERATION, "deploy", "synthetic", "synthetic", target_revision.revision,
        version_root=str(target), source_commit=tool.BUSINESS, services=tool.APPS, need_drain=("pve",), base_revision=base_revision.revision,
        metadata={"profile": "ordinary", "previous_source_commit": tool.SOURCE, "previous_version_root": str(source), "target_env_sha256": tool.digest((target / ".env").read_bytes()), "target_compose_sha256": tool.digest((target / "docker-compose.yml").read_bytes())})
    parent = app.engine._journal_path(tool.OPERATION)
    context = app.engine._initial_context(plan)
    context.update(admission_before=True, phase="MAINTENANCE", precondition_receipt={key: True for key in tool.FIVE})
    with app.engine._operation_lock():
        app.engine._write_journal(context)
    original_native = sdk.operations.SubprocessActionAdapter(root=source, project="synthetic", control_script=driver, host_path=native.host_path, host_runtime_descriptor=host)
    with app.engine._operation_lock() as high:
        original_native.disable(reason="MAINTENANCE_DISABLE", parent_lock=high, journal_path=parent)
    capture = next((parent.with_suffix("") / "native-control-captures").iterdir())
    r, w = os.pipe()
    process = subprocess.Popen([sys.executable, "-c", "import os,sys;os.read(int(sys.argv[1]),1);sys.stderr.write('application not healthy after 30s\\n');raise SystemExit(1)", str(r)], pass_fds=(r,), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    os.close(r)
    start = Path(f"/proc/{process.pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
    started = time.monotonic_ns()
    argv = ["docker", "compose", "--project-name", "synthetic", "--project-directory", str(target), "--env-file", str(target / ".env"), "-f", str(target / "docker-compose.yml"), "up", "-d", "--wait", "--wait-timeout", "30", "--pull", "never", "--no-build", "--no-deps", *tool.APPS]
    intent = {"call_id": tool.UP_CALL, "pid": process.pid, "pid_starttime": start, "boot_id": tool.current_caller()["boot_id"], "argv": argv, "started_monotonic_ns": started}
    with app.engine._operation_lock():
        app.engine._persist_service_intent(context, plan, intent)
        os.write(w, b"R"); os.close(w)
        stdout, stderr = process.communicate()
        original_native.last_service_receipt = {**intent, "stdout": stdout, "stderr": stderr, "exit": process.returncode, "timeout": False, "status": "UNKNOWN", "completed_monotonic_ns": time.monotonic_ns()}
        app.engine._persist_service_receipt(context, adapter=original_native)
        context.update(status="UNKNOWN", phase="UNKNOWN", detail="SERVICE_ACTION_UNKNOWN")
        app.engine._write_journal(context)
    image_for = {**{role: image_names[0] for role in ("api", "sync-worker", "revoke-worker", "proxmox-refresh-worker")}, **{role: image_names[1] for role in ("gateway", "gateway-worker")}, "frontend": image_names[2], "guacamole": image_names[5], "app-mysql": image_names[3], "gateway-db": image_names[3], "guac-db": image_names[4], "guacd": image_names[6]}
    image_ids = {row["image"]: row["image_id"] for row in images}
    network_id = h("network")
    rendered = {"services": {}, "networks": {"default": {"name": "synthetic_default"}}, "volumes": {}, "secrets": {}}
    live, baseline = [], []
    for index, role in enumerate(tool.APPS + tool.DATA):
        env = {tool.KEY: "true"} if role == "proxmox-refresh-worker" else {}
        service = {"image": image_for[role], "environment": env, "networks": {"default": {}}, "command": ["synthetic"], "entrypoint": [], "user": ""}
        rendered["services"][role] = service
        mounts = [{"Type": "volume", "Name": "synthetic-" + role, "Source": "/synthetic/" + role, "Destination": "/data", "RW": True}] if role in tool.DATA else []
        row = {"Id": h("new-" + role), "Image": image_ids[image_for[role]], "Created": "2026-01-01T00:00:00Z", "Name": "/synthetic-" + role,
               "State": {"Status": "running", "Running": True, "Pid": 100 + index, "Paused": False, "Restarting": False, "OOMKilled": False, "Health": {"Status": "healthy"}, "StartedAt": "2026-01-01T00:00:01Z"},
               "RestartCount": 0, "Mounts": mounts, "HostConfig": {"PortBindings": {}, "ExtraHosts": []}, "NetworkSettings": {"Networks": {"synthetic_default": {"NetworkID": network_id}}},
               "Config": {"Image": image_for[role], "Labels": {"com.docker.compose.project": "synthetic", "com.docker.compose.service": role, "com.docker.compose.project.working_dir": str(target), "com.docker.compose.project.config_files": str(target / "docker-compose.yml"), "org.opencontainers.image.revision": tool.BUSINESS}, "Env": [key + "=" + value for key, value in env.items()], "Cmd": ["synthetic"], "Entrypoint": [], "User": ""}}
        live.append(row)
        old = copy.deepcopy(row)
        if role in tool.APPS:
            old["Id"] = h("old-" + role)
            old["Config"]["Labels"]["com.docker.compose.project.working_dir"] = str(source)
            old["Config"]["Labels"]["org.opencontainers.image.revision"] = tool.SOURCE
        baseline.append(old)
    for index in range(2):
        retired = {"Id": h("retired" + str(index)), "State": {"Running": False}, "Config": {"Labels": {"com.docker.compose.project": "synthetic"}}}
        live.append(retired); baseline.append(copy.deepcopy(retired))
    nine = [{"id": h(str(i))[:32], "pool_id": "synthetic-pool", "dedicated_environment_id": None, "proxmox_node": "synthetic-node", "proxmox_vm_id": 900+i, "guacamole_connection_id": "synthetic"+str(i), "compatibility_key": "synthetic", "status": "MAINTENANCE", "registration_source_marker": None} for i in range(9)]
    counts = {key: 0 for key in ("slots", "leases", "sessions", "launches", "claims", "revokes", "transfers", "transfer_outbox", "sync_pending", "onboarding_operations")}
    counts.update(head=tool.HEADS["backend"][0], idle_fence=1)
    write(private / "containers-before.json", baseline)
    write(private / "containers-target.json", live)
    write(private / "nine.json", nine)
    jobs = private / "jobs"; jobs.mkdir(mode=0o700)
    write(jobs / "hmac.key", b"synthetic-only-hmac\n")
    write(private / "plan.json", {"operation_plan": plan.as_dict()})
    f.app, f.native, f.parent, f.plan, f.live, f.baseline, f.nine, f.counts = app, native, parent, plan, live, baseline, nine, counts
    f.gate = private / "gate/inflight.json"; f.gate.parent.mkdir(mode=0o700)
    class Reader:
        def run(self, argv, **kwargs):
            rows = f.live
            if argv[:3] == ["docker", "network", "inspect"]:
                return tool.canonical([{"Name": argv[3], "Id": network_id}])
            if argv[:3] == ["docker", "image", "inspect"]:
                return tool.canonical([{"Id": image_ids[argv[3]], "Config": {"Env": [], "Cmd": ["synthetic"], "Entrypoint": [], "User": ""}}])
            if argv[:2] == ["docker", "ps"]:
                role = next((value.rsplit("=", 1)[1] for value in argv if value.startswith("label=com.docker.compose.service=")), None)
                if role:
                    return ("\n".join(row["Id"] for row in rows if row["Config"]["Labels"].get("com.docker.compose.service") == role) + "\n").encode()
                return ("\n".join(row["Id"] for row in rows) + "\n").encode()
            if argv[:2] == ["docker", "inspect"]:
                return tool.canonical([row for row in rows if row["Id"] in argv[2:]])
            if argv[:2] == ["docker", "exec"]:
                assert "drain_snapshot" in argv[argv.index("-c") + 1]
                enabled = json.loads(state_file.read_text())["enabled"]
                return tool.canonical({"control": {"schema_ok": True, "db_time_ok": True, "enabled": enabled, "time_block": False, "circuit_active": False, "owner_present": False, "claim_active": False, "pending_present": False}, "drain": ["CONFIRMED_TRUE" if enabled else "CONFIRMED_FALSE", "BLOCKED" if enabled else "PENDING"]})
            raise AssertionError("unexpected synthetic external command")
    def facts_factory(s, application, adapter, p):
        class Facts:
            def containers(self):return copy.deepcopy(f.live)
            def database(self):return {"counts": {**f.counts, **({"leases": 1} if f.extra_activity else {})}, "nine": copy.deepcopy(f.nine)}
        return Facts()
    def observer_factory(s, application, adapter, p):
        external = s.legacy.MigrationRuntime(adapter, p, application.registry_root)
        external.reader = Reader()
        external._rendered = rendered
        return tool.DeployControlObserver(s, application, adapter, p, external=external, gate=f.gate)
    f.facts_factory, f.observer_factory = facts_factory, observer_factory
    context = json.loads(parent.read_text())
    a = {"version": 1, "contract": tool.CONTRACT, "action": tool.ACTION, "operation_id": tool.OPERATION,
         "controller": {"root": str(ROOT), "source_commit": "b"*40, "module_sha256": tool.digest(Path(tool.__file__).read_bytes())}, "sdk": {"root": str(ROOT), "source_commit": tool.BUSINESS},
         "registry_root": str(registry), "environment": "synthetic", "plan": reference(private/"plan.json"), "original_journal": reference(parent),
         "pointers": {"current": reference(app.store.pointer_path), "active": reference(app.store.active_selection_path), "owner": reference(env_root/"owner/current.json"), "host": reference(host)},
         "source_env": reference(source/".env"), "target_env": reference(target/".env"), "target_compose": reference(target/"docker-compose.yml"), "catalog": reference(catalog),
         "nine_baseline": reference(private/"nine.json"), "containers_baseline": reference(private/"containers-before.json"), "target_baseline": reference(private/"containers-target.json"),
         "materials": {"version": reference(target/"VERSION.json"), "manifest": reference(target/"MANIFEST-SHA256.txt"), "images": reference(target/"offline-images/MANIFEST.json"), "jar": reference(target/"extensions/extension.jar")},
         "disable_capture": {"intent": reference(capture/"intent.json"), "outcome": reference(capture/"outcome.json"), "stdout": reference(capture/"stdout.private"), "stderr": reference(capture/"stderr.private")},
         "service": {"intent_sha256": tool.digest(tool.canonical(context["service_action_intents"][0])), "receipt_sha256": tool.digest(tool.canonical(context["service_action_receipts"][0])), "env_sha256": tool.digest(tool.canonical(native._env()))}, "job_root": str(jobs)}
    f.approval = a
    f.original = parent.read_bytes()
    f.raw = lambda: tool.canonical(f.approval)
    f.execute = lambda: tool.run(f.approval, f.raw(), sdk, app, facts_factory, observer_factory)
    return f


def test_original_exit1_confirm_normal_sdk_tail_once_and_completed_reentry(fixture):
    f = fixture
    result = f.execute()
    assert result["status"] == "CONFIRMED_COMPLETE" and result["original_up_status"] == "UNKNOWN" and result["original_up_exit"] == 1
    assert json.loads(f.state_file.read_text())["enable"] == 1
    assert json.loads(f.state_file.read_text())["disable"] == 1  # fixture's original source drain only
    parent = json.loads(f.parent.read_text())
    assert parent["status"] == "COMPLETE" and parent["service_action_receipts"][0]["exit"] == 1
    assert parent["service_action_receipts"][0]["status"] == "UNKNOWN"
    assert f.app.store.current().revision == f.plan.target_revision
    owner = json.loads((f.app.registry_root/"owner/current.json").read_text())
    assert owner["source_commit"] == tool.BUSINESS and owner["operation_id"] == tool.OPERATION and owner["value"] is True
    state = f.parent.with_suffix("")/"fe013d-confirm-v1"
    assert (state/"original-unknown.json").read_bytes() == f.original
    assert json.loads((state/"state.json").read_text())["evidence"]["after"]["fields"]["retained_data_verified"] is False
    original_complete = f.parent.read_bytes(); control = f.state_file.read_bytes()
    assert f.execute() == result and f.parent.read_bytes() == original_complete and f.state_file.read_bytes() == control


@pytest.mark.parametrize("kind", ["target_id", "source", "root", "raw", "data", "nine", "activity", "pending", "unhealthy", "worker_env", "worker_oom", "gate", "approval_hash"])
def test_drift_before_first_write_is_zero_effect(fixture, kind):
    f = fixture
    if kind == "target_id":f.live[0]["Id"] = h("changed")
    if kind == "source":f.live[0]["Config"]["Labels"]["org.opencontainers.image.revision"] = "d"*40
    if kind == "root":f.live[0]["Config"]["Labels"]["com.docker.compose.project.working_dir"] = str(f.base/"other")
    if kind == "raw":
        receipt = json.loads(f.parent.read_text())["service_action_receipts"][0];write(Path(receipt["stderr_path"]), b"changed\n")
    if kind == "data":next(row for row in f.live if row["Config"]["Labels"].get("com.docker.compose.service") == "app-mysql")["Mounts"][0]["Name"] = "changed"
    if kind == "nine":f.nine[0]["status"] = "AVAILABLE"
    if kind == "activity":f.extra_activity = True
    if kind == "pending":write(f.app.engine.journal_dir/"22222222-2222-4222-8222-222222222222.json", {"operation_id": "22222222-2222-4222-8222-222222222222", "kind": "deploy", "status": "UNKNOWN", "plan": {}})
    if kind == "unhealthy":f.unhealthy = True
    if kind == "worker_env":next(row for row in f.live if row["Config"]["Labels"].get("com.docker.compose.service") == "proxmox-refresh-worker")["Config"]["Env"] = [tool.KEY+"=false"]
    if kind == "worker_oom":next(row for row in f.live if row["Config"]["Labels"].get("com.docker.compose.service") == "proxmox-refresh-worker")["State"]["OOMKilled"] = True
    if kind == "gate":write(f.gate, b"synthetic other control")
    if kind == "approval_hash":f.approval["target_env"]["sha256"] = "0"*64
    expected={"target_id":"TARGET_ID_CHANGED","source":"TARGET_SOURCE_CHANGED","root":"TARGET_ID_ROOT_OR_IMAGE_CHANGED","raw":"UP_RAW_OR_CALLER_INVALID","data":"RETAINED_DATA_CHANGED","nine":"NINE_BINDINGS_CHANGED","activity":"BUSINESS_ACTIVITY_PRESENT","pending":"OPERATION_IN_PROGRESS","unhealthy":"TARGET_AFTER_NOT_VERIFIED","worker_env":"LEGACY_OBJECT_CONFIG_INVALID","worker_oom":"CONTROL_WORKER_SCOPE_INVALID","gate":"CONTROL_GATE_PRESENT","approval_hash":"FILE_HASH_MISMATCH"}
    with pytest.raises((tool.Refusal, f.sdk.core.ReleaseError)) as error:
        f.execute()
    assert error.value.code==expected[kind]
    assert f.parent.read_bytes() == f.original
    assert json.loads(f.state_file.read_text())["enable"] == 0
    assert not (f.parent.with_suffix("")/"fe013d-confirm-v1").exists()


def test_lost_enable_return_adopts_real_captured_outcome_never_reissues(fixture):
    f = fixture;f.lose_return = True
    with pytest.raises(RuntimeError, match="lost return"):
        f.execute()
    assert json.loads(f.state_file.read_text())["enable"] == 1
    assert f.execute()["status"] == "CONFIRMED_COMPLETE"
    assert json.loads(f.state_file.read_text())["enable"] == 1


def test_unknown_enable_cannot_be_reissued_even_if_now_enabled(fixture):
    f = fixture
    state=json.loads(f.state_file.read_text());state["unknown"]=True;write(f.state_file,state)
    for _ in range(2):
        with pytest.raises(tool.Refusal, match="ENABLE_UNKNOWN_CONFIRM_ONLY"):
            f.execute()
    assert json.loads(f.state_file.read_text())["enable"] == 1
    assert f.app.store.current().revision == f.plan.base_revision


def interrupt_current_cas(f):
    armed={"value":True}
    def writer(path,data,**kwargs):
        if Path(path)==f.app.store.pointer_path and armed["value"]:
            armed["value"]=False
            raise f.sdk.core.ReleaseError("SYNTHETIC_METADATA_IO_FAILURE")
        return f.sdk.core.atomic_write(path,data,**kwargs)
    # Public CurrentConfigStore I/O seam; no SDK method/global replacement.
    store=f.sdk.config.CurrentConfigStore(f.app.store.root,environment="synthetic",writer=writer)
    f.app.store=store;f.app.engine.revision_store=store;f.app.engine.active_store=store
    with pytest.raises(tool.Refusal,match="CURRENT_METADATA_PENDING"):
        f.execute()
    assert json.loads(f.state_file.read_text())["enable"]==1
    assert json.loads(f.parent.read_text())["effect_completed"] is True
    assert (f.app.registry_root/'owner'/('owned-'+tool.OPERATION+'.json')).is_file()


def test_metadata_failure_resumes_only_same_sdk_cas_tail(fixture):
    f=fixture
    interrupt_current_cas(f)
    assert f.execute()["status"]=="CONFIRMED_COMPLETE"
    assert json.loads(f.state_file.read_text())["enable"]==1


@pytest.mark.parametrize('drift',['trusted','raw_hex','version_root','key','value','owned'])
def test_metadata_owner_drift_is_rejected_without_progress(fixture,drift):
    f=fixture
    interrupt_current_cas(f)
    owner=f.app.registry_root/'owner/current.json'
    owned=f.app.registry_root/'owner'/('owned-'+tool.OPERATION+'.json')
    changed=owned if drift=='owned' else owner
    payload=json.loads(changed.read_text())
    if drift=='trusted' or drift=='owned':payload['trusted']=False
    elif drift in {'raw_hex','version_root'}:payload.pop(drift)
    elif drift=='key':payload['key']='UNRELATED_CONTROLLED_FIELD'
    elif drift=='value':payload['value']=1  # int is not the strict SDK bool
    write(changed,payload)
    state=f.parent.with_suffix('')/'fe013d-confirm-v1/state.json'
    before={path:path.read_bytes() for path in (f.parent,f.app.store.pointer_path,state,owner,owned)}
    receipts=json.loads(f.parent.read_text())['service_action_receipts']
    raw_before={Path(row[key]):Path(row[key]).read_bytes() for row in receipts for key in ('stdout_path','stderr_path')}
    expected='OWNER_OWNED_PAYLOAD_MISMATCH' if drift=='owned' else 'OWNER_CURRENT_DRIFT'
    with pytest.raises(tool.Refusal,match=expected):f.execute()
    assert all(path.read_bytes()==raw for path,raw in before.items())
    assert all(path.read_bytes()==raw for path,raw in raw_before.items())
    assert json.loads(f.state_file.read_text())['enable']==1
    assert f.app.store.current().revision==f.plan.base_revision
    assert json.loads(f.parent.read_text())['service_action_receipts']==receipts
    assert receipts[0]['status']=='UNKNOWN' and receipts[0]['exit']==1
    assert (state.parent/'original-unknown.json').read_bytes()==f.original


def test_existing_bad_owned_witness_rejected_before_first_parent_write(fixture):
    f=fixture
    owned=f.app.registry_root/'owner'/('owned-'+tool.OPERATION+'.json')
    write(owned,{'trusted':True})
    with pytest.raises(tool.Refusal,match='OWNER_OWNED_PAYLOAD_MISMATCH'):f.execute()
    assert f.parent.read_bytes()==f.original
    assert not (f.parent.with_suffix('')/'fe013d-confirm-v1').exists()
    assert json.loads(f.state_file.read_text())['enable']==0


def test_sdk_owned_before_current_partial_order_remains_resumable(fixture):
    f=fixture
    owner=f.app.registry_root/'owner/current.json';base_owner=owner.read_bytes()
    interrupt_current_cas(f)
    owned=f.app.registry_root/'owner'/('owned-'+tool.OPERATION+'.json');sdk_owned=owned.read_bytes()
    # Model the SDK's earlier owned -> current boundary, using its actual
    # generated owned bytes. No SDK method or publisher is replaced.
    write(owner,base_owner)
    effects=f.parent.with_suffix('')/'effects.json';effects.unlink()
    j=json.loads(f.parent.read_text())
    j.update(effect_completed=False,effect_receipt=None,status='FINALIZATION_PENDING',phase='FINALIZATION_PENDING',detail='EFFECT_COMPLETION_UNKNOWN')
    with f.app.engine._operation_lock():f.app.engine._write_journal(j)
    assert f.execute()['status']=='CONFIRMED_COMPLETE'
    assert owned.read_bytes()==sdk_owned and owner.read_bytes()==sdk_owned
    assert json.loads(f.state_file.read_text())['enable']==1


def test_completed_effects_cannot_keep_or_restore_base_owner(fixture):
    f=fixture
    owner=f.app.registry_root/'owner/current.json';base_owner=owner.read_bytes()
    interrupt_current_cas(f)
    write(owner,base_owner)
    before=f.parent.read_bytes()
    with pytest.raises(tool.Refusal,match='OWNER_CURRENT_DRIFT'):f.execute()
    assert f.parent.read_bytes()==before and json.loads(f.state_file.read_text())['enable']==1


def test_enable_already_issued_outside_own_ledger_refuses(fixture):
    f=fixture;capture=f.parent.with_suffix("")/"native-control-captures"/"33333333-3333-4333-8333-333333333333"
    write(capture/"intent.json",{"action":"enable"})
    with pytest.raises(tool.Refusal,match="ENABLE_ALREADY_ISSUED"):f.execute()
    assert f.parent.read_bytes()==f.original and json.loads(f.state_file.read_text())["enable"]==0


def test_approval_private_mode_extra_and_partial_rejected(fixture):
    f=fixture;path=f.private/"approval.json"
    write(path,f.approval,0o644)
    with pytest.raises(tool.Refusal):tool.approval_file(path)
    write(path,{**f.approval,"arbitrary_command":"false"})
    with pytest.raises(tool.Refusal):tool.approval_file(path)
    value=dict(f.approval);value.pop("service");write(path,value)
    with pytest.raises(tool.Refusal):tool.approval_file(path)


def test_parent_not_rewritten_for_live_original_caller(fixture):
    f=fixture;j=json.loads(f.parent.read_text());caller=tool.current_caller()
    j["service_action_intents"][0].update(caller);j["service_action_receipts"][0].update(caller)
    write(f.parent,j);f.original=f.parent.read_bytes();f.approval["original_journal"]=reference(f.parent)
    f.approval["service"]["intent_sha256"]=tool.digest(tool.canonical(j["service_action_intents"][0]));f.approval["service"]["receipt_sha256"]=tool.digest(tool.canonical(j["service_action_receipts"][0]))
    with pytest.raises(tool.Refusal,match="ORIGINAL_UP_NOT_KNOWN_ENDED"):f.execute()
    assert f.parent.read_bytes()==f.original and json.loads(f.state_file.read_text())["enable"]==0


def test_actual_sdk_high_lock_is_held_at_fresh_external_reads(fixture):
    f=fixture;original=f.facts_factory
    def facts(sdk,app,native,plan):
        app.engine._assert_operation_lock()
        return original(sdk,app,native,plan)
    assert tool.run(f.approval,f.raw(),f.sdk,f.app,facts,f.observer_factory)["status"]=="CONFIRMED_COMPLETE"


def test_controller_and_frozen_sdk_git_identity_are_verified(fixture):
    f=fixture
    controller={**f.approval['controller'],'source_commit':subprocess.check_output(['/usr/bin/git','-C',str(ROOT),'rev-parse','HEAD'],text=True).strip()}
    assert tool.verify_code(controller,f.approval['sdk'])==ROOT
    with pytest.raises(tool.Refusal):tool.verify_code({**controller,'module_sha256':'0'*64},f.approval['sdk'])
    with pytest.raises(tool.Refusal):tool.verify_code(controller,{**f.approval['sdk'],'source_commit':'d'*40})


def test_unknown_enable_reentry_does_not_touch_original_up_records(fixture):
    f=fixture
    state=json.loads(f.state_file.read_text());state['unknown']=True;write(f.state_file,state)
    with pytest.raises(tool.Refusal):f.execute()
    before=json.loads(f.parent.read_text())['service_action_receipts']
    with pytest.raises(tool.Refusal):f.execute()
    assert json.loads(f.parent.read_text())['service_action_receipts']==before
    assert (f.parent.with_suffix('')/'fe013d-confirm-v1/original-unknown.json').read_bytes()==f.original


@pytest.mark.parametrize('mode',['symlink','hardlink','extra'])
def test_approval_link_and_nested_extra_shape_rejected(fixture,mode):
    f=fixture;path=f.private/'approval.json';write(path,f.approval)
    if mode=='symlink':
        alias=f.private/'approval-alias.json';alias.symlink_to(path);path=alias
    elif mode=='hardlink':os.link(path,f.private/'approval-link.json')
    else:write(path,{**f.approval,'sdk':{**f.approval['sdk'],'module':'arbitrary'}})
    with pytest.raises(tool.Refusal):tool.approval_file(path)
    assert f.parent.read_bytes()==f.original
