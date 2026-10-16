"""Finite journal/control protocol tests. Real H/MySQL lives in the isolated suite."""

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
from runtime_release.core import atomic_write, canonical_bytes, sha256, ReleaseError
from runtime_release.config import parse_env
from runtime_release.operations import (
    OperationEngine,
    OperationPlan,
    SubprocessActionAdapter,
)
from runtime_release.owner import ActionOutcome
from runtime_release.schema_transition import SchemaTransition
from runtime_release.schema_native import DATA, NativeSchemaTransition, SOURCE_HEAD, TARGET_HEAD

pytestmark = pytest.mark.skipif(
    os.name != "posix", reason="Native fd joining and durable journals require Linux"
)


CONTROL = """import json,sys,os,re,ast,copy,hashlib
from pathlib import Path
state_path,root,action=sys.argv[1:4]
p=Path(state_path);s=json.loads(p.read_text());env=Path(root)/'.env'
if action in ('enable','disable'):
 from runtime_release.locks import verify_parent_join
 fd=int(sys.argv[sys.argv.index('--parent-fd')+1]);journal=Path(sys.argv[sys.argv.index('--parent-journal')+1])
 payload=json.loads(journal.read_text())
 verify_parent_join(fd,lock_path=payload['high_lock_path'],journal_path=journal,operation_id=payload['operation_id'])
 raw=(p.parent/'a60-control.sh').read_bytes()
 assert hashlib.sha256(raw).hexdigest()=='4942aab5a4bbb66fda6666929ad37563732c6a65012ab7e1f80cd5b5aeb7ed82'
 bodies=re.findall(r"<<'PY'\\n(.*?)\\nPY",raw.decode(),re.S)
 tree=ast.parse(next(x for x in bodies if 'parent_journal_path.name' in x))
 guard=next(x for x in ast.walk(tree) if isinstance(x,ast.If) and ast.unparse(x.test)=="kind in {'config', 'deploy'}")
 scope={'kind':payload['kind'],'action':action,'payload':payload,'root':Path(root),'re':re,'os':os}
 exec(compile(ast.fix_missing_locations(ast.Module(body=[copy.deepcopy(guard)],type_ignores=[])),'a60-original-parent-guard','exec'),scope)
 assert (Path(root)/'SOURCE-COMMIT.txt').read_text().strip()==scope['source']
 s['control_calls'].append(action);s['enabled']=action=='enable';s['worker']='RUNNING' if s['enabled'] else 'STOPPED'
 if action=='enable':
  lines=env.read_text().splitlines();env.write_text('\\n'.join(x for x in lines if not x.startswith('APP_PROXMOX_BACKGROUND_REFRESH_ENABLED='))+'\\nAPP_PROXMOX_BACKGROUND_REFRESH_ENABLED=true\\n')
 p.write_text(json.dumps(s))
 print('RESULT: PASS');print('CODE: '+('ENABLE_CONFIRMED' if s['enabled'] else 'DISABLE_DRAIN_CONFIRMED'))
 print('FENCE_STATE: '+('CONFIRMED_TRUE' if s['enabled'] else 'CONFIRMED_FALSE'))
elif action=='observation':
 enabled=any(x=='APP_PROXMOX_BACKGROUND_REFRESH_ENABLED=true' for x in env.read_text().splitlines())
 print('RESULT: PASS');print('CODE: OBSERVATION_OK')
 print('OBSERVATION: '+json.dumps({'env_enabled':enabled,'db_enabled':s['enabled'],'admission':s['enabled'],'inflight':False,'worker_state':s['worker']}))
else:raise SystemExit(2)
"""


def data_rows():
    """Complete native inspect facts for the four isolated data services."""
    return {
        role: {
            "Id": f"{index + 1:064x}", "Image": "sha256:" + f"{index + 11:064x}",
            "Mounts": [{"Type": "volume", "Source": "/synthetic/" + role,
                        "Destination": "/data", "RW": True, "Name": role + "-data"}],
            "NetworkSettings": {"Networks": {"synthetic-data": {"NetworkID": "9" * 64}}},
            "Config": {"Entrypoint": ["/entrypoint"], "Cmd": ["daemon"]},
            "State": {"Running": True, "Pid": 100 + index,
                      "StartedAt": "2026-10-16T00:00:00.000000001Z"}, "RestartCount": 0,
        } for index, role in enumerate(DATA)
    }


