from __future__ import annotations

from pathlib import Path
import sys
import importlib.util
import json
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))

from runtime_release import config
from runtime_release.onboarding import (
    ExecutionContext,
    JobStore,
    OnboardingEffectUnknown,
    OnboardingSecurityError,
    ProductionOnboardingAdapter,
    _configuration_identity,
    _freeze_policy_fields,
)
from runtime_release.c2_producer import produce
from runtime_release.c2_config import validate_proof


POLICY_KEY = "APP_COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_ENABLED"
MARKER = str(uuid4())


def _frozen(policy: str = "COMPANY_TEST_VM_EXCEPTION", enabled: bool = True) -> dict[str, object]:
    return {
        "certificate_policy": policy,
        "certificate_exception_approval": (
            "COMPANY-TEST-RDP-EXCEPTION-20261020" if policy == "COMPANY_TEST_VM_EXCEPTION" else None
        ),
        "company_test_rdp_certificate_exception_enabled": enabled,
        "source_version_marker": MARKER,
        "configuration_identity": _configuration_identity(MARKER, enabled),
    }


def test_typed_certificate_policy_is_rendered_for_api_only() -> None:
    compose = (
        "services:\n"
        "  api:\n"
        "    environment:\n"
        "      OLD: value\n"
        "  revoke-worker:\n"
        "    environment:\n"
        "      OLD: value\n"
    )
    rendered = config._certificate_policy_compose(
        compose, {POLICY_KEY: "true"}
    )
    assert rendered.count("      " + POLICY_KEY + ":") == 1
    assert "  revoke-worker:\n    environment:\n      OLD: value\n" in rendered
    config._validate_certificate_policy_render(
        {
            "services": {
                "api": {"environment": {POLICY_KEY: "true"}},
                "revoke-worker": {"environment": {}},
            }
        },
        {POLICY_KEY: "true"},
    )
    with pytest.raises(Exception):
        config._validate_certificate_policy_render(
            {"services": {"revoke-worker": {"environment": {POLICY_KEY: "true"}}}},
            {POLICY_KEY: "true"},
        )


@pytest.mark.skipif(not os.environ.get("REMOTEOPS_TEST_COMPOSE"), reason="requires cached real Compose renderer")
def test_real_compose_company_policy_api_role_projection(tmp_path: Path) -> None:
    from dataclasses import replace

    from test_fe013d_onboarding_config import ONBOARDING_ENV
    from test_runtime_release_config import Resolver, SOURCE, actual_env_text

    renderer = config.SubprocessComposeRenderer(os.environ["REMOTEOPS_TEST_COMPOSE"])
    template = (Path(__file__).parents[2] / "deploy/p2-003/docker-compose.yml").read_text()
    values = config.parse_env(actual_env_text())
    source = replace(SOURCE, version_root=str(tmp_path))
    actual = renderer.render_json(template, values, project_directory=str(tmp_path))
    roles = config.synthetic_role_snapshots_from_compose(actual, values)
    base = config.import_actual(actual_env_text(), environment="synthetic", source=source, role_values=roles)
    for enabled in ("true", "false"):
        target = {**base.values, **ONBOARDING_ENV, POLICY_KEY: enabled}
        expected = config.render_role_expectations(
            roles, base_values=base.values, target_values=target,
            approved_fields=(*ONBOARDING_ENV, POLICY_KEY),
        )
        rendered = config.build_compose_render(
            template, replace(base, values=target, role_values=expected),
            renderer=renderer, source=source, capability_resolver=Resolver(), role_values=expected,
        )
        assert rendered.compose_json["services"]["api"]["environment"][POLICY_KEY] == enabled
        assert all(
            POLICY_KEY not in (service.get("environment") or {})
            for name, service in rendered.compose_json["services"].items() if name != "api"
        )
        assert rendered.role_values["api"].environment[POLICY_KEY] == enabled
        config._validate_onboarding_render(rendered.compose_json, target)


