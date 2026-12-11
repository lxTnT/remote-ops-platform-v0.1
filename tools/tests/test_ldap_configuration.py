"""Directory configuration, role-local admission policy and denial cases."""
# ruff: noqa: E402 -- standalone tool tests resolve the repository package first.

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from dataclasses import replace
from uuid import uuid4

import pytest

sys.path[:0] = [str(Path(__file__).parents[1]), str(Path(__file__).parent)]
from runtime_release import config
from runtime_release.core import ReleaseError
from test_runtime_release_config import (
    FakeComposeAdapter,
    actual_draft,
    actual_values,
    revision,
    role_snapshots,
)
from test_runtime_release_legacy_compat_ca import SYNTHETIC_CA_BUNDLE


def selected(tmp_path, transport=None):
    secret = tmp_path / "directory-password"
    secret.write_bytes(b"  synthetic password with spaces  ")
    secret.chmod(0o600)
    value = {
        **{k: v for k, v in config.LDAP_DEFAULTS.items() if k != "APP_LDAP_TRANSPORT"},
        "APP_LDAP_ENABLED": "true",
        "APP_LDAP_HOST": "directory.synthetic.invalid",
        "APP_LDAP_UPN_SUFFIX": "synthetic.invalid",
        "APP_LDAP_BASE_DN": "OU=synthetic,DC=synthetic,DC=invalid",
        "APP_LDAP_DIRECTORY_ID": str(uuid4()),
        "APP_LDAP_QUERY_USERNAME": "query@synthetic.invalid",
        "APP_LDAP_QUERY_PASSWORD_FILE": str(secret),
    }
    if transport is not None:
        value["APP_LDAP_TRANSPORT"] = transport
    if transport != "plain":
        ca = tmp_path / "directory-ca"
        ca.write_bytes(SYNTHETIC_CA_BUNDLE)
        ca.chmod(0o600)
        value["APP_LDAP_CA_FILE"] = str(ca)
    return config.bind_ldap_source_fingerprints(value)


def without_self_service_declarations(template):
    return "".join(
        line for line in template.splitlines(keepends=True)
        if not line.lstrip().startswith(config.LDAP_SELF_SERVICE_KEY + ":")
    )


def test_old_disabled_snapshot_retains_exact_roles_and_needs_no_files():
    draft = actual_draft()
    assert not set(draft.values) & set(config.LDAP_DEFAULTS)
    assert config._ldap_roles(draft.role_values, draft.values) == draft.role_values
    config.validate_ldap_configuration(draft.values, check_files=True)
    config.validate_ldap_configuration(
        {"APP_LDAP_ENABLED": "false", "APP_LDAP_CA_FILE": "missing"}, check_files=True
    )
    assert config.DEFAULT_SCHEMA.authoritative_expected_count == 113


@pytest.mark.parametrize("transport", ["plain", "starttls"])
def test_direct_bind_projects_no_query_identity_or_password(tmp_path, transport):
    ldap = selected(tmp_path, transport)
    for key in (
        "APP_LDAP_QUERY_USERNAME", "APP_LDAP_QUERY_PASSWORD_FILE",
        "APP_LDAP_QUERY_PASSWORD_SOURCE_SHA256", "APP_LDAP_UPN_SUFFIX",
    ):
        ldap.pop(key, None)
    ldap.update(APP_LDAP_NETBIOS_DOMAIN="DEMO", APP_LDAP_RECHECK_SECONDS="0")
    config.validate_ldap_configuration(ldap, check_files=True)
    environment = config._ldap_environment(ldap)
    assert environment["APP_LDAP_ENABLED"] == "true"
    assert environment["APP_LDAP_NETBIOS_DOMAIN"] == "DEMO"
    assert not any("QUERY_" in key for key in environment)
    template = (Path(__file__).parents[2] / "deploy/p2-003/docker-compose.yml").read_text()
    compose = config._ldap_compose(template, ldap)
    assert "APP_LDAP_NETBIOS_DOMAIN" in compose and "ldap_query_password" not in compose
    assert ("ldap_ca" in compose) == (transport == "starttls")
    with pytest.raises(ReleaseError):
        config.validate_ldap_configuration({**ldap, "APP_LDAP_QUERY_USERNAME": "unexpected"})
    with pytest.raises(ReleaseError):
        config.validate_ldap_configuration({**ldap, "APP_LDAP_HOST": ""})
    with pytest.raises(ReleaseError):
        config._ldap_compose(template.replace(config.LDAP_DIRECT_BIND_MARKER, ""), ldap)