class NativeHarness:
    def __init__(self, plan, directory):
        self.plan = plan
        self.spec = plan.metadata["schema_transition"]
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)
        self.state = directory.parents[2] / "state.json"

    def data(self):
        return json.loads(self.state.read_text())

    def write(self, data):
        self.state.write_text(json.dumps(data))

    def service(self, role):
        if role in DATA:
            row = data_rows()[role]
            if self.data().get("data_identity_drift") and role == "app-mysql":
                row["Id"] = "f" * 64
            return row
        return {"role": role}

    def identity(self, row):
        return NativeSchemaTransition.identity(row)

    def schema(self):
        return {"head": self.data()["head"]}

    def snapshot(self):
        return {
            "schema": {"head": SOURCE_HEAD},
            "writers": {"api": "source-api"},
            "data_objects": {role: NativeSchemaTransition.identity(row) for role, row in data_rows().items()},
            "data_lifetimes": {role: NativeSchemaTransition._stop_state(row) for role, row in data_rows().items()},
            "data": "original-eight",
        }

    def stop_writers(self, baseline, *, parent_lock=None):
        d = self.data()
        d["stops"] += 1
        d["stopped"] = True
        self.write(d)
        return self.confirm_stopped(baseline)

    def confirm_stopped(self, baseline):
        assert self.data()["stopped"]
        return {"writers_stopped": True}

    def backup(self):
        if self.data().get("fail_backup"):
            raise ReleaseError("SCHEMA_BACKUP_INCOMPLETE")
        d = self.data()
        d["backups"] += 1
        self.write(d)
        atomic_write(
            self.directory / "backup-result.json",
            canonical_bytes({"sha256": "c" * 64}),
            replace=False,
        )
        return self.read_backup()

    def read_backup(self):
        return json.loads((self.directory / "backup-result.json").read_text())

    def issue_migration(self):
        d = self.data()
        d["ddl"] += 1
        d["head"] = TARGET_HEAD
        self.write(d)
        atomic_write(
            self.directory / "native-proof.json",
            canonical_bytes({"exit": 0, "head": TARGET_HEAD}),
            replace=False,
        )
        if d.get("interrupt_after_ddl"):
            raise OSError("synthetic interruption")
        return self.confirm_migration()

    def confirm_migration(self):
        if (
            not (self.directory / "native-proof.json").exists()
            or self.data()["head"] != TARGET_HEAD
        ):
            raise ReleaseError("SCHEMA_MIGRATION_PROOF_UNAVAILABLE")
        return {"exit": 0, "head": TARGET_HEAD}

    def migration_object(self):
        return {"exists": True} if self.data()["ddl"] else None

    def restore_source_writers(self, baseline):
        d = self.data()
        d["up"] = True
        d["stopped"] = False
        self.write(d)
        return {"source_restored": True}

    def confirm_source_writers(self, baseline):
        assert self.data()["stopped"] is False
        return {"source_restored": True}

    def assert_data(self, baseline):
        assert baseline["data"] == "original-eight"

    def assert_objects(self, baseline):
        NativeSchemaTransition.assert_objects(self, baseline)

    _stop_state = staticmethod(NativeSchemaTransition._stop_state)

    def confirm_target_roles(self, admission_before):
        if self.data().get("target_scope_wrong") or not self.data()["up"]:
            raise ReleaseError("SCHEMA_TARGET_ROLE_UNCONFIRMED")
        return {"target_roles_verified": True}

    def stage_off_worker(self):
        return self.confirm_off_worker()

    def confirm_off_worker(self):
        from runtime_release.schema_native import NativeSchemaTransition

        real = NativeSchemaTransition.__new__(NativeSchemaTransition)
        real.plan, real.spec = self.plan, self.spec
        capability = parse_env((Path(self.plan.version_root) / ".env").read_text())[
            "APP_PROXMOX_BACKGROUND_REFRESH_ENABLED"
        ]
        real.service = lambda role: {
            "Id": "c" * 64,
            "Image": self.spec["target"]["image_id"],
            "Config": {
                "Env": ["APP_PROXMOX_BACKGROUND_REFRESH_ENABLED=" + capability],
                "Labels": {
                    "org.opencontainers.image.revision": self.plan.source_commit,
                    "com.docker.compose.project.working_dir": self.plan.version_root,
                },
            },
            "State": {
                "Running": False,
                "Status": "created",
                "Pid": 0,
                "OOMKilled": False,
                "StartedAt": "0001-01-01T00:00:00Z",
            },
            "RestartCount": 0,
        }
        real.sql = lambda query: (
            b"0\t1\t1" if not self.data()["enabled"] else b"1\t1\t1"
        )
        return real.confirm_off_worker()


