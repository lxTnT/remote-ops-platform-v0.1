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


def selected(tmp_path):
    secret = tmp_path / "directory-password"
    secret.write_bytes(b"  synthetic password with spaces  ")
    secret.chmod(0o600)
    ca = tmp_path / "directory-ca"
    ca.write_bytes(SYNTHETIC_CA_BUNDLE)
    ca.chmod(0o600)
    value = {
        **config.LDAP_DEFAULTS,
        "APP_LDAP_ENABLED": "true",
        "APP_LDAP_HOST": "directory.synthetic.invalid",
        "APP_LDAP_UPN_SUFFIX": "synthetic.invalid",
        "APP_LDAP_BASE_DN": "OU=synthetic,DC=synthetic,DC=invalid",
        "APP_LDAP_DIRECTORY_ID": str(uuid4()),
        "APP_LDAP_QUERY_USERNAME": "query@synthetic.invalid",
        "APP_LDAP_QUERY_PASSWORD_FILE": str(secret),
        "APP_LDAP_CA_FILE": str(ca),
    }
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


def test_enabled_old_facts_derive_exact_api_env_and_only_api_secrets(tmp_path):
    ldap = selected(tmp_path)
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
    for role in set(roles) - {"api"}:
        assert result[role] == roles[role]
    assert {x.compose_name for x in result["api"].secret_refs} & set(
        config.LDAP_SECRET_TARGETS
    ) == set(config.LDAP_SECRET_TARGETS)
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