@pytest.mark.parametrize("transport", [None, "starttls", "plain"])
def test_enabled_old_facts_derive_exact_api_env_and_only_api_secrets(tmp_path, transport):
    ldap = selected(tmp_path, transport)
    required_names = {"ldap_query_password"} if transport == "plain" else set(config.LDAP_SECRET_TARGETS)
    base = actual_values()
    target = {**base, **ldap}
    config.validate_ldap_configuration(target, check_files=True)
    roles = role_snapshots()
    result = config.render_role_expectations(
        roles, base_values=base, target_values=target, approved_fields=tuple(ldap)
    )
    assert result["api"].environment["APP_LDAP_ENABLED"] == "true"
    assert (
        result["api"].environment["APP_LDAP_QUERY_PASSWORD_FILE"]
        == "/run/secrets/ldap_query_password"
    )
    assert result["api"].environment.get("APP_LDAP_TRANSPORT") == transport
    for role in set(roles) - {"api"}:
        assert result[role] == roles[role]
    assert {x.compose_name for x in result["api"].secret_refs} & set(
        config.LDAP_SECRET_TARGETS
    ) == required_names
    disabled = config._ldap_roles(result, base)
    assert disabled == roles
    text = (
        Path(__file__)
        .parents[2]
        .joinpath("deploy/p2-003/docker-compose.yml")
        .read_text(encoding="utf-8")
    )
    historical_template = text.replace(config.LDAP_DIRECTORY_LOOKUP_MARKER + "\n", "")
    rendered = config._ldap_compose(historical_template, target)
    assert config.LDAP_LEGACY_SUFFIX + ": " in rendered
    assert (
        'APP_LDAP_QUERY_PASSWORD_FILE: "/run/secrets/ldap_query_password"' in rendered
    )
    assert (
        'ldap_query_password: {file: "${APP_LDAP_QUERY_PASSWORD_FILE:?set APP_LDAP_QUERY_PASSWORD_FILE}"}'
        in rendered
    )
    assert ("APP_LDAP_TRANSPORT:" in rendered) == (transport is not None)
    assert ("ldap_ca:" in rendered) == (transport != "plain")
    assert ("APP_LDAP_CA_FILE:" in rendered) == (transport != "plain")
    assert config._ldap_compose(text, base) == without_self_service_declarations(text)


def test_self_service_configuration_requires_enforced_scope_and_qualified_material(tmp_path):
    target = {
        **selected(tmp_path, "plain"),
        "APP_LDAP_SELF_SERVICE_ENABLED": "true",
        config.HOSPITAL_ACCESS_KEY: "true",
    }
    target.pop(config.LDAP_LEGACY_SUFFIX)
    for change in (
        {config.HOSPITAL_ACCESS_KEY: "false"}, {"APP_LDAP_ENABLED": "false"},
        {"APP_LDAP_SELF_SERVICE_ENABLED": "unknown"},
    ):
        with pytest.raises(ReleaseError, match="CONFIG_LDAP_ADMISSION_INVALID"):
            config.validate_ldap_configuration({**target, **change}, check_files=False)
    config.validate_ldap_configuration(target, check_files=True)
    roles = config._ldap_roles(role_snapshots(), target)
    key = config.LDAP_SELF_SERVICE_KEY
    assert roles["api"].environment[key] == target[key]
    assert all(key not in v.environment for role, v in roles.items() if role != "api")
    template = Path(__file__).parents[2].joinpath("deploy/p2-003/docker-compose.yml").read_text(
        encoding="utf-8"
    )
    assert "APP_LDAP_SELF_SERVICE_ENABLED:" in config._ldap_compose(template, target)
    with pytest.raises(ReleaseError, match="CONFIG_LDAP_ADMISSION_MATERIAL_UNSUPPORTED"):
        config._ldap_compose(without_self_service_declarations(template), target)