class ControlProcessAdapter(SubprocessActionAdapter):
    def __init__(self, root, state, script, head):
        super().__init__(root=root, project="synthetic", control_script=script)
        self.state = state
        self.script = script
        self.head = head
        self.validations = []

    def _control_argv(self, action, reason):
        return [
            sys.executable,
            str(self.script),
            str(self.state),
            str(self.root),
            action,
        ]

    def validate_deployment(self, plan, phase):
        d = json.loads(self.state.read_text())
        self.validations.append((phase, d["head"]))
        if d["head"] != self.head:
            return ActionOutcome("FAIL", "HEAD_MISMATCH")
        if phase == "after" and not d["up"]:
            return ActionOutcome("FAIL", "NOT_UP")
        return ActionOutcome(
            "PASS",
            "VERIFIED",
            fields={
                k: True
                for k in [
                    "source_verified",
                    "images_verified",
                    "schema_verified",
                    "dependencies_verified",
                    "healthy",
                ]
            },
        )

    def up(self, services, *, root, project):
        d = json.loads(self.state.read_text())
        d["ups"] += 1
        d["up"] = True
        if d["enabled"] is False and "proxmox-refresh-worker" in services:
            d["worker"] = "RUNNING"
        self.state.write_text(json.dumps(d))
        return ActionOutcome("PASS", "SERVICES_APPLIED")


