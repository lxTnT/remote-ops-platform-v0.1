"""Fixed dependency, schema-consumer and public configuration closure."""
# ruff: noqa: E402 -- standalone tool tests resolve the repository package first.

import ast
import json
import os
from pathlib import Path
import shutil
import sys

import pytest

sys.path[:0] = [str(Path(__file__).parents[1]), str(Path(__file__).parent)]
from native_build.ldap_dependencies import validate_ldap_inputs
from runtime_release.config import (
    LDAP_DEFAULTS,
    LDAP_SOURCE_HASHES,
    LDAP_WORKER_POLICY_KEYS,
    SubprocessComposeRenderer,
    parse_env,
)
from runtime_release.schema_native import NativeSchemaTransition
from runtime_release.schema_versions import BACKEND_0026
from test_ldap_configuration import selected
import test_runtime_release_public_chain as public_chain

ROOT = Path(__file__).parents[2]


@pytest.mark.parametrize("mutation", ["none", "lock", "wheel", "license", "extra"])
def test_finite_offline_inputs_are_verified_before_build(tmp_path, mutation):
    backend = tmp_path / "backend"
    (backend / "app/auth").mkdir(parents=True)
    (backend / "app/auth/directory.py").write_text("# synthetic feature marker")
    shutil.copy2(ROOT / "backend/pyproject.toml", backend / "pyproject.toml")
    shutil.copy2(
        ROOT / "backend/ldap-dependencies.lock", backend / "ldap-dependencies.lock"
    )
    shutil.copytree(ROOT / "backend/ldap-wheelhouse", backend / "ldap-wheelhouse")
    if mutation == "lock":
        (backend / "ldap-dependencies.lock").write_text("ldap3==2.9.1\n")
    if mutation == "wheel":
        wheel = next((backend / "ldap-wheelhouse").glob("ldap3*.whl"))
        wheel.write_bytes(wheel.read_bytes() + b"changed")
    if mutation == "license":
        (backend / "ldap-wheelhouse/ldap3.LICENSE").write_text("changed")
    if mutation == "extra":
        (backend / "ldap-wheelhouse/extra.whl").write_bytes(b"extra")
    if mutation == "none":
        assert validate_ldap_inputs(backend)
    else:
        with pytest.raises(ValueError):
            validate_ldap_inputs(backend)


def test_host_and_backend_use_identical_ldap_schema_contract():
    source = (ROOT / "backend/app/auth_schema.py").read_text(encoding="utf-8")
    expected = next(x for x in ast.parse(source).body if isinstance(x, ast.FunctionDef))
    host = (ROOT / "deploy/p2-003/scripts/fe012-21-contract-preflight.sh").read_text(
        encoding="utf-8"
    )
    prefix = "def require_ldap_schema("
    blocks = host.split(prefix)[1:]
    assert len(blocks) == 2
    for block in blocks:
        raw = (
            prefix + block.split("def require_onboarding_schema", 1)[0]
        )
        assert ast.dump(ast.parse(raw).body[0], include_attributes=False) == ast.dump(
            expected, include_attributes=False
        )


def test_026_upgrade_digest_preserves_onboarding_and_historical_terminal_claims(
    tmp_path,
):
    probe = object.__new__(NativeSchemaTransition)
    probe.source_head = BACKEND_0026
    probe.directory = tmp_path
    queries = []

    def sql(query):
        queries.append(query)
        if "information_schema.COLUMNS" in query:
            return b"resource_onboarding_operations\tid\nauth_sessions\tid\n"
        return b"0\n" * len([q for q in query.split(";") if q.strip()])

    probe.sql = sql
    probe.mysql_argv = lambda query: [query]

    def run(args, timeout=120, stdout=None):
        stdout.write(b"synthetic preserved history\n")
        return b""

    probe.run = run
    assert "resource_onboarding_operations" in probe.data_digest()
    assert (
        "ldap_identity_states" in queries[0]
        and "resource_onboarding_operations" not in queries[0]
    )
    probe.assert_no_activity()
    assert (
        "l.id=c.lease_id" in queries[-1]
        and "'RELEASED','EXPIRED','FORCE_RELEASED'" in queries[-1]
    )
    assert (
        "active_reservation=1" in queries[-1]
        and "guacamole_maintenance_fence" in queries[-1]
    )