def test_directory_lookup_import_removes_only_retired_api_field(tmp_path):
    key = config.LDAP_LEGACY_SUFFIX
    source_values = {**actual_values(), **selected(tmp_path, "plain")}
    source_roles = config._ldap_roles(role_snapshots(), source_values)
    source_api = source_roles["api"]
    marker = {"ldap_login_lookup": config.LDAP_DIRECTORY_LOOKUP}
    target, roles = config.project_ldap_login_config(marker, source_values, source_roles)
    assert target == {k: v for k, v in source_values.items() if k != key}
    assert roles == {**source_roles, "api": replace(
        source_api, environment={k: v for k, v in source_api.environment.items() if k != key}
    )}
    assert source_values[key] == source_api.environment[key] == "synthetic.invalid"
    assert config.project_ldap_login_config({}, source_values, source_roles) == (source_values, source_roles)
    assert config.project_ldap_login_config(marker, target, roles) == (target, roles)
    template = Path(__file__).parents[2].joinpath("deploy/p2-003/docker-compose.yml").read_text(encoding="utf-8")
    legacy = template.replace(config.LDAP_DIRECTORY_LOOKUP_MARKER + "\n", "")
    with pytest.raises(ReleaseError, match="CONFIG_LDAP_SUFFIX_OBSOLETE"):
        config._ldap_compose(template, source_values)
    with pytest.raises(ReleaseError, match="CONFIG_LDAP_INVALID"):
        config._ldap_compose(legacy, target)
    assert key not in config._ldap_compose(template, target)
    assert config._ldap_roles(roles, target) == roles
    assert key in config._ldap_compose(legacy, source_values)


def test_global_field_authorization_still_required_and_old_role_identity_not_rewritten(
    tmp_path,
):
    ldap = selected(tmp_path)
    base = revision("base")
    target = revision("target", **ldap)
    with pytest.raises(ReleaseError, match="CONFIG_PLAN_FIELD_UNAUTHORIZED"):
        config.create_plan(base, target, allowed_fields=("APP_LDAP_ENABLED",))
    plan = config.create_plan(base, target, allowed_fields=tuple(ldap))
    assert set(plan.allowed_fields) == set(ldap)
    altered = replace(
        target, role_values=config._ldap_roles(target.role_values, target.values)
    )
    # The derived extension doesn't grant an arbitrary command/port/role exemption.
    config.create_plan(base, altered, allowed_fields=tuple(ldap))
    api = replace(altered.role_values["api"], command=("synthetic-unapproved-command",))
    with pytest.raises(ReleaseError, match="CONFIG_ROLE_IDENTITY_MISMATCH"):
        config.create_plan(
            base,
            replace(altered, role_values={**altered.role_values, "api": api}),
            allowed_fields=tuple(ldap),
        )


