"""P1-1: real producer/config seams; external Docker/PVE observations fake."""
from __future__ import annotations

from dataclasses import replace
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))

from runtime_release.application import RuntimeApplication
from runtime_release.c2_config import KEYS, validate_proof
from runtime_release.c2_producer import produce
from runtime_release.config import CONTROLLED_CAPABILITY_KEY, parse_env
from runtime_release.core import canonical_bytes
from runtime_release.onboarding import (
    ExecutionContext, JobStore,
    ProductionOnboardingAdapter, RuntimeApplicationConfigWorkflow,
)
from runtime_release.operations import FakeActionAdapter
from test_c2_sources import Reader
from test_fe013d_policy_cli_integration import (
    POLICY_KEY, _PolicyReader, _PolicyRenderer, _decl, policy_package as _policy_package,
)
from test_fe013d_vertical_slice import _ensure_owner_snapshot

pytestmark = pytest.mark.skipif(os.name != "posix", reason="real private runtime publication is Linux-only")
policy_package = _policy_package


@pytest.fixture
def effect_runtime(policy_package, tmp_path, monkeypatch):
    package = policy_package
    base = package.revision
    old_catalog = package.inputs / "catalog.properties"
    inner = Reader(old_catalog)
    inner.root = package.root
    inner.provider_values.update({key: base.values[key] for key in inner.provider_values})
    reader = _PolicyReader(inner, package.root)
    reader.source_commit = base.source.source_commit
    monkeypatch.setattr("runtime_release.c2_producer.DockerSourceReader", lambda *args, **kwargs: reader)
    old = [_decl("bound", "bound-node", 900, "STRICT")]
    new = [_decl("new", "synthetic-node", 901, "COMPANY_TEST_VM_EXCEPTION")]
    seed = tmp_path / "seed"
    seed.mkdir(mode=0o700)
    approval = seed / "old.json"
    approval.write_bytes(canonical_bytes({"version": 1, "approval": "EXPLICIT_HOST_C2", "declarations": old}))
    approval.chmod(0o600)
    initial = produce(reader=reader, catalog_path=old_catalog, declarations_path=approval,
                      output=seed / "producer", environment="synthetic", version_root=package.root,
                      source_commit=base.source.source_commit, state="ACTIVE", provider_values=inner.provider_values)
    initial_values = json.loads(Path(initial["output_path"]).read_text())
    actual = parse_env((package.root / ".env").read_text(), schema=None, allow_unknown=True)
    values = {**base.values, **initial_values, POLICY_KEY: "true", CONTROLLED_CAPABILITY_KEY: actual[CONTROLLED_CAPABILITY_KEY]}
    roles = dict(base.role_values)
    roles["api"] = replace(roles["api"], environment={**roles["api"].environment,
        "APP_REGISTRATION_SOURCE_JSON": values["APP_REGISTRATION_SOURCE_JSON"],
        "APP_REGISTRATION_ENABLED": "true", POLICY_KEY: "true"})
    actions = FakeActionAdapter(db_enabled=True, env_enabled=True)
    app = RuntimeApplication(package.registry, "synthetic", package.root,
                             renderer=_PolicyRenderer(), adapter=actions)
    locks = tmp_path / "effect-locks"
    locks.mkdir(mode=0o700)
    app.engine.high_lock_path = locks / "high.lock"
    app.engine.control_lock_path = locks / "control.lock"
    _ensure_owner_snapshot(app, package)
    snapshot = seed / "snapshot.json"
    snapshot.write_bytes(canonical_bytes({"environment": "synthetic", "source": base.source.to_mapping(),
        "values": values, "role_values": {name: role.to_mapping() for name, role in roles.items()}}))
    snapshot.chmod(0o600)
    app.config_import(snapshot=snapshot, revision="policy-enabled")
    plan = app.configplan(base_revision=base.revision, target_revision="policy-enabled", allowed_fields=(*KEYS, POLICY_KEY))
    assert app.apply(plan)["status"] == "COMMITTED"  # default None compatibility
    workflow = RuntimeApplicationConfigWorkflow(application=app, catalog_path=old_catalog)
    adapter = ProductionOnboardingAdapter(runtime_root=package.root, environment="synthetic",
        source_commit=base.source.source_commit, catalog_path=old_catalog, cli=SimpleNamespace(),
        reader=reader, provider_values=inner.provider_values, config_workflow=workflow)
    store = JobStore(tmp_path / "jobs", require_root=False)
    operation_id = str(uuid4())
    credentials = {"hostname": "synthetic.invalid", "port": 3389, "username": "Administrator",
                   "password": "synthetic-only", "domain": None}
    store.create_or_replay(operation_id, credentials, frozen_policy=adapter._trusted_policy_snapshot())
    context = ExecutionContext(store, operation_id)
    authorized = {"mode": "CREATE", "target": new[0], "old_declarations": old,
                  "new_declarations": new, "shadow_declarations": old + new, "active_declarations": old + new}
    store.update_job(operation_id, mode="CREATE", generation=1, connection_id="new", **{k: v for k, v in authorized.items() if k.endswith("declarations")})
    adapter._bind_job_catalog(store.load_job(operation_id), authorized, context)
    candidate, _ = adapter._write_candidate(store.load_job(operation_id), credentials, authorized)
    store.update_job(operation_id, candidate_catalog=str(candidate))
    monkeypatch.setattr(adapter, "_report", lambda *args, **kwargs: None)
    return SimpleNamespace(app=app, actions=actions, package=package, adapter=adapter, reader=reader,
        workflow=workflow, store=store, operation_id=operation_id, context=context, credentials=credentials,
        authorized=authorized, old_catalog=old_catalog, candidate=candidate)