@pytest.fixture
def transition_case(tmp_path, monkeypatch):
    source = tmp_path / "old"
    target = tmp_path / "new"
    source.mkdir()
    target.mkdir()
    for root in (source, target):
        (root / "scripts").mkdir()
        (root / "scripts/fe012-21-contract-preflight.sh").write_text(
            "fixed fixture entrypoint\n"
        )
        (root / ".env").write_text(
            "COMPOSE_PROJECT_NAME=synthetic\nAPP_PROXMOX_BACKGROUND_REFRESH_ENABLED=true\n"
        )
        (root / "docker-compose.yml").write_text("services: {}\n")
        (root / ".env").chmod(0o600)
        (root / "docker-compose.yml").chmod(0o600)
        (root / "SOURCE-COMMIT.txt").write_text(
            ("a" if root == source else "b") * 40 + "\n"
        )
    journal = tmp_path / "journal"
    journal.mkdir()
    state = tmp_path / "state.json"
    state.write_text(
        json.dumps(
            {
                "head": SOURCE_HEAD,
                "enabled": True,
                "worker": "RUNNING",
                "stopped": False,
                "up": False,
                "ddl": 0,
                "backups": 0,
                "stops": 0,
                "ups": 0,
                "control_calls": [],
            }
        )
    )
    script = tmp_path / "control.py"
    script.write_text(
        "import sys\nsys.path.insert(0,"
        + repr(str(Path(__file__).parents[1]))
        + ")\n"
        + CONTROL
    )
    import subprocess

    original = os.environ.get("C2_A60_CONTROL_SCRIPT_PATH")
    raw = (
        Path(original).read_bytes()
        if original
        else subprocess.check_output(
            [
                "git",
                "show",
                "a60e446f5d46bad32cf2c326b1da2c3d42fab8c6:deploy/p2-003/scripts/proxmox-refresh-control.sh",
            ],
            cwd=Path(__file__).parents[2],
        )
    )
    assert (
        sha256(raw)
        == "4942aab5a4bbb66fda6666929ad37563732c6a65012ab7e1f80cd5b5aeb7ed82"
    )
    (tmp_path / "a60-control.sh").write_bytes(raw)
    old = ControlProcessAdapter(source, state, script, SOURCE_HEAD)
    new = ControlProcessAdapter(target, state, script, TARGET_HEAD)
    engine = OperationEngine(
        root=target,
        environment="synthetic",
        project="synthetic",
        adapter=old,
        journal_dir=journal,
        high_lock_path=tmp_path / "high.lock",
        control_lock_path=tmp_path / "control.lock",
        source_adapter_factory=lambda _: old,
        target_adapter_factory=lambda _: new,
    )
    source_spec = {
        "root": str(source),
        "source_commit": "a" * 40,
        "head": SOURCE_HEAD,
        "image_id": "sha256:" + "a" * 64,
    }
    target_spec = {
        "root": str(target),
        "source_commit": "b" * 40,
        "head": TARGET_HEAD,
        "image_id": "sha256:" + "b" * 64,
    }
    for data, root in [(source_spec, source), (target_spec, target)]:
        for key, name in [
            ("h_sha256", "scripts/fe012-21-contract-preflight.sh"),
            ("env_sha256", ".env"),
            ("compose_sha256", "docker-compose.yml"),
        ]:
            data[key] = sha256((root / name).read_bytes())
        values = parse_env((root / ".env").read_text())
        values.pop("APP_PROXMOX_BACKGROUND_REFRESH_ENABLED")
        data["semantic_env_sha256"] = sha256(canonical_bytes(values))
    op = str(uuid4())
    spec = {
        "version": 1,
        "source": source_spec,
        "target": target_spec,
        "database": NativeSchemaTransition.identity(data_rows()["app-mysql"]),
        "migration_container": "remoteops-c2-migrate-" + op,
    }
    plan = OperationPlan(
        op,
        "deploy",
        "synthetic",
        "synthetic",
        "target",
        base_revision="base",
        version_root=str(target),
        source_commit="b" * 40,
        services=("api", "sync-worker", "revoke-worker", "proxmox-refresh-worker"),
        need_drain=("pve",),
        metadata={
            "profile": "ordinary",
            "previous_version_root": str(source),
            "previous_source_commit": "a" * 40,
            "schema_transition": spec,
        },
    )
    context = engine._initial_context(plan)
    monkeypatch.setattr(
        "runtime_release.schema_transition.material_schema",
        lambda root: (
            SimpleNamespace(layout=SimpleNamespace(source_commit="b" * 40)),
            {"backend": {"heads": [TARGET_HEAD]}},
        ),
    )

    def execute(restore_source=False):
        with engine._operation_lock() as high:
            return SchemaTransition(engine, NativeHarness).run(
                context, high, restore_source=restore_source
            )

    return SimpleNamespace(
        engine=engine,
        context=context,
        state=state,
        execute=execute,
        native_path=journal / op / "schema-transition",
        old=old,
        new=new,
    )


def test_transition_source_before_target_after_native_proof_and_no_effect_replay(
    transition_case,
):
    c = transition_case
    c.execute()
    assert c.context.get("schema_phase") == "COMMITTED", c.context.get("detail")
    state = json.loads(c.state.read_text())
    assert (
        state["head"] == TARGET_HEAD
        and state["ddl"] == state["stops"] == state["backups"] == state["ups"] == 1
    )
    assert state["control_calls"] == ["disable", "enable"]
    assert c.old.validations == [("before", SOURCE_HEAD)]
    assert all(head == TARGET_HEAD for _, head in c.new.validations)
    c.execute()
    assert json.loads(c.state.read_text()) == state