@pytest.mark.parametrize(
    "change",
    [
        {"APP_LDAP_HOST": "ldap://directory.synthetic.invalid"},
        {"APP_LDAP_DIRECTORY_ID": ""},
        {"APP_LDAP_BASE_DN": "bad\nDN"},
        {"APP_LDAP_QUERY_PASSWORD_FILE": "relative"},
        {"APP_LDAP_REQUEST_TIMEOUT_SECONDS": "21"},
        {"APP_LDAP_RECHECK_SECONDS": "901"},
        {"APP_LDAP_CONNECT_TIMEOUT_SECONDS": "0"},
        {"APP_LDAP_LOGIN_MAX_ATTEMPTS": "0"},
        {"APP_LOCAL_PASSWORD_ENABLED": "false"},
        {"APP_LDAP_TRANSPORT": "PLAIN"},
        {"APP_LDAP_TRANSPORT": ""},
    ],
)
def test_bad_enabled_configuration_rejected_without_directory_request(tmp_path, change):
    with pytest.raises(ReleaseError, match="CONFIG_LDAP_INVALID"):
        config.validate_ldap_configuration({**selected(tmp_path), **change})


def test_secret_contents_are_not_trimmed_and_invalid_ca_rejected(tmp_path):
    value = selected(tmp_path)
    raw = config.read_runtime_secret(
        Path(value["APP_LDAP_QUERY_PASSWORD_FILE"]),
        logical_name="ldap_query_password",
        role="api",
        target="/run/secrets/ldap_query_password",
    )
    assert raw == b"  synthetic password with spaces  "
    Path(value["APP_LDAP_CA_FILE"]).write_bytes(b"not a certificate")
    with pytest.raises(ReleaseError, match="CONFIG_LDAP_INVALID"):
        config.validate_ldap_configuration(value, check_files=True)
    # Rebind the now-invalid bytes to test CA validation independently of
    # source drift, rather than passing only through the fingerprint guard.
    value.pop("APP_LDAP_CA_SOURCE_SHA256")
    value = config.bind_ldap_source_fingerprints(value)
    with pytest.raises(ReleaseError, match="CONFIG_LDAP_INVALID"):
        config.validate_ldap_configuration(value, check_files=True)


def test_password_rotation_requires_new_import_and_source_field_authorization(tmp_path):
    value = selected(tmp_path)
    base = revision("base", **value)
    Path(value["APP_LDAP_QUERY_PASSWORD_FILE"]).write_bytes(
        b" changed synthetic bytes "
    )
    with pytest.raises(ReleaseError, match="CONFIG_LDAP_INVALID"):
        config.validate_ldap_configuration(value, check_files=True)
    value.pop("APP_LDAP_QUERY_PASSWORD_SOURCE_SHA256")
    rotated = config.bind_ldap_source_fingerprints(value)
    target = revision("rotated", **rotated)
    with pytest.raises(ReleaseError, match="CONFIG_PLAN_FIELD_UNAUTHORIZED"):
        config.create_plan(
            base, target, allowed_fields=("APP_LDAP_QUERY_PASSWORD_SOURCE_SHA256",)
        )
    plan = config.create_plan(
        base, target, allowed_fields=("APP_LDAP_QUERY_PASSWORD_FILE",)
    )
    assert "APP_LDAP_QUERY_PASSWORD_SOURCE_SHA256" in plan.allowed_fields


def test_ldap_secret_reference_cannot_be_given_to_other_roles():
    with pytest.raises(ReleaseError, match="SECRET_ROLE_VIOLATION"):
        config.SecretReference.from_value("sync-worker", "ldap_query_password")


@pytest.mark.parametrize(
    "stale_ca",
    [
        {"APP_LDAP_CA_FILE": "/synthetic/ldap-ca.pem"},
        {"APP_LDAP_CA_SOURCE_SHA256": "a" * 64},
    ],
)
def test_plain_does_not_allow_stale_ca_source_or_hash(tmp_path, stale_ca):
    values = {**selected(tmp_path, "plain"), **stale_ca}
    with pytest.raises(ReleaseError, match="CONFIG_LDAP_INVALID"):
        config.bind_ldap_source_fingerprints(values)
    with pytest.raises(ReleaseError, match="CONFIG_LDAP_INVALID"):
        config.validate_ldap_configuration(values, check_files=True)


