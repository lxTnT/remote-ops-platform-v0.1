"""Focused production consumers for fixed review I1, I3 and I4."""

import copy
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
from runtime_release.application import RuntimeApplication
from runtime_release.core import ReleaseError, canonical_bytes, sha256
from runtime_release.material import prepare_release
from runtime_release.operations import OperationEngine, FakeActionAdapter
from runtime_release.schema_native import NativeSchemaTransition
import test_runtime_release_material as material_fixtures
from test_runtime_release_config import values as example_values
from runtime_release import config


def test_default_factory_real_material_layout_and_strict_bound_source(tmp_path):
    fixture = material_fixtures.MaterialTests()
    fixture.setUp()
    try:
        target = fixture.root / "candidate"
        with patch("runtime_release.material.fsync_directory"):
            material = prepare_release(
                fixture.native,
                output_root=target,
                source_commit=material_fixtures.SOURCE,
                version="v2.0.0-rc.1",
                source_root=fixture.source_root,
                change_notes="synthetic\n",
            )
        registry = tmp_path / "registry"
        registry.mkdir(mode=0o700)
        (target / ".env").write_text("COMPOSE_PROJECT_NAME=synthetic\n")
        (target / ".env").chmod(0o600)
        app = RuntimeApplication(registry, "synthetic", target)
        identity = NS(
            version_root=str(target),
            source_commit=material_fixtures.SOURCE,
            material_digest=sha256(canonical_bytes(material.version_record)),
        )
        revision = NS(
            source=identity,
            values=app._material_config_fields(material.version_record, target),
            role_values={},
        )
        app._validate_target_layout(revision, target)
        app.store = NS(
            current=lambda: NS(revision="base"), read_revision=lambda _: revision
        )
        # Real original packaged verifier, not a differently shaped injected callable.
        with patch(
            "runtime_release.application.verify_release",
            side_effect=ReleaseError("TARGET_CLOSURE_DIFFERENT"),
        ):
            app._validate_target_layout(revision, target)
            with pytest.raises(ReleaseError):
                app.material_verifier(target, expected_source="b" * 40)
            with pytest.raises(ReleaseError):
                app.material_verifier(
                    tmp_path / "unbound", expected_source=material_fixtures.SOURCE
                )
        with pytest.raises(ReleaseError):
            app.material_verifier(target, expected_source="b" * 40)
    finally:
        fixture.doCleanups()