def test_actual_legacy_receipt_consumes_through_target_on_and_cas(
    transition_case, monkeypatch,
):
    """Real isolated producer receipts enter the functional control/CAS seam.

    The control adapter is explicitly synthetic. This checks consumer
    compatibility with the actual 137 receipt, not company enable acceptance.
    """
    import hashlib

    from runtime_release.core import read_private_json
    from runtime_release.schema_native import NativeSchemaTransition

    fixture = os.environ.get("C2_ACTUAL_STOP_CHAIN_PATH")
    if not fixture:
        pytest.skip("requires separately executed actual a60 stop/backup/DDL evidence")
    binding = read_private_json(Path(fixture))
    actual_plan = OperationPlan.from_value(binding["plan"])
    directory = Path(binding["directory"])
    actual = NativeSchemaTransition(actual_plan, directory)
    intent = read_private_json(directory / "writer-stop-intent.json")
    stopped = read_private_json(directory / "writer-quiescence-result.json")
    assert stopped["operation_id"] == intent["operation_id"] == actual_plan.operation_id
    assert intent["plan_sha256"] == sha256(canonical_bytes(actual_plan.as_dict()))
    assert stopped["intent_sha256"] == sha256(canonical_bytes(intent))
    assert stopped["legacy_non_graceful_roles"] == ["sync-worker", "revoke-worker"]
    for role in stopped["legacy_non_graceful_roles"]:
        proof = read_private_json(directory / ("stop-" + role + "-result.json"))
        assert proof["exit_code"] == 137 and proof["oom"] is False
        assert proof["native_exit"] == 0 and proof["force_proof"]
    backup = actual.read_backup()
    assert hashlib.sha256(Path(backup["path"]).read_bytes()).hexdigest() == backup["sha256"]
    migration = actual.confirm_migration()
    assert migration["native_exit"] == 0 and migration["schema"]["head"] == TARGET_HEAD
    actual.assert_data(binding["baseline"])
    original_stop = NativeHarness.stop_writers
    original_migrate = NativeHarness.issue_migration

    def stop(self, baseline, *, parent_lock=None):
        original_stop(self, baseline, parent_lock=parent_lock)
        return stopped

    def migrated(self):
        original_migrate(self)
        return migration

    def backed_up(self):
        atomic_write(self.directory / "backup-result.json", canonical_bytes(backup))
        return backup

    monkeypatch.setattr(NativeHarness, "stop_writers", stop)
    monkeypatch.setattr(NativeHarness, "backup", backed_up)
    monkeypatch.setattr(NativeHarness, "issue_migration", migrated)
    c = transition_case
    from runtime_release.config import CurrentConfigStore
    from test_runtime_release_config import revision

    store = CurrentConfigStore(c.state.parent / "consumer-config", environment="synthetic")
    store.bootstrap(revision("base"))
    store._write_immutable_revision(revision("target", APP_LOG_LEVEL="DEBUG"))
    c.engine.active_store = c.engine.revision_store = store
    c.execute()
    assert c.context.get("schema_phase") == "COMMITTED", c.context.get("detail")
    effects = c.context["schema_effects"]
    assert effects["stop-writers"]["receipt"] == stopped
    assert effects["backup"]["receipt"] == backup
    assert effects["migration"]["receipt"] == migration
    state = json.loads(c.state.read_text())
    assert state["control_calls"] == ["disable", "enable"] and state["enabled"] is True
    assert state["ups"] == 1 and c.context["active_published"] is True
    assert store.read_current().revision == "target"
    assert store.read_active_selection()["operation_id"] == c.context["operation_id"]
    c.execute()
    assert json.loads(c.state.read_text()) == state


def test_ddl_success_caller_interruption_is_confirmed_without_reissue(transition_case):
    c = transition_case
    state = json.loads(c.state.read_text())
    state["interrupt_after_ddl"] = True
    c.state.write_text(json.dumps(state))
    c.execute()
    assert c.context["status"] == "UNKNOWN"
    assert json.loads(c.state.read_text())["ddl"] == 1
    c.execute()
    assert c.context["schema_phase"] == "COMMITTED"
    assert json.loads(c.state.read_text())["ddl"] == 1


def _interrupt_after_actual_up(c, monkeypatch, *, confirmed=False):
    if confirmed:
        original = SchemaTransition.save
        def save(self, context, phase=None):
            if phase == "TARGET_VALIDATED":
                raise OSError("lost phase write after confirmed up")
            return original(self, context, phase)
        monkeypatch.setattr(SchemaTransition, "save", save)
    else:
        original = c.new.validate_deployment
        def validate(plan, phase):
            if phase == "after":
                return ActionOutcome("UNKNOWN", "SYNTHETIC_INITIAL_AFTER_UNKNOWN")
            return original(plan, phase)
        monkeypatch.setattr(c.new, "validate_deployment", validate)
    c.execute()
    assert c.context["status"] == "UNKNOWN"
    assert c.context["schema_phase"] == "MIGRATION_CONFIRMED"
    assert c.context["schema_effects"]["target-up"]["state"] == ("CONFIRMED" if confirmed else "ISSUED")
    return original