def test_transport_change_requires_explicit_approval_and_new_secret_projection(tmp_path):
    old = selected(tmp_path)
    new = {**old, "APP_LDAP_TRANSPORT": "plain"}
    del new["APP_LDAP_CA_FILE"]
    del new["APP_LDAP_CA_SOURCE_SHA256"]
    # Preserve the old shape of an existing enabled revision and switch only the
    # explicit transport and CA fields. A new transport cannot piggyback on a CA edit.
    base = revision("base", **old)
    plain = revision("plain", **new)
    with pytest.raises(ReleaseError, match="CONFIG_PLAN_FIELD_UNAUTHORIZED"):
        config.create_plan(base, plain, allowed_fields=("APP_LDAP_CA_FILE",))
    plan = config.create_plan(
        base, plain, allowed_fields=("APP_LDAP_TRANSPORT", "APP_LDAP_CA_FILE")
    )
    assert set(plan.allowed_fields) == {
        "APP_LDAP_TRANSPORT", "APP_LDAP_CA_FILE", "APP_LDAP_CA_SOURCE_SHA256"
    }
    old_roles = config._ldap_roles(base.role_values, base.values)
    plain_roles = config.render_role_expectations(
        old_roles, base_values=base.values, target_values=plain.values,
        approved_fields=plan.allowed_fields,
    )
    assert "APP_LDAP_CA_FILE" not in plain_roles["api"].environment
    assert "ldap_ca" not in plain_roles["api"].allowed_secrets
    back = config.create_plan(
        plain, base, allowed_fields=("APP_LDAP_TRANSPORT", "APP_LDAP_CA_FILE")
    )
    assert config.render_role_expectations(
        plain_roles, base_values=plain.values, target_values=base.values,
        approved_fields=back.allowed_fields,
    ) == old_roles


def test_plain_readback_rejects_extra_ca_definition_or_non_api_secret(tmp_path):
    values = selected(tmp_path, "plain")
    model = {
        "services": {
            "api": {
                "environment": config._ldap_environment(values),
                "secrets": ["ldap_query_password"],
            },
            "sync-worker": {},
        },
        "secrets": {"ldap_query_password": {"file": values["APP_LDAP_QUERY_PASSWORD_FILE"]}},
    }
    config._validate_ldap_render(model, values)
    model["secrets"]["ldap_ca"] = {"file": "/synthetic/ca.pem"}
    with pytest.raises(ReleaseError, match="CONFIG_LDAP_INVALID"):
        config._validate_ldap_render(model, values)
    model["secrets"].pop("ldap_ca")
    model["services"]["sync-worker"]["secrets"] = ["ldap_query_password"]
    with pytest.raises(ReleaseError, match="SECRET_ROLE_VIOLATION"):
        config._validate_ldap_render(model, values)



def test_worker_policy_is_full_and_explicit_in_the_versioned_template():
    template = (
        Path(__file__).parents[2] / "deploy/p2-003/docker-compose.yml"
    ).read_text(encoding="utf-8")
    assert config._ldap_worker_template_policy(template)
    assert config._ldap_compose(template, {}) == without_self_service_declarations(template)

    # Remove exactly the three explicit opt-in fields to model an old release.
    worker_declarations = [
        line for line in template.splitlines(keepends=True)
        if line.strip().split(":", 1)[0] in config.LDAP_WORKER_POLICY_KEYS
    ]
    historical = without_self_service_declarations(template)
    for declaration in worker_declarations:
        historical = historical.replace(declaration, "", 1)
    assert not config._ldap_worker_template_policy(historical)
    assert config._ldap_compose(historical, {}) == historical

    with pytest.raises(ReleaseError, match="CONFIG_LDAP_INVALID"):
        config._ldap_compose(template.replace(worker_declarations[0], "", 1), {})
    wrong_source = template.replace(
        "      APP_LDAP_ENABLED: ${APP_LDAP_ENABLED:-false}\n",
        "      APP_LDAP_ENABLED: true\n",
        1,
    )
    with pytest.raises(ReleaseError, match="CONFIG_LDAP_INVALID"):
        config._ldap_compose(wrong_source, {})


