"""FE-013D configuration and Compose-consumer tests."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))

import runtime_release.config as config
from runtime_release.core import ReleaseError, canonical_bytes
from runtime_release.config import create_plan
from test_runtime_release_config import (
    actual_env_text,
    actual_values,
    revision,
    role_snapshots,
)


ONBOARDING_ENV = {
    "APP_RESOURCE_ONBOARDING_ENABLED": "true",
    "APP_RESOURCE_ONBOARDING_SOCKET_PATH": "/run/remote-ops-onboarding/control.sock",
    "RESOURCE_ONBOARDING_SOCKET_HOST_DIRECTORY": "/run/remote-ops-onboarding",
    "RESOURCE_ONBOARDING_SOCKET_GID": "1001",
}
SOCKET_TARGET = "/run/remote-ops-onboarding"


def _compose_text() -> str:
    return """services:
  api:
    image: synthetic/api:1
    environment:
      EXISTING: value
    volumes:
      - type: volume
        source: app-data
        target: /data
  frontend:
    image: synthetic/frontend:1
    environment: {}
"""


def _rendered_onboarding():
    return {
        "services": {
            "api": {
                "environment": {
                    "APP_RESOURCE_ONBOARDING_ENABLED": "true",
                    "APP_RESOURCE_ONBOARDING_SOCKET_PATH": SOCKET_TARGET
                    + "/control.sock",
                },
                "volumes": [
                    {
                        "type": "bind",
                        "source": ONBOARDING_ENV[
                            "RESOURCE_ONBOARDING_SOCKET_HOST_DIRECTORY"
                        ],
                        "target": SOCKET_TARGET,
                        "read_only": True,
                        "bind": {"create_host_path": False},
                    }
                ],
                "group_add": [ONBOARDING_ENV["RESOURCE_ONBOARDING_SOCKET_GID"]],
            },
            "frontend": {"environment": {}, "volumes": []},
        }
    }


def test_default_off_render_preserves_old_compose_and_env():
    values = actual_values()
    compose = _compose_text()
    example = Path(__file__).parents[2] / "deploy/p2-003/.env.example"
    assert config.parse_env(example)["APP_RESOURCE_ONBOARDING_ENABLED"] == "false"
    assert "APP_RESOURCE_ONBOARDING_ENABLED" not in config.parse_env(actual_env_text())
    assert config._onboarding_compose(compose, values | {"APP_RESOURCE_ONBOARDING_ENABLED": "false"}) == compose
    assert config._onboarding_compose(compose, values) == compose
    config._validate_onboarding_render(
        {"services": {"api": {"environment": {}, "volumes": []}}}, values
    )


def test_enabled_compose_is_api_only_fixed_mount_and_numeric_group():
    rendered = config._onboarding_compose(_compose_text(), ONBOARDING_ENV)
    assert (
        "APP_RESOURCE_ONBOARDING_SOCKET_PATH: /run/remote-ops-onboarding/control.sock"
        in rendered
    )
    assert "source: ${RESOURCE_ONBOARDING_SOCKET_HOST_DIRECTORY}" in rendered
    assert "target: /run/remote-ops-onboarding" in rendered
    assert "create_host_path: false" in rendered
    assert 'group_add: ["${RESOURCE_ONBOARDING_SOCKET_GID}"]' in rendered
    config._validate_onboarding_render(_rendered_onboarding(), ONBOARDING_ENV)


@pytest.mark.parametrize(
    "mutate",
    (
        lambda values: values.update(
            RESOURCE_ONBOARDING_SOCKET_HOST_DIRECTORY="/run/../unsafe"
        ),
        lambda values: values.update(
            APP_RESOURCE_ONBOARDING_SOCKET_PATH="/caller/defined.sock"
        ),
        lambda values: values.update(RESOURCE_ONBOARDING_SOCKET_GID="0"),
        lambda values: values.update(RESOURCE_ONBOARDING_SOCKET_GID="not-a-gid"),
    ),
)
def test_socket_binding_rejects_path_or_gid_drift(mutate):
    values = dict(ONBOARDING_ENV)
    mutate(values)
    with pytest.raises(ReleaseError, match="CONFIG_ONBOARDING_INVALID"):
        config._onboarding_socket(values)


@pytest.mark.parametrize(
    "mutate",
    (
        lambda rendered: rendered["services"]["frontend"].update(
            volumes=[
                {
                    "type": "bind",
                    "source": ONBOARDING_ENV[
                        "RESOURCE_ONBOARDING_SOCKET_HOST_DIRECTORY"
                    ],
                    "target": SOCKET_TARGET,
                }
            ]
        ),
        lambda rendered: rendered["services"]["api"]["volumes"][0].update(
            read_only=False
        ),
        lambda rendered: rendered["services"]["api"]["volumes"][0]["bind"].update(
            create_host_path=True
        ),
        lambda rendered: rendered["services"]["api"].update(group_add=["1002"]),
    ),
)
def test_render_validation_rejects_wrong_role_mount_rw_path_or_gid(mutate):
    rendered = _rendered_onboarding()
    mutate(rendered)
    expected = (
        "CONFIG_ONBOARDING_ROLE_VIOLATION"
        if "volumes" in rendered["services"]["frontend"]
        and rendered["services"]["frontend"]["volumes"]
        else "CONFIG_ONBOARDING_INVALID"
    )
    with pytest.raises(ReleaseError, match=expected):
        config._validate_onboarding_render(rendered, ONBOARDING_ENV)


def test_legacy_role_snapshot_serialization_is_byte_stable_without_group_add():
    legacy = config.RoleSnapshot.from_mapping(
        "api",
        {
            "environment": {"APP_DATABASE_HOST": "app-mysql"},
            "command": [],
            "user": None,
            "ports": [],
            "networks": [],
            "volumes": [],
        },
    ).to_mapping()
    assert "group_add" not in legacy
    assert canonical_bytes(
        config.RoleSnapshot.from_mapping("api", legacy).to_mapping()
    ) == canonical_bytes(legacy)

    with_groups = config.RoleSnapshot.from_mapping(
        "api", {**legacy, "group_add": ["1001"]}
    )
    assert with_groups.to_mapping()["group_add"] == ["1001"]


def test_canonical_compose_omits_false_create_host_path():
    rendered = _rendered_onboarding()
    rendered["services"]["api"]["volumes"][0]["bind"] = {}
    config._validate_onboarding_render(rendered, ONBOARDING_ENV)


def test_role_projection_changes_only_api_and_preserves_previous_groups():
    base = role_snapshots()
    projected = config._onboarding_roles(base, {}, ONBOARDING_ENV)
    assert projected["api"].environment["APP_RESOURCE_ONBOARDING_ENABLED"] == "true"
    assert (
        projected["api"].environment["APP_RESOURCE_ONBOARDING_SOCKET_PATH"]
        == SOCKET_TARGET + "/control.sock"
    )
    assert projected["api"].group_add == ("1001",)
    assert projected["api"].volumes[-1].target == SOCKET_TARGET
    assert projected["frontend"] == base["frontend"]


def test_create_plan_allows_enable_and_disable_without_role_identity_drift():
    base = revision(
        "base", **{**ONBOARDING_ENV, "APP_RESOURCE_ONBOARDING_ENABLED": "false"}
    )
    enabled_values = dict(base.values)
    enabled_values.update(ONBOARDING_ENV)
    enabled = config.ConfigRevision.from_values(
        "enabled",
        base.environment,
        base.source,
        enabled_values,
        role_values=base.role_values,
        capability_rules=base.capability_rules,
    )
    fields = tuple(sorted(ONBOARDING_ENV))
    enabled_plan = create_plan(base, enabled, allowed_fields=fields)
    assert set(enabled_plan.allowed_fields) == set(fields)

    disabled_values = dict(enabled.values)
    disabled_values["APP_RESOURCE_ONBOARDING_ENABLED"] = "false"
    disabled = config.ConfigRevision.from_values(
        "disabled",
        base.environment,
        base.source,
        disabled_values,
        role_values=base.role_values,
        capability_rules=base.capability_rules,
    )
    disable_plan = create_plan(
        enabled,
        disabled,
        allowed_fields=("APP_RESOURCE_ONBOARDING_ENABLED",),
    )
    assert disable_plan.allowed_fields == ("APP_RESOURCE_ONBOARDING_ENABLED",)


def test_real_compose_api_socket_projection(tmp_path):
    """Render the real deployment template with the installed Compose CLI."""
    import os
    from dataclasses import replace
    from pathlib import Path

    from test_runtime_release_config import Resolver, SOURCE, actual_env_text

    executable = os.environ.get("REMOTEOPS_TEST_COMPOSE")
    if not executable:
        pytest.skip("REMOTEOPS_TEST_COMPOSE is required for real Compose readback")
    renderer = config.SubprocessComposeRenderer(executable=executable)
    template = (
        Path(__file__).parents[2] / "deploy/p2-003/docker-compose.yml"
    ).read_text(encoding="utf-8")
    values = config.parse_env(actual_env_text())
    source = replace(SOURCE, version_root=str(tmp_path))
    actual = renderer.render_json(template, values, project_directory=str(tmp_path))
    roles = config.synthetic_role_snapshots_from_compose(actual, values)
    draft = config.import_actual(
        actual_env_text(), environment="synthetic", source=source, role_values=roles
    )
    target = {**draft.values, **ONBOARDING_ENV}
    expected = config.render_role_expectations(
        roles,
        base_values=draft.values,
        target_values=target,
        approved_fields=tuple(ONBOARDING_ENV),
    )
    rendered = config.build_compose_render(
        template,
        replace(draft, values=target, role_values=expected),
        renderer=renderer,
        source=source,
        capability_resolver=Resolver(),
        role_values=expected,
    )
    api = rendered.compose_json["services"]["api"]
    assert api["group_add"] == [ONBOARDING_ENV["RESOURCE_ONBOARDING_SOCKET_GID"]]
    config._validate_onboarding_render(rendered.compose_json, target)
    assert all(
        not any(v.get("target") == SOCKET_TARGET for v in role.get("volumes", []))
        for name, role in rendered.compose_json["services"].items()
        if name != "api"
    )