@pytest.mark.parametrize("change", [
    "none", "actual_started", "actual_restart", "missing_all", "missing_one",
    "invalid_mapping", "invalid_item", "missing_field", "invalid_started",
    "invalid_pid", "invalid_restart", "invalid_command", "invalid_mount",
    "invalid_network", "unbound_identity", "extra_role",
])
def test_fc1_issued_basis_consumes_complete_native_lifetimes(
    transition_case, monkeypatch, change,
):
    c = transition_case
    with monkeypatch.context() as patch:
        _interrupt_after_actual_up(c, patch)
    before = json.loads(c.state.read_text())
    baseline = c.context["schema_data_baseline"]
    rows = data_rows()
    original_cid = rows["app-mysql"]["Id"]
    item = baseline["data_lifetimes"]["app-mysql"]
    if change == "actual_started":
        rows["app-mysql"]["State"]["StartedAt"] = "2026-10-16T00:01:00Z"
    if change == "actual_restart":
        rows["app-mysql"]["RestartCount"] = 1
    if change == "missing_all":
        baseline.pop("data_lifetimes")
    if change == "missing_one":
        baseline["data_lifetimes"].pop("app-mysql")
    if change == "invalid_mapping":
        baseline["data_lifetimes"] = []
    if change == "invalid_item":
        baseline["data_lifetimes"]["app-mysql"] = None
    if change == "missing_field":
        item.pop("restart_count")
    if change == "invalid_started":
        item["started_at"] = "2026-99-16T00:00:00Z"
    if change == "invalid_pid":
        item["pid"] = True
    if change == "invalid_restart":
        item["restart_count"] = -1
    if change == "invalid_command":
        item["cmd"] = "daemon"
    if change == "invalid_mount":
        item["identity"]["mounts"] = ["invalid"]
    if change == "invalid_network":
        item["identity"]["networks"] = {"synthetic-data": None}
    if change == "unbound_identity":
        item["identity"]["id"] = "e" * 64
    if change == "extra_role":
        baseline["data_lifetimes"]["foreign"] = item
    actual = NativeSchemaTransition.__new__(NativeSchemaTransition)
    reads = []
    def service(role):
        reads.append(role)
        return rows[role]
    actual.service = service
    actual.read_backup = lambda: json.loads((c.native_path / "backup-result.json").read_text())
    actual.confirm_migration = lambda: {"exit": 0, "head": TARGET_HEAD}
    actual.runner = lambda *a, **k: pytest.fail("no native action in FC1 evidence consumer")
    if change == "none":
        SchemaTransition(c.engine).issued_target_basis(c.context, actual, c.engine._context_plan(c.context))
        assert set(reads) == set(DATA)
    else:
        code = "SCHEMA_DATA_RESTARTED_OR_CHANGED" if change.startswith("actual_") else "SCHEMA_TARGET_UP_PRIOR_PROOF_INVALID"
        with pytest.raises(ReleaseError, match=code):
            SchemaTransition(c.engine).issued_target_basis(c.context, actual, c.engine._context_plan(c.context))
        if not change.startswith("actual_"):
            assert reads == []
    assert rows["app-mysql"]["Id"] == original_cid
    assert json.loads(c.state.read_text()) == before


@pytest.mark.parametrize("confirmed", [False, True])
def test_issued_up_confirms_target_without_old_stop_digest_or_effect_replay(
    transition_case, monkeypatch, confirmed,
):
    c = transition_case
    with monkeypatch.context() as patch:
        _interrupt_after_actual_up(c, patch, confirmed=confirmed)
    before = json.loads(c.state.read_text())
    # Real target startup may replace source CIDs and legitimately write data.
    before["stopped"] = False
    before["legitimate_target_write"] = True
    c.state.write_text(json.dumps(before))
    monkeypatch.setattr(NativeHarness, "confirm_stopped", lambda *a: pytest.fail("old source scope must not be rechecked"))
    monkeypatch.setattr(NativeHarness, "assert_data", lambda *a: pytest.fail("pre-up whole-data digest must not be rerun"))
    calls = []
    original = c.new.validate_deployment
    def validate(plan, phase):
        calls.append(phase)
        return original(plan, phase)
    monkeypatch.setattr(c.new, "validate_deployment", validate)
    c.execute()
    assert c.context.get("schema_phase") == "COMMITTED", c.context.get("detail")
    after = json.loads(c.state.read_text())
    assert {k: after[k] for k in ("ups", "stops", "ddl")} == {k: before[k] for k in ("ups", "stops", "ddl")}
    assert calls and all(x == "after" for x in calls)
    assert after["enabled"] is True and after["legitimate_target_write"] is True