@pytest.mark.parametrize("enabled", [False, True])
def test_revocation_worker_receives_only_shared_admission_policy(tmp_path, enabled):
    values = {**actual_values(), **selected(tmp_path, "plain")}
    values["APP_LDAP_ENABLED"] = "true" if enabled else "false"
    values["APP_LDAP_RECHECK_SECONDS"] = "120"
    expected = {
        "APP_LDAP_ENABLED": values["APP_LDAP_ENABLED"],
        "APP_LDAP_DIRECTORY_ID": values["APP_LDAP_DIRECTORY_ID"],
        "APP_LDAP_RECHECK_SECONDS": "120",
    }

    roles = role_snapshots()
    latest = config._ldap_roles(roles, values, worker_policy=True)
    worker = latest["revoke-worker"]
    assert worker.environment == {**roles["revoke-worker"].environment, **expected}
    assert config._ldap_worker_environment({**values, "APP_LDAP_ENABLED": enabled}) == expected
    assert worker.secret_refs == roles["revoke-worker"].secret_refs
    assert worker.allowed_secrets == roles["revoke-worker"].allowed_secrets
    assert config._ldap_roles(latest, values, worker_policy=False)["revoke-worker"] == (
        roles["revoke-worker"]
    )

    other_directory = str(uuid4())
    updated = config.render_role_expectations(
        latest, base_values=values,
        target_values={**values, "APP_LDAP_DIRECTORY_ID": other_directory},
        approved_fields=("APP_LDAP_DIRECTORY_ID",),
    )["revoke-worker"]
    assert updated.environment["APP_LDAP_DIRECTORY_ID"] == other_directory

    model = {
        "services": {
            "api": {"environment": config._ldap_environment(values)},
            "revoke-worker": {"environment": expected},
        },
        "secrets": {},
    }
    if enabled:
        model["secrets"]["ldap_query_password"] = {"file": values["APP_LDAP_QUERY_PASSWORD_FILE"]}
        model["services"]["api"]["secrets"] = ["ldap_query_password"]
    config._validate_ldap_render(model, values, worker_policy=True)

    model["services"]["revoke-worker"]["environment"] = dict(
        expected, APP_LDAP_RECHECK_SECONDS="900"
    )
    with pytest.raises(ReleaseError, match="CONFIG_LDAP_INVALID"):
        config._validate_ldap_render(model, values, worker_policy=True)

    model["services"]["revoke-worker"]["environment"] = dict(
        expected, APP_LDAP_HOST="directory.synthetic.invalid"
    )
    with pytest.raises(ReleaseError, match="SECRET_ROLE_VIOLATION"):
        config._validate_ldap_render(model, values, worker_policy=True)

    model["services"]["revoke-worker"]["environment"] = expected
    model["services"]["revoke-worker"]["secrets"] = ["ldap_query_password"]
    with pytest.raises(ReleaseError, match="SECRET_ROLE_VIOLATION"):
        config._validate_ldap_render(model, values, worker_policy=True)



def test_release_render_binds_worker_readback_to_the_selected_template():
    template = "services:\n  revoke-worker:\n    environment:\n"
    fields = "".join(
        "      " + key + ": ${" + key + ":-" + config.LDAP_DEFAULTS[key] + "}\n"
        for key in sorted(config.LDAP_WORKER_POLICY_KEYS)
    )
    values = actual_values()
    values.pop(config.CONTROLLED_CAPABILITY_KEY, None)
    worker_env = config._ldap_worker_environment(values)
    model = {"services": {"revoke-worker": {"environment": worker_env}}}
    result = config.build_compose_render(
        template + fields, values, renderer=FakeComposeAdapter(model), schema=None
    )
    assert result.compose_json == model
    with pytest.raises(ReleaseError, match="SECRET_ROLE_VIOLATION"):
        config.build_compose_render(
            template, values, renderer=FakeComposeAdapter(model), schema=None
        )
    with pytest.raises(ReleaseError, match="CONFIG_LDAP_INVALID"):
        config.build_compose_render(
            template + fields, values,
            renderer=FakeComposeAdapter({"services": {"revoke-worker": {}}}), schema=None,
        )



