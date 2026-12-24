"""Synthetic domain transition. No external DNS, service control, Docker, or network."""

import os
import posixpath
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
from runtime_release import config as runtime_config
from runtime_release import core, https_ingress
from runtime_release.application import RuntimeApplication, _asset_store_roles
from runtime_release.config import ConfigRevision, parse_env, render_env, render_role_expectations
from runtime_release.core import ReleaseError, canonical_bytes
from runtime_release.https_ingress import DomainTransition, FIELDS, address_from_config, origins
from runtime_release.operations import FakeActionAdapter
import test_runtime_release_application as application_tests
from test_runtime_release_browser_mode import ModeComposeRenderer, browser_revision, seal_browser_material
from test_runtime_release_config import Resolver


OLD = "portal.example.invalid"
NEW = "new.example.invalid"
CURRENT = {"host": OLD, "fingerprint": "1" * 64}
TARGET = {"host": NEW, "fingerprint": "2" * 64}


def config(host):
    return (
        f"server {{\n listen 443 ssl;\n server_name {host};\n ssl_certificate /cert.pem;\n"
        f" ssl_certificate_key /key.pem;\n}}\nserver {{\n listen 80;\n server_name {host};\n"
        f" return 308 https://{host}$request_uri;\n}}\n"
    ).encode()


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    if os.name == "nt":
        monkeypatch.setattr(core, "fsync_directory", lambda path: None)
        # The two dynamic mount sources are Linux host paths even when the
        # synthetic Compose reader and registry are on a Windows workstation.
        host_paths = SimpleNamespace(**vars(os.path))
        host_paths.isabs = lambda filename: posixpath.isabs(filename) or os.path.isabs(filename)
        module_os = SimpleNamespace(**vars(os))
        module_os.path = host_paths
        monkeypatch.setattr(runtime_config, "os", module_os)
    registry, version = application_tests.RuntimeApplicationTests()._fixture(tmp_path)
    source = seal_browser_material(version)
    init = browser_revision(source, "base", "https")
    values = dict(init.values)
    roles = _asset_store_roles(
        init.role_values, values["COMPOSE_PROJECT_NAME"], enabled=True,
    )
    roles = render_role_expectations(
        roles, base_values={**values, "BROWSER_TRANSPORT_MODE": "http",
                            "BROWSER_NGINX_TEMPLATE": "remote-ops-p2-003-http.conf.template",
                            **{k: v.replace("https://", "http://") for k, v in origins(OLD).items()}},
        target_values=values, approved_fields=(*FIELDS, "BROWSER_TRANSPORT_MODE",
                                               "BROWSER_NGINX_TEMPLATE"), source=source,
    )
    base = ConfigRevision.from_values("base", "synthetic", source, values,
                                      role_values=roles, capability_rules=init.capability_rules)
    renderer = ModeComposeRenderer(base.role_values)
    app = RuntimeApplication(registry, "synthetic", version, adapter=FakeActionAdapter(),
                             renderer=renderer, material_verifier=application_tests._layout_result)
    app.resolver = Resolver(False)
    app.store.bootstrap(base)
    (version / ".env").write_bytes(render_env(base, capability_resolver=app.resolver).encode())
    core.atomic_write(app.store.active_selection_path, canonical_bytes(dict(
        version_root=str(version), source_commit=source.source_commit,
        project=base.values["COMPOSE_PROJECT_NAME"],
    )))
    runtime = tmp_path / "https"
    runtime.mkdir(mode=0o700)
    path = runtime / "nginx.conf"
    path.write_bytes(config(OLD))
    facts = SimpleNamespace(app=app, issued=[], steps=[], calls=[], fail="",
                            path=path, gate=False, active=True)

    def replace(old, new):
        assert path.read_bytes() == old
        path.write_bytes(new)
        facts.gate = b"return 503;" in new
        facts.calls.append("gate" if facts.gate else "open")

    def verify(host, digest):
        assert path.read_bytes() == config(host)
        assert digest == (CURRENT if host == OLD else TARGET)["fingerprint"]
        if host == NEW and facts.fail == "health":
            raise ReleaseError("HTTPS_APPLY_FAILED")

    def verify_gate(host, digest):
        assert facts.gate and host == OLD and digest == CURRENT["fingerprint"]
        if facts.fail == "gate":
            raise ReleaseError("HTTPS_APPLY_BLOCKED")

    proxy = SimpleNamespace(config=path, replace=replace, verify=verify, verify_gate=verify_gate)
    tx = DomainTransition(app, runtime, proxy)
    facts.tx = tx
    status = {tx.units[0]: "active", tx.units[1]: "inactive"}
    facts.status = status

    def idle(*, drained):
        if drained:
            assert facts.gate and set(status.values()) == {"inactive"}
        if facts.fail == "busy" and facts.gate:
            raise ReleaseError("HTTPS_APPLY_BLOCKED")

    def systemctl(args, **kwargs):
        assert args[0] == "/usr/bin/systemctl"
        if args[1] == "show":
            return SimpleNamespace(stdout=status[args[-1]].encode() + b"\n")
        assert args[1] in ("start", "stop") and args[2] == tx.units[0]
        status[args[2]] = "active" if args[1] == "start" else "inactive"
        facts.calls.append(args[1])

    def formal_apply(operation, *, before_effect):
        # RuntimeApplication.apply has already re-derived both the config and service plan.
        # Exercise its real file publisher too. Do not run the live Docker adapter.
        if facts.fail == "race":
            facts.fail = "busy"
        before_effect(operation)
        op = operation.as_dict()
        facts.issued.append(op)
        target = app.store.read_revision(op["target_revision"])
        journal = app.engine._journal_path(op["operation_id"])
        journal.parent.mkdir(mode=0o700, exist_ok=True)
        result = dict(
            operation_id=op["operation_id"], kind="config", status="COMMITTED", phase="COMMITTED",
            plan=op, current_published=True, effect_completed=True,
        )
        if facts.fail in ("unknown", "target_unknown"):
            result.update(status="UNKNOWN", phase="FILES_PUBLISHED", effect_completed=False)
        if facts.fail == "stage":
            result.update(status="FAILED", phase="FAILED", current_published=False,
                          effect_completed=False, external_effects_confirmed=False)
        if facts.fail not in ("unknown", "stage"):
            assert app._publish_config_files(operation, "stage").status == "PASS"
            assert app._publish_config_files(operation, "publish").status == "PASS"
            app.store.publish(base_revision=op["base_revision"], revision=target)
        core.atomic_write(journal, canonical_bytes(result))
        if facts.fail == "lost" and len(facts.issued) == 1:
            raise OSError("lost return")
        return SimpleNamespace(as_dict=lambda: result)

    monkeypatch.setattr(https_ingress.subprocess, "run", systemctl)
    monkeypatch.setattr(tx, "idle", idle)
    monkeypatch.setattr(app.engine, "apply", formal_apply)

    def execute():
        tx.switch(config(OLD), config(NEW), CURRENT, TARGET,
                  lambda phase, op: facts.steps.append((phase, op["operation_id"])))
    facts.execute = execute
    return facts