@pytest.mark.parametrize("failure", ["missing_migration", "up_intent", "migration_intent", "missing_baseline", "data_identity", "old_target", "wrong_target_config"])
def test_issued_up_prior_proof_or_partial_target_rejects_without_replay(
    transition_case, monkeypatch, failure,
):
    c = transition_case
    with monkeypatch.context() as patch:
        _interrupt_after_actual_up(c, patch)
    before = json.loads(c.state.read_text())
    if failure == "missing_migration":
        (c.native_path / "native-proof.json").unlink()
    if failure == "up_intent":
        c.context["schema_effects"]["target-up"]["intent"]["services"] = ["foreign"]
    if failure == "migration_intent":
        c.context["schema_effects"]["migration"]["intent"]["container_name"] = "foreign"
    if failure == "missing_baseline":
        c.context.pop("schema_data_baseline")
    if failure == "data_identity":
        before["data_identity_drift"] = True
    if failure == "old_target":
        before["up"] = False
    if failure == "wrong_target_config":
        before["target_scope_wrong"] = True
    c.state.write_text(json.dumps(before))
    monkeypatch.setattr(NativeHarness, "confirm_stopped", lambda *a: pytest.fail("must not restop/recheck old writers"))
    monkeypatch.setattr(NativeHarness, "assert_data", lambda *a: pytest.fail("must not resample pre-up data"))
    c.execute()
    assert c.context["status"] == "UNKNOWN"
    after = json.loads(c.state.read_text())
    assert {k: after[k] for k in ("ups", "stops", "ddl")} == {k: before[k] for k in ("ups", "stops", "ddl")}
    assert after["enabled"] is False and after["control_calls"] == ["disable"]


def test_unissued_up_retains_full_original_stop_and_data_gates(transition_case, monkeypatch):
    c = transition_case
    with monkeypatch.context() as patch:
        _interrupt_after_actual_up(c, patch)
    c.context["schema_effects"].pop("target-up")
    state = json.loads(c.state.read_text())
    state["up"] = False
    c.state.write_text(json.dumps(state))
    seen = []
    original_stop = NativeHarness.confirm_stopped
    def stopped(self, baseline):
        seen.append("stop")
        return original_stop(self, baseline)
    def data(self, baseline):
        seen.append("data")
        raise ReleaseError("SYNTHETIC_PRE_UP_DATA_CHANGED")
    monkeypatch.setattr(NativeHarness, "confirm_stopped", stopped)
    monkeypatch.setattr(NativeHarness, "assert_data", data)
    c.execute()
    assert c.context["status"] == "UNKNOWN" and seen == ["stop", "data"]
    assert json.loads(c.state.read_text())["ups"] == state["ups"]


def test_head25_without_original_native_proof_stays_unknown(transition_case):
    c = transition_case
    state = json.loads(c.state.read_text())
    state["interrupt_after_ddl"] = True
    c.state.write_text(json.dumps(state))
    c.execute()
    (c.native_path / "native-proof.json").unlink()
    c.execute()
    assert c.context["status"] == "UNKNOWN"
    assert json.loads(c.state.read_text())["ddl"] == 1


def test_pre_ddl_backup_failure_can_restore_source_without_publishing_target(
    transition_case,
):
    from runtime_release.schema_transition import validated_source_abort

    c = transition_case
    d = json.loads(c.state.read_text())
    d["fail_backup"] = True
    c.state.write_text(json.dumps(d))
    c.execute()
    assert (
        c.context["status"] == "UNKNOWN" and json.loads(c.state.read_text())["ddl"] == 0
    )
    c.execute(restore_source=True)
    assert c.context["status"] == "ABORTED_SOURCE_RESTORED"
    assert validated_source_abort(c.engine.journal_dir, c.context)
    d = json.loads(c.state.read_text())
    assert d["head"] == SOURCE_HEAD and d["ddl"] == 0 and d["enabled"] is True
    assert (
        c.context.get("active_published") is not True
        and c.context.get("effect_completed") is not True
    )
    parent = json.loads(
        Path(c.context["schema_source_control_parent"]["path"]).read_text()
    )
    assert parent["plan"]["version_root"] == str(c.old.root)
    assert parent["plan"]["source_commit"] == "a" * 40
    assert (
        parent["source_restore_authority"]["deployment_operation_id"]
        == c.context["operation_id"]
    )
    assert c.context["plan"]["version_root"] == str(c.new.root)
    assert "schema_transition" in c.context["plan"]["metadata"]