@pytest.fixture
def historical_ldap_material(tmp_path, monkeypatch):
    root = tmp_path / config.LDAP_REVOKE_COMPAT_VERSION
    (root / "templates").mkdir(parents=True)
    template = "services:\n  revoke-worker:\n    environment:\n      WORKER: fixed\n"
    version = {
        "product_version": root.name, "layout": "flat-v2", "schema_version": 2,
        "source_commit": config.LDAP_REVOKE_COMPAT_SOURCE,
    }
    files = {
        "VERSION.json": json.dumps(version).encode("ascii"),
        "SOURCE-COMMIT.txt": (config.LDAP_REVOKE_COMPAT_SOURCE + "\n").encode("ascii"),
        "templates/docker-compose.yml": template.encode("ascii"),
    }
    for name, raw in files.items():
        (root / name).write_bytes(raw)
    (root / "MANIFEST-SHA256.txt").write_text(
        "".join(f"{config.sha256(raw)}  {name}\n" for name, raw in files.items()),
        encoding="ascii",
    )
    monkeypatch.setattr(
        config, "_LDAP_REVOKE_COMPAT_TEMPLATE", config.sha256(files["templates/docker-compose.yml"])
    )
    source = config.SourceIdentity(
        str(root), config.LDAP_REVOKE_COMPAT_SOURCE, config.sha256(config.canonical_bytes(version))
    )
    return source, template


def test_historical_ldap_policy_plan_is_only_default_materialization_or_omission(historical_ldap_material):
    source, _template = historical_ldap_material
    base = replace(revision("base"), source=source)
    field = config.LDAP_REVOKE_POLICY_FIELD
    opt_in = replace(base, revision="opted-in", values={**base.values, field: "300"})
    assert config.create_plan(base, opt_in, allowed_fields=(field,)).target_revision == "opted-in"
    assert config.create_plan(opt_in, base, allowed_fields=(field,)).target_revision == "base"

    with pytest.raises(ReleaseError, match="CONFIG_LDAP_REVOKE_COMPAT_SCOPE_INVALID"):
        config.create_plan(
            base,
            replace(opt_in, values={**opt_in.values, "APP_LOG_LEVEL": "DEBUG"}),
            allowed_fields=(field, "APP_LOG_LEVEL"),
        )
    with pytest.raises(ReleaseError, match="CONFIG_LDAP_REVOKE_COMPAT_SCOPE_INVALID"):
        config.create_plan(
            base, replace(opt_in, values={**opt_in.values, field: "301"}), allowed_fields=(field,)
        )
    with pytest.raises(ReleaseError, match="CONFIG_LDAP_REVOKE_COMPAT_SCOPE_INVALID"):
        config.create_plan(base, opt_in, allowed_fields=(field,), current_values=opt_in.values)