def _output(fixture, phase):
    name = {"staged-off": "staged_off", "shadow-reload": "shadow", "active": "active"}[phase]
    declarations = fixture.authorized["old_declarations" if phase == "staged-off" else "shadow_declarations"]
    job = fixture.store.load_job(fixture.operation_id)
    approval = fixture.adapter._approval_for_resume(job, fixture.context, name, declarations)
    return fixture.adapter._phase_output(job, fixture.context, name,
        fixture.old_catalog if phase == "staged-off" else fixture.candidate,
        approval, fixture.authorized, "ACTIVE" if phase == "active" else "STAGED")


def _apply(fixture, phase, output):
    return fixture.adapter._apply_resume_phase(fixture.store.load_job(fixture.operation_id), fixture.context,
        1, phase, output, fixture.old_catalog if phase == "staged-off" else fixture.candidate, "CREATE")


def _preceding(fixture, phase):
    for previous in ("staged-off", "shadow-reload", "active"):
        if previous == phase:
            return
        assert _apply(fixture, previous, _output(fixture, previous))["status"] == "COMMITTED"


def _revoke(fixture, apply=None):
    app = fixture.app
    base = app.store.read_revision(app.store.current().revision)
    actual = parse_env((fixture.package.root / ".env").read_text(), schema=None, allow_unknown=True)
    values = {**base.values, POLICY_KEY: "false", CONTROLLED_CAPABILITY_KEY: actual[CONTROLLED_CAPABILITY_KEY]}
    roles = dict(base.role_values)
    roles["api"] = replace(roles["api"], environment={**roles["api"].environment, POLICY_KEY: "false"})
    snapshot = fixture.package.inputs / "revoke-snapshot.json"
    snapshot.write_bytes(canonical_bytes({"environment": "synthetic", "source": base.source.to_mapping(),
        "values": values, "role_values": {name: role.to_mapping() for name, role in roles.items()}}))
    snapshot.chmod(0o600)
    app.config_import(snapshot=snapshot, revision="policy-revoked")
    plan = app.configplan(base_revision=base.revision, target_revision="policy-revoked", allowed_fields=(POLICY_KEY,))
    assert (apply or app.apply)(plan)["status"] == "COMMITTED"


def _effects(fixture):
    return [call for call in fixture.actions.calls if call in {"up", "enable", "disable", "stage_config_worker"}]


@pytest.mark.parametrize("phase", ["staged-off", "shadow-reload", "active"])
def test_real_cached_phase_revocation_blocks_first_issue(effect_runtime, monkeypatch, phase):
    f = effect_runtime
    _preceding(f, phase)
    output = _output(f, phase)
    raw = output.read_bytes()
    # A genuine producer proof remains valid history, even under false flag.
    validate_proof({**f.app.store.read_revision(f.app.store.current().revision).values,
                    **json.loads(raw), POLICY_KEY: "false"}, environment="synthetic",
                   version_root=f.package.root, source_commit=f.adapter.source_commit)
    _revoke(f)
    effects = _effects(f)
    env = (f.package.root / ".env").read_bytes()
    monkeypatch.setattr(f.adapter, "_produce_state", lambda **kwargs: pytest.fail("cached proof must be reused"))
    assert _output(f, phase) == output and output.read_bytes() == raw
    f.store.update_job(f.operation_id, stage="STAGING", host_phase=phase)
    result = f.adapter.execute(f.store.load_job(f.operation_id), f.credentials, f.context)
    assert result.status == "NEEDS_ATTENTION" and result.reason_code == "SOURCE_CHANGED"
    assert _effects(f) == effects and (f.package.root / ".env").read_bytes() == env
    job = f.store.load_job(f.operation_id)
    assert job["confirm_resume_stage"] == "STAGING"
    binding = job["config_phase_bindings"][phase]
    assert not f.app.engine._journal_path(binding["operation_id"]).exists()


