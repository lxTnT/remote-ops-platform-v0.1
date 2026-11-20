"""Optional directory configuration, API-only role derivation and denial cases."""
# ruff: noqa: E402 -- standalone tool tests resolve the repository package first.

import sys
from pathlib import Path
from dataclasses import replace
from uuid import uuid4

import pytest

sys.path[:0] = [str(Path(__file__).parents[1]), str(Path(__file__).parent)]
from runtime_release import config
from runtime_release.core import ReleaseError
from test_runtime_release_config import (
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


def test_old_disabled_snapshot_retains_exact_roles_and_needs_no_files():
    draft = actual_draft()
    assert not set(draft.values) & set(config.LDAP_DEFAULTS)
    assert config._ldap_roles(draft.role_values, draft.values) == draft.role_values
    config.validate_ldap_configuration(draft.values, check_files=True)
    config.validate_ldap_configuration(
        {"APP_LDAP_ENABLED": "false", "APP_LDAP_CA_FILE": "missing"}, check_files=True
    )
    assert config.DEFAULT_SCHEMA.authoritative_expected_count == 113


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
    rendered = config._ldap_compose(text, target)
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
    assert config._ldap_compose(text, base) == text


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