@pytest.mark.parametrize("mode", ["off", "starttls", "plain"])
@pytest.mark.skipif(
    os.name != "posix" or not os.getenv("REMOTEOPS_TEST_COMPOSE"),
    reason="owned Linux and actual Compose CLI required",
)
def test_public_import_prepare_plan_stage_readback_old_and_enabled(mode):
    enabled = mode != "off"
    fixture = public_chain.PublicProductionChainTests(
        "test_new_material_public_configuration_and_deployment_commit"
    )
    fixture.setUp()
    try:
        snapshot = json.loads(fixture.snapshot.read_bytes())
        if enabled:
            ldap = selected(fixture.root, None if mode == "starttls" else mode)
            snapshot["values"].update(ldap)
            fixture.snapshot.write_text(json.dumps(snapshot), encoding="utf-8")
        prepared = fixture.prepare()
        original = fixture.app.store.read_revision("r1")
        if enabled:
            assert {k: original.values[k] for k in LDAP_SOURCE_HASHES.values()} == {
                k: ldap[k] for k in LDAP_SOURCE_HASHES.values()
            }
            assert "APP_LDAP_UPN_SUFFIX" not in original.values
            assert "APP_LDAP_UPN_SUFFIX" not in original.role_values["api"].environment
        else:
            assert not set(original.values) & set(LDAP_DEFAULTS)
        stage = fixture.app.registry_root / "preparations" / prepared["operation_id"]
        env = parse_env((stage / ".env").read_text(encoding="utf-8"))
        rendered = SubprocessComposeRenderer(
            os.environ["REMOTEOPS_TEST_COMPOSE"]
        ).render_json(
            (stage / "docker-compose.yml").read_text(encoding="utf-8"),
            env,
            project_directory=str(fixture.target),
        )
        if enabled:
            assert (
                rendered["services"]["api"]["environment"][
                    "APP_LDAP_QUERY_PASSWORD_FILE"
                ]
                == "/run/secrets/ldap_query_password"
            )
            api_environment = rendered["services"]["api"]["environment"]
            assert "APP_LDAP_UPN_SUFFIX" not in env
            assert "APP_LDAP_UPN_SUFFIX" not in api_environment
            assert ("APP_LDAP_CA_FILE" in api_environment) == (mode == "starttls")
            assert ("ldap_ca" in rendered["secrets"]) == (mode == "starttls")
            assert api_environment.get("APP_LDAP_TRANSPORT") == (
                "plain" if mode == "plain" else None
            )
            # Publish through the real public facade with synthetic effects;
            # the resolver must consume its normal owner/current evidence.
            deploy_plan = fixture.root / "initial-deploy-plan.json"
            fixture.command(
                "deploy",
                "plan",
                "--target-revision",
                "r1",
                "--services",
                "api",
                "--output",
                str(deploy_plan),
            )
            fixture.command("deploy", "apply", "--plan", str(deploy_plan))
            snapshot["values"]["APP_LDAP_ENABLED"] = "false"
            fixture.snapshot.write_text(json.dumps(snapshot), encoding="utf-8")
            fixture.command(
                "config",
                "import",
                "--snapshot",
                str(fixture.snapshot),
                "--revision",
                "r2",
            )
            plan_path = fixture.root / "config-plan.json"
            fixture.command(
                "config",
                "plan",
                "--base-revision",
                "r1",
                "--target-revision",
                "r2",
                "--fields",
                "APP_LDAP_ENABLED",
                "--output",
                str(plan_path),
            )
            plan = json.loads(plan_path.read_bytes())
            assert plan["operation_plan"]["services"] == ["api", "revoke-worker"]
        for role, value in rendered["services"].items():
            ldap_environment = {
                key: item for key, item in value.get("environment", {}).items()
                if key.startswith("APP_LDAP_")
            }
            if role == "revoke-worker":
                assert ldap_environment == {
                    key: env.get(key) or LDAP_DEFAULTS[key] for key in LDAP_WORKER_POLICY_KEYS
                }
                assert {secret["source"] for secret in value.get("secrets", [])
                        if isinstance(secret, dict)}.isdisjoint({"ldap_ca", "ldap_query_password"})
                assert {"ldap_ca", "ldap_query_password"}.isdisjoint(
                    secret for secret in value.get("secrets", []) if isinstance(secret, str)
                )
            elif role != "api":
                assert not ldap_environment
        assert fixture.app.store.read_revision("r1") == original
    finally:
        fixture.doCleanups()