@pytest.mark.parametrize("drift", ["flag", "api-flag", "provider", "source"])
def test_fresh_produce_and_plan_to_apply_drift_has_no_child_effect(effect_runtime, monkeypatch, drift):
    f = effect_runtime
    _preceding(f, "shadow-reload")
    output = _output(f, "shadow-reload")
    original_apply = f.app.apply
    original_service = f.reader.service
    after_drift = {}

    def drift_then_apply(plan, **kwargs):
        if drift == "flag":
            _revoke(f, apply=original_apply)
        else:
            def service(role):
                row = original_service(role)
                if role == "api":
                    values = dict(item.split("=", 1) for item in row["Config"]["Env"])
                    if drift == "api-flag":
                        values[POLICY_KEY] = "false"
                    elif drift == "provider":
                        values["APP_PROXMOX_API_BASE_URL"] = "https://other.invalid/api2/json"
                    else:
                        source = json.loads(values["APP_REGISTRATION_SOURCE_JSON"])
                        source["declarations"][0]["proxmox_vm_id"] += 5
                        values["APP_REGISTRATION_SOURCE_JSON"] = json.dumps(source)
                    row["Config"]["Env"] = [key + "=" + value for key, value in values.items()]
                return row
            monkeypatch.setattr(f.reader, "service", service)
        after_drift["effects"] = _effects(f)
        after_drift["env"] = (f.package.root / ".env").read_bytes()
        return original_apply(plan, **kwargs)

    monkeypatch.setattr(f.app, "apply", drift_then_apply)
    result = _apply(f, "shadow-reload", output)
    assert result == {"status": "NEEDS_ATTENTION", "reason_code": "SOURCE_CHANGED", "effect_not_issued": True}
    assert _effects(f) == after_drift["effects"]
    assert (f.package.root / ".env").read_bytes() == after_drift["env"]
    job = f.store.load_job(f.operation_id)
    assert not f.app.engine._journal_path(job["formal_operation_id"]).exists()


def test_policy_guard_is_inside_existing_high_lock_and_default_apply_unchanged(effect_runtime, monkeypatch):
    f = effect_runtime
    original = f.adapter._guard_company_config_effect
    seen = []

    def locked(job, phase, payload):
        f.app.engine._assert_operation_lock()
        seen.append((phase, payload["operation_plan"]["base_revision"]))
        return original(job, phase, payload)

    monkeypatch.setattr(f.adapter, "_guard_company_config_effect", locked)
    for phase in ("staged-off", "shadow-reload", "active"):
        assert _apply(f, phase, _output(f, phase))["status"] == "COMMITTED"
    assert [phase for phase, _ in seen] == ["staged-off", "shadow-reload", "active"]
    assert len({base for _, base in seen}) == 3


def test_issued_child_confirmation_after_revoke_does_not_enter_new_effect_guard(effect_runtime, monkeypatch):
    f = effect_runtime
    _preceding(f, "active")
    job = f.store.load_job(f.operation_id)
    child = job["formal_operation_id"]
    journal = f.app.engine._journal_path(child).read_bytes()
    _revoke(f)
    effects = _effects(f)
    monkeypatch.setattr(f.adapter, "_guard_company_config_effect", lambda *args: pytest.fail("confirm must not grant new effect"))
    result = f.workflow.confirm(operation_id=child, generation=1)
    assert result["status"] == "COMMITTED" and result["formal_operation_id"] == child
    assert f.app.engine._journal_path(child).read_bytes() == journal
    assert _effects(f) == effects


def test_wrong_actual_plan_is_rejected_before_any_child_effect(effect_runtime, monkeypatch):
    f = effect_runtime
    output = _output(f, "staged-off")
    original_apply = f.app.engine.apply
    effects = _effects(f)

    def different_plan(plan, **kwargs):
        return original_apply(replace(plan, operation_id=str(uuid4())), **kwargs)

    monkeypatch.setattr(f.app.engine, "apply", different_plan)
    result = _apply(f, "staged-off", output)
    assert result["reason_code"] == "SOURCE_CHANGED" and result["effect_not_issued"] is True
    assert _effects(f) == effects
    job = f.store.load_job(f.operation_id)
    assert not f.app.engine._journal_path(job["formal_operation_id"]).exists()


def test_unissued_child_retries_same_plan_then_clears_first_issue_hint(effect_runtime, monkeypatch):
    f = effect_runtime
    output = _output(f, "staged-off")
    service = f.reader.service

    def revoked_api(role):
        row = service(role)
        if role == "api":
            row["Config"]["Env"] = [
                item if not item.startswith(POLICY_KEY + "=") else POLICY_KEY + "=false"
                for item in row["Config"]["Env"]
            ]
        return row

    monkeypatch.setattr(f.reader, "service", revoked_api)
    rejected = _apply(f, "staged-off", output)
    assert rejected["effect_not_issued"] is True
    first = f.store.load_job(f.operation_id)
    assert first["confirm_resume_stage"] == "STAGING"
    monkeypatch.setattr(f.reader, "service", service)
    result = _apply(f, "staged-off", output)
    assert result["status"] == "COMMITTED"
    final = f.store.load_job(f.operation_id)
    assert final["formal_operation_id"] == first["formal_operation_id"]
    assert final["confirm_resume_stage"] is None