def test_source_restore_lost_enable_result_confirms_same_source_native_parent(
    transition_case, monkeypatch
):
    c = transition_case
    d = json.loads(c.state.read_text())
    d["fail_backup"] = True
    c.state.write_text(json.dumps(d))
    c.execute()
    original = c.engine._control_call

    def interrupted(action, *args, **kwargs):
        result = original(action, *args, **kwargs)
        if action == "enable":
            raise OSError("synthetic lost restore result")
        return result

    monkeypatch.setattr(c.engine, "_control_call", interrupted)
    c.execute(restore_source=True)
    assert c.context["status"] == "UNKNOWN"
    monkeypatch.setattr(c.engine, "_control_call", original)
    c.execute(restore_source=True)
    assert c.context["status"] == "ABORTED_SOURCE_RESTORED", c.context.get("detail")
    assert json.loads(c.state.read_text())["control_calls"] == ["disable", "enable"]


def test_source_restore_refuses_an_issued_ddl_even_if_caller_lost_result(
    transition_case,
):
    c = transition_case
    d = json.loads(c.state.read_text())
    d["interrupt_after_ddl"] = True
    c.state.write_text(json.dumps(d))
    c.execute()
    assert json.loads(c.state.read_text())["ddl"] == 1
    c.execute(restore_source=True)
    assert (
        c.context["status"] == "UNKNOWN" and json.loads(c.state.read_text())["ddl"] == 1
    )


def test_native_identity_uses_stable_mount_projection():
    from runtime_release.schema_native import NativeSchemaTransition

    row = {
        "Id": "synthetic",
        "Image": "synthetic-image",
        "Mounts": [
            {"Type": "bind", "Source": "/one", "Destination": "/b", "RW": False},
            {"Type": "tmpfs", "Source": "", "Destination": "/a", "RW": True},
        ],
        "NetworkSettings": {"Networks": {}},
    }
    first = NativeSchemaTransition.identity(row)
    row["Mounts"].reverse()
    assert NativeSchemaTransition.identity(row) == first


def test_original_off_is_preserved_without_enable(transition_case):
    c = transition_case
    d = json.loads(c.state.read_text())
    d.update(enabled=False, worker="STOPPED")
    c.state.write_text(json.dumps(d))
    c.execute()
    assert c.context.get("schema_phase") == "COMMITTED", c.context.get("detail")
    d = json.loads(c.state.read_text())
    assert d["enabled"] is False and d["worker"] == "STOPPED"
    assert d["control_calls"] == ["disable"]
    assert (
        "APP_PROXMOX_BACKGROUND_REFRESH_ENABLED=true"
        in (c.new.root / ".env").read_text()
    )


def test_enable_result_lost_after_native_receipt_is_not_reissued(
    transition_case, monkeypatch
):
    c = transition_case
    original = c.engine._control_call

    def interrupted(action, *args, **kwargs):
        result = original(action, *args, **kwargs)
        if action == "enable":
            raise OSError("synthetic lost caller")
        return result

    monkeypatch.setattr(c.engine, "_control_call", interrupted)
    c.execute()
    assert c.context["status"] == "UNKNOWN"
    monkeypatch.setattr(c.engine, "_control_call", original)
    c.execute()
    assert c.context.get("schema_phase") == "COMMITTED", c.context.get("detail")
    assert json.loads(c.state.read_text())["control_calls"] == ["disable", "enable"]


def test_metadata_publication_interruption_resumes_without_external_replay(
    transition_case, monkeypatch
):
    c = transition_case
    original = c.engine._publish_revision
    monkeypatch.setattr(
        c.engine,
        "_publish_revision",
        lambda context, **_: c.engine._unknown(context, "SYNTHETIC_CAS_INTERRUPTION"),
    )
    c.execute()
    assert c.context["status"] == "UNKNOWN"
    state = json.loads(c.state.read_text())
    monkeypatch.setattr(c.engine, "_publish_revision", original)
    c.execute()
    assert c.context.get("schema_phase") == "COMMITTED", c.context.get("detail")
    assert json.loads(c.state.read_text()) == state