def test_native_import_plan_apply_projection_keeps_other_fields_and_dynamic_mounts(fixture):
    branch = fixture
    app = branch.app
    branch.execute()
    op, = branch.issued
    assert set(op["services"]) == {"api", "gateway", "sync-worker", "revoke-worker", "gateway-worker"}
    assert op["need_drain"] == []
    assert branch.calls == ["gate", "stop", "start", "open"]
    assert branch.path.read_bytes() == config(NEW)
    before = app.store.read_revision(op["base_revision"])
    after = app.store.read_revision(app.store.current().revision)
    assert {k for k, v in after.values.items() if before.values[k] != v} == set(FIELDS)
    assert address_from_config(parse_env(app.version_root / ".env")) == NEW
    for rev in (before, after):
        dynamic = [v for v in rev.role_values["guacamole"].volumes if v.target in {
            "/run/remote-ops/assets", "/run/secrets/remote_ops_asset_key",
        }]
        assert len(dynamic) == 2 and all(v.read_only for v in dynamic)
    assert before.role_values["guacamole"].volumes == after.role_values["guacamole"].volumes
    assert [step for step, _ in branch.steps] == ["GATING", "APPLYING", "COMMITTED"]


@pytest.mark.parametrize("fault", ["busy", "gate", "race", "health", "stage"])
def test_known_failures_restore_original_origin_and_prior_service_state(fixture, fault):
    fixture.fail = fault
    with pytest.raises(ReleaseError, match="^HTTPS_APPLY_FAILED$"):
        fixture.execute()
    assert not fixture.gate and fixture.path.read_bytes() == config(OLD)
    assert fixture.status == {fixture.tx.units[0]: "active", fixture.tx.units[1]: "inactive"}
    assert address_from_config(parse_env(fixture.app.version_root / ".env")) == OLD
    if fault == "health":
        forward, back = fixture.issued
        assert forward["target_revision"] == back["base_revision"]
        assert forward["operation_id"] != back["operation_id"]
        assert fixture.app.store.current().revision == back["target_revision"]
    else:
        assert len(fixture.issued) == (1 if fault == "stage" else 0)
        assert fixture.app.store.current().revision == "base"


def test_lost_return_after_exact_commit_does_not_reissue(fixture):
    fixture.fail = "lost"
    fixture.execute()
    op, = fixture.issued
    assert fixture.app.store.current().revision == op["target_revision"]
    assert fixture.path.read_bytes() == config(NEW)


def test_unexpected_consumer_stops_before_gate_or_control(fixture, monkeypatch):
    original = fixture.app.configplan

    def drift(**kwargs):
        result = original(**kwargs)
        result["operation_plan"]["services"].append("guacamole")
        return result

    monkeypatch.setattr(fixture.app, "configplan", drift)
    with pytest.raises(ReleaseError, match="^HTTPS_APPLY_FAILED$"):
        fixture.execute()
    assert not fixture.calls and not fixture.issued
    assert fixture.app.store.current().revision == "base"


@pytest.mark.parametrize("fault", ["unknown", "target_unknown"])
def test_unknown_never_replays_or_reverses_from_pointer_alone(fixture, fault):
    fixture.fail = fault
    with pytest.raises(ReleaseError, match="^HTTPS_UNAVAILABLE$"):
        fixture.execute()
    assert len(fixture.issued) == 1 and fixture.gate
    assert set(fixture.status.values()) == {"inactive"}
    assert [k for k, _ in fixture.steps] == ["GATING", "APPLYING"]


def test_power_heartbeat_must_expire_before_real_gate_checks(fixture, monkeypatch):
    beats = iter([b"10\n", b"2\n", b"0\n"])
    waits = []
    monkeypatch.setattr(https_ingress.time, "sleep", waits.append)
    fixture.tx._wait_heartbeat(SimpleNamespace(sql=lambda _: next(beats)))
    assert waits == [2, 2]
    fixture.status[fixture.tx.units[1]] = "active"
    with pytest.raises(ReleaseError, match="^HTTPS_APPLY_BLOCKED$"):
        fixture.tx._wait_heartbeat(SimpleNamespace(sql=lambda _: b"7\n"))