@pytest.mark.parametrize("username", ["synthetic-user", "Administrator"])
def test_official_generator_keeps_nla_and_encodes_certificate_exception(username) -> None:
    path = Path(__file__).parents[2] / "deploy" / "p2-003" / "scripts" / "p2-003e-generate-catalog.py"
    spec = importlib.util.spec_from_file_location("certificate_catalog_generator", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    record = module.CatalogRecord("cid", "synthetic.invalid", "3389", username, "password", None, True)
    rows = module._record_rows(record)
    assert "connection.cid.parameter.security=nla" in rows
    assert "connection.cid.parameter.ignore-cert=true" in rows


def test_frozen_policy_binds_fixed_reference_and_strict_boolean() -> None:
    value = _frozen()
    assert _freeze_policy_fields(value) == value
    with pytest.raises(OnboardingSecurityError):
        _freeze_policy_fields({**value, "company_test_rdp_certificate_exception_enabled": "yes"})
    with pytest.raises(OnboardingSecurityError):
        _freeze_policy_fields({**value, "configuration_identity": "0" * 64})
    with pytest.raises(OnboardingSecurityError):
        _configuration_identity(MARKER, "true")
    with pytest.raises(OnboardingSecurityError):
        _configuration_identity(MARKER.upper(), True)


@pytest.mark.parametrize(
    "mutation",
    [
        {"APP_MYSQL_DATABASE": "drifted-db"},
        {"pve_host_mapping": {"node": "drifted-host"}},
    ],
)
def test_current_profile_binding_rejects_provider_or_mapping_drift(tmp_path: Path, mutation) -> None:
    provider = {
        "APP_PROXMOX_API_BASE_URL": "https://pve.invalid/api2/json",
        "PROXMOX_API_TOKEN_FILE": "/private/token",
        "PROXMOX_CA_CERT_HOST_PATH": "/private/ca.pem",
        "APP_MYSQL_DATABASE": "app",
        "APP_MYSQL_USER": "user",
        "APP_MYSQL_VOLUME_NAME": "app-volume",
    }
    values = dict(provider)
    revision = SimpleNamespace(
        source=SimpleNamespace(version_root=str(tmp_path), source_commit="a" * 40),
        values=values,
        pve_host_mapping={"node": "pve-host"},
    )
    if "pve_host_mapping" in mutation:
        revision.pve_host_mapping = mutation["pve_host_mapping"]
    else:
        revision.values["APP_MYSQL_DATABASE"] = mutation["APP_MYSQL_DATABASE"]

    class Store:
        def current(self):
            return SimpleNamespace(revision="current")

        def read_revision(self, revision_id):
            assert revision_id == "current"
            return revision

    adapter = ProductionOnboardingAdapter.__new__(ProductionOnboardingAdapter)
    adapter.runtime_root = tmp_path
    adapter.source_commit = "a" * 40
    adapter.provider_values = provider
    adapter.pve_host_mapping = {"node": "pve-host"}
    adapter.config_workflow = SimpleNamespace(application=SimpleNamespace(store=Store()))
    with pytest.raises(OnboardingSecurityError):
        adapter._current_revision_values()


def test_actual_api_provider_root_must_match_current_revision(tmp_path: Path) -> None:
    adapter = ProductionOnboardingAdapter.__new__(ProductionOnboardingAdapter)
    adapter.runtime_root = tmp_path
    adapter.source_commit = "a" * 40

    class Reader:
        def service(self, role):
            assert role == "api"
            return {
                "Config": {
                    "Labels": {
                        "com.docker.compose.project.working_dir": str(tmp_path),
                        "org.opencontainers.image.revision": "a" * 40,
                    },
                    "Env": ["APP_PROXMOX_API_BASE_URL=https://drift.invalid/api2/json"],
                }
            }

    adapter.reader = Reader()
    with pytest.raises(OnboardingSecurityError):
        adapter._actual_api_environment(
            {"APP_PROXMOX_API_BASE_URL": "https://current.invalid/api2/json"}
        )


@pytest.mark.parametrize("state", ["ACTIVE", "STAGED"])
@pytest.mark.parametrize("drift", ["marker", "declaration"])
def test_policy_snapshot_compares_complete_actual_source_during_all_phases(state, drift):
    source = {
        "version": 1, "state": state, "source_version_marker": MARKER,
        "declarations": [{"provider": "primary", "proxmox_node": "original-node",
                          "proxmox_vm_id": 10, "connection_id": "old", "certificate_policy": "STRICT"}],
    }
    values = {
        POLICY_KEY: "true", "APP_REGISTRATION_ENABLED": "true" if state == "ACTIVE" else "false",
        "APP_REGISTRATION_SOURCE_JSON": json.dumps(source),
    }
    actual = dict(values)
    adapter = ProductionOnboardingAdapter.__new__(ProductionOnboardingAdapter)
    adapter._current_revision_values = lambda: values
    adapter._actual_api_environment = lambda expected: actual
    assert adapter._trusted_policy_snapshot()["company_test_rdp_certificate_exception_enabled"] is True
    altered = json.loads(actual["APP_REGISTRATION_SOURCE_JSON"])
    if drift == "marker":
        altered["source_version_marker"] = str(uuid4())
    else:
        altered["declarations"][0]["proxmox_vm_id"] += 1
    actual["APP_REGISTRATION_SOURCE_JSON"] = json.dumps(altered)
    with pytest.raises(OnboardingSecurityError):
        adapter._trusted_policy_snapshot()


def test_job_accept_persists_policy_before_worker_authorize(tmp_path: Path) -> None:
    operation_id = str(uuid4())
    store = JobStore(tmp_path / "jobs", require_root=False)
    frozen = _frozen()
    job, replay = store.create_or_replay(
        operation_id,
        {"hostname": "synthetic.invalid", "port": 3389, "username": "u", "password": "p", "domain": None},
        frozen_policy=frozen,
    )
    assert replay is False
    saved = store.load_job(operation_id)
    assert {key: saved[key] for key in frozen} == frozen
    assert job["status"] == "QUEUED"


def test_worker_authorize_cannot_replace_frozen_policy_after_drift(tmp_path: Path) -> None:
    operation_id = str(uuid4())
    store = JobStore(tmp_path / "jobs", require_root=False)
    credentials = {"hostname": "synthetic.invalid", "port": 3389, "username": "u", "password": "p", "domain": None}
    store.create_or_replay(operation_id, credentials, frozen_policy=_frozen())

    class Cli:
        def argv(self, action, received_id):
            return ["synthetic", action, received_id]

        def invoke(self, action, received_id, payload):
            assert action == "authorize" and received_id == operation_id
            assert payload == {"acceptance": _frozen()}
            return {
                "operation": {
                    "id": operation_id,
                    "mode": "CREATE",
                    "status": "QUEUED",
                    "connection_id": "new",
                    "declarations": [
                        {
                            "provider": "primary",
                            "proxmox_node": "node",
                            "proxmox_vm_id": 1,
                            "connection_id": "new",
                            "certificate_policy": "STRICT",
                        }
                    ],
                },
                "authorization": _frozen("STRICT", False),
            }

    adapter = ProductionOnboardingAdapter.__new__(ProductionOnboardingAdapter)
    adapter.cli = Cli()
    adapter.config_workflow = type("Workflow", (), {"current_declarations": lambda self: []})()
    with pytest.raises(OnboardingEffectUnknown) as error:
        adapter._authorized(operation_id, ExecutionContext(store, operation_id))
    assert error.value.code == "SOURCE_CHANGED"


@pytest.mark.skipif(os.name != "posix", reason="atomic proof publication requires POSIX directory fsync")
def test_historical_company_proof_remains_readable_after_flag_revocation(tmp_path: Path) -> None:
    from test_c2_sources import Reader, input_files

    catalog, approval = input_files(tmp_path)
    catalog.write_text(catalog.read_text() + "connection.new.parameter.ignore-cert=true\n")
    declaration = json.loads(approval.read_text())
    declaration["declarations"][0]["certificate_policy"] = "COMPANY_TEST_VM_EXCEPTION"
    approval.write_text(json.dumps(declaration))
    reader = Reader(catalog)
    provider_values = {
        **reader.provider_values,
        POLICY_KEY: "true",
    }
    result = produce(
        reader=reader,
        catalog_path=catalog,
        declarations_path=approval,
        output=tmp_path / "proof",
        environment="synthetic",
        version_root=Path("/synthetic/runtime"),
        source_commit="a" * 40,
        state="STAGED",
        provider_values=provider_values,
    )
    values = json.loads(Path(result["output_path"]).read_text())
    validate_proof(
        {**values, **provider_values, POLICY_KEY: "false"},
        environment="synthetic",
        version_root=Path("/synthetic/runtime"),
        source_commit="a" * 40,
    )