@pytest.fixture
def deployment(tmp_path, monkeypatch):
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    (new / "config").mkdir()
    staged = json.dumps(
        {
            "version": 1,
            "state": "STAGED",
            "source_version_marker": str(uuid4()),
            "declarations": [],
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    values = example_values()
    values.pop(config.CONTROLLED_CAPABILITY_KEY, None)
    values.update(APP_REGISTRATION_SOURCE_JSON=staged, APP_REGISTRATION_ENABLED="false")
    base = NS(
        revision="base",
        values=dict(values),
        source=NS(version_root=str(old), source_commit="a" * 40, material_digest=None),
        role_values={},
    )
    target = NS(
        revision="target",
        values=dict(values),
        source=NS(version_root=str(new), source_commit="b" * 40, material_digest=None),
        fingerprint="target",
        role_values={},
    )
    env = config._render_env_text(
        {**values, config.CONTROLLED_CAPABILITY_KEY: "true"}
    ).encode()
    compose = b"services: {}\n"
    (new / ".env").write_bytes(env)
    (new / "docker-compose.yml").write_bytes(compose)
    for p in [new / ".env", new / "docker-compose.yml"]:
        p.chmod(0o600)
    configured = {
        "status": "CONFIGURED",
        "target_revision": "target",
        "source_commit": "b" * 40,
        "version_root": str(new),
        "revision_fingerprint": "target",
        "env_sha256": sha256(env),
        "compose_sha256": sha256(compose),
        "base_revision": "base",
    }
    (new / "config/CONFIGURED.json").write_bytes(canonical_bytes(configured))
    (new / "config/CONFIGURED.json").chmod(0o600)
    app = RuntimeApplication.__new__(RuntimeApplication)
    app.version_root = new
    app.environment = "synthetic"
    app._complete_material_required = True
    app.store = NS(
        current=lambda: NS(revision="base"),
        read_revision=lambda name: base if name == "base" else target,
        read_active_selection=lambda: {
            "version_root": str(old),
            "source_commit": "a" * 40,
        },
    )
    adapter = FakeActionAdapter()
    app.engine = OperationEngine(
        root=new,
        environment="synthetic",
        project="synthetic",
        adapter=adapter,
        journal_dir=tmp_path / "journal",
        high_lock_path=tmp_path / "high.lock",
        control_lock_path=tmp_path / "control.lock",
        input_validator=app._validate_operation_inputs,
    )
    contracts = {
        "backend": {"heads": ["20261016_0025"]},
        "gateway": {"heads": ["gateway-head"]},
    }
    app._validate_target_layout = lambda *_: NS(version_record={
        "required_db_schemas": [{"service": k, **v} for k, v in contracts.items()]
    })
    monkeypatch.setattr(
        "runtime_release.source_material.verify_bound_source",
        lambda *_: NS(
            version_record={
                "required_db_schemas": [
                    {"service": k, **v} for k, v in contracts.items()
                ]
            }
        ),
    )
    monkeypatch.setattr(
        "runtime_release.schema_transition.material_schema",
        lambda *_: (NS(version_record={}), contracts),
    )
    state = NS(enabled="false", reads=0)

    def service(reader, role):
        state.reads += 1
        return {
            "Config": {
                "Env": (
                    [
                        "APP_REGISTRATION_SOURCE_JSON="
                        + base.values["APP_REGISTRATION_SOURCE_JSON"],
                        "APP_REGISTRATION_ENABLED=" + state.enabled,
                    ]
                    if role == "api"
                    else []
                ),
                "Labels": {
                    "com.docker.compose.project.working_dir": str(old),
                    "org.opencontainers.image.revision": "a" * 40,
                },
            },
            "Mounts": [],
        }

    monkeypatch.setattr(
        "runtime_release.c2_producer.DockerSourceReader.service", service
    )
    return NS(app=app, base=base, target=target, state=state, adapter=adapter)


def test_same_head_deploy_refuses_active_current_and_accepts_staged_runtime(deployment):
    c = deployment
    c.base.values["APP_REGISTRATION_ENABLED"] = "true"
    c.base.values["APP_REGISTRATION_SOURCE_JSON"] = c.base.values[
        "APP_REGISTRATION_SOURCE_JSON"
    ].replace("STAGED", "ACTIVE")
    with pytest.raises(ReleaseError, match="REGISTRATION_SOURCE_STAGE_REQUIRED"):
        c.app.deployplan(
            target_revision="target", services=("api", "guacamole"), need_drain=()
        )
    assert c.state.reads == 0
    c.base.values = dict(c.target.values)
    plan = c.app.deployplan(
        target_revision="target", services=("api", "guacamole"), need_drain=()
    )["operation_plan"]
    assert "schema_transition" not in plan["metadata"] and c.state.reads > 0


def test_saved_deploy_without_profile_cannot_bypass_fe010_retained_gate(deployment, monkeypatch):
    from runtime_release.operations import OperationPlan

    c = deployment
    raw = c.app.deployplan(
        target_revision="target", services=("api", "guacamole"), need_drain=()
    )["operation_plan"]
    raw["metadata"].pop("profile")
    material = NS(version_record={"required_db_schemas": [
        {"service": "backend", "heads": ["20261121_0028"]},
        {"service": "gateway", "heads": ["0004_fe010_collaboration"]},
    ]})
    c.app._validate_target_layout = lambda *_: material
    monkeypatch.setattr("runtime_release.source_material.verify_bound_source", lambda *_: material)
    result = c.app._validate_operation_inputs(OperationPlan.from_value(raw))
    assert (result.status, result.code) == ("UNKNOWN", "SCHEMA_PAIRED_TRANSITION_REQUIRED")


@pytest.mark.parametrize("kind", ["deploy", "config"])
def test_fresh_current_projection_rechecked_for_deploy_and_config(deployment, kind):
    from dataclasses import replace
    from runtime_release.operations import OperationPlan

    c = deployment
    plan = OperationPlan.from_value(
        c.app.deployplan(
            target_revision="target", services=("api", "guacamole"), need_drain=()
        )["operation_plan"]
    )
    if kind == "config":
        plan = replace(plan, kind="config", metadata={"config_plan": {}})
        c.app._config_plan_from_mapping = lambda _: None
    assert c.app._validate_operation_inputs(plan).status == "PASS"
    c.state.enabled = (
        "true"  # Runtime still ACTIVE despite a disabled intended revision.
    )
    assert (
        c.app._validate_operation_inputs(plan).code
        == "REGISTRATION_API_PROJECTION_UNVERIFIED"
    )


@pytest.mark.skipif(
    os.name != "posix", reason="Native durable operation gate requires Linux"
)
def test_deploy_apply_drift_stops_before_any_control_or_up(deployment):
    c = deployment
    from runtime_release.operations import OperationPlan

    plan = OperationPlan.from_value(
        c.app.deployplan(
            target_revision="target", services=("api", "guacamole"), need_drain=()
        )["operation_plan"]
    )
    c.state.enabled = "true"
    result = c.app.engine.apply(plan)
    assert (
        result.status == "UNKNOWN"
        and result.detail == "REGISTRATION_API_PROJECTION_UNVERIFIED"
    )
    assert c.adapter.calls == []


def test_historical_absent_c2_does_not_add_runtime_reads(deployment):
    c = deployment
    c.base.values.pop("APP_REGISTRATION_SOURCE_JSON")
    c.base.values.pop("APP_REGISTRATION_ENABLED")
    c.app.deployplan(
        target_revision="target", services=("api", "guacamole"), need_drain=()
    )
    assert c.state.reads == 0


@pytest.mark.parametrize(
    "mutation",
    [
        "valid-true",
        "running",
        "ever-started",
        "wrong-env",
        "wrong-source",
        "db-on",
        "inflight",
    ],
)
def test_native_stopped_worker_keeps_authoritative_env_and_independent_db_off(
    tmp_path, mutation
):
    (tmp_path / ".env").write_text("APP_PROXMOX_BACKGROUND_REFRESH_ENABLED=true\n")
    (tmp_path / ".env").chmod(0o600)
    n = NativeSchemaTransition.__new__(NativeSchemaTransition)
    n.plan = NS(version_root=str(tmp_path), source_commit="b" * 40)
    n.spec = {"target": {"image_id": "sha256:" + "b" * 64}}
    row = {
        "Id": "c" * 64,
        "Image": n.spec["target"]["image_id"],
        "Config": {
            "Env": ["APP_PROXMOX_BACKGROUND_REFRESH_ENABLED=true"],
            "Labels": {
                "org.opencontainers.image.revision": "b" * 40,
                "com.docker.compose.project.working_dir": str(tmp_path),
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
    if mutation == "running":
        row["State"]["Running"] = True
    if mutation == "ever-started":
        row["State"]["StartedAt"] = "2026-10-16T01:00:00Z"
    if mutation == "wrong-env":
        row["Config"]["Env"] = ["APP_PROXMOX_BACKGROUND_REFRESH_ENABLED=false"]
    if mutation == "wrong-source":
        row["Config"]["Labels"]["org.opencontainers.image.revision"] = "a" * 40
    n.service = lambda _: copy.deepcopy(row)
    n.sql = lambda _: (
        b"1\t1\t1"
        if mutation == "db-on"
        else b"0\t0\t0"
        if mutation == "inflight"
        else b"0\t1\t1"
    )
    if mutation == "valid-true":
        assert n.confirm_off_worker()["running"] is False
    else:
        with pytest.raises(ReleaseError):
            n.confirm_off_worker()