def test_historical_ldap_policy_render_does_not_use_unsealed_template(historical_ldap_material):
    source, template = historical_ldap_material
    field = config.LDAP_REVOKE_POLICY_FIELD
    # A disabled historical installation still renders a dormant worker policy.
    values = {**actual_values(), field: "300"}
    values.pop(config.CONTROLLED_CAPABILITY_KEY, None)
    expected = config._ldap_worker_environment(values)
    renderer = FakeComposeAdapter({"services": {"revoke-worker": {"environment": expected}}})
    rendered = config.build_compose_render(template, values, renderer=renderer, schema=None, source=source)
    assert rendered.compose_json["services"]["revoke-worker"]["environment"] == expected
    assert "      APP_LDAP_ENABLED: ${APP_LDAP_ENABLED:-false}" in rendered.compose_text
    assert template == (Path(source.version_root) / "templates/docker-compose.yml").read_text()

    off = dict(values)
    off.pop(field)
    rolled_back = config.build_compose_render(
        template, off, renderer=FakeComposeAdapter({"services": {"revoke-worker": {}}}),
        schema=None, source=source,
    )
    assert rolled_back.compose_text == template
    with pytest.raises(ReleaseError, match="CONFIG_LDAP_REVOKE_COMPAT_MATERIAL_INVALID"):
        config.build_compose_render(template + "# drift\n", values, renderer=renderer,
                                    schema=None, source=source)
    with pytest.raises(ReleaseError, match="CONFIG_LDAP_REVOKE_COMPAT_MATERIAL_INVALID"):
        config.build_compose_render(template, values, renderer=renderer, schema=None,
                                    source=replace(source, material_digest="0" * 64))

    artifact = Path(source.version_root) / "templates/docker-compose.yml"
    artifact.write_bytes(template.encode("ascii") + b"# drift\n")
    with pytest.raises(ReleaseError, match="CONFIG_LDAP_REVOKE_COMPAT_MATERIAL_INVALID"):
        config.build_compose_render(template, values, renderer=renderer, schema=None, source=source)



def test_historical_ldap_policy_completion_seals_effective_role(
    historical_ldap_material, tmp_path, monkeypatch
):
    from runtime_release.application import RuntimeApplication
    from runtime_release.c2_producer import DockerSourceReader

    source, _template = historical_ldap_material
    values = {**actual_values(), **selected(tmp_path, "plain")}
    field = config.LDAP_REVOKE_POLICY_FIELD
    values.pop(field, None)
    base = SimpleNamespace(values=values, source=source)
    target = SimpleNamespace(values={**values, field: "300"})
    plan = SimpleNamespace(
        kind="config", metadata={"config_plan": {"allowed_fields": [field]}},
        services=("revoke-worker",), need_drain=(), project="synthetic", base_revision="base",
        source_commit=source.source_commit,
    )
    app = RuntimeApplication.__new__(RuntimeApplication)
    app.store = SimpleNamespace(read_revision=lambda revision: base)
    env = config._ldap_worker_environment(target.values)
    labels = {
        "com.docker.compose.project.working_dir": source.version_root,
        "org.opencontainers.image.revision": source.source_commit,
    }
    rows = {
        role: {"Id": role, "Image": "same-image", "State": {"StartedAt": "synthetic"},
               "Config": {"Labels": labels, "Env": [f"{key}={value}" for key, value in env.items()]}}
        for role in ("api", "revoke-worker")
    }
    monkeypatch.setattr(DockerSourceReader, "service", lambda self, role: rows[role])
    receipt = app._completion_ldap_revoke_policy(plan, target, Path(source.version_root))
    assert receipt == {
        "worker_id": "revoke-worker", "image_id": "same-image", "started_at": "synthetic",
        "policy_sha256": config.sha256(config.canonical_bytes(env)),
    }
    rows["revoke-worker"]["Config"]["Env"].append("APP_LDAP_QUERY_PASSWORD_FILE=/run/forbidden")
    with pytest.raises(ReleaseError, match="CONFIG_LDAP_REVOKE_COMPAT_LIVE_MISMATCH"):
        app._completion_ldap_revoke_policy(plan, target, Path(source.version_root))
    rows["revoke-worker"]["Config"]["Env"].pop()

    app.store = SimpleNamespace(read_revision=lambda revision: SimpleNamespace(
        values=target.values, source=source
    ))
    rows["revoke-worker"]["Config"]["Env"] = []
    receipt = app._completion_ldap_revoke_policy(plan, base, Path(source.version_root))
    assert receipt["policy_sha256"] == config.sha256(config.canonical_bytes({}))
