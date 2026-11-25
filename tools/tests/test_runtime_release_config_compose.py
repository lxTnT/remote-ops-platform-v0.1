from __future__ import annotations

import importlib.util
import json
import os
import sys
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pytest


TOOLS = Path(__file__).parents[1]
TESTS = Path(__file__).parent
ROOT = TOOLS.parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

from runtime_release.config import (  # noqa: E402
    COLLABORATION_ENABLED_KEY,
    COLLABORATION_ROLE_KEYS,
    COLLABORATION_FILES_KEY,
    COLLABORATION_FILES_ROLE_KEY,
    GUACD_IMAGE_KEY,
    HOSPITAL_ACCESS_KEY,
    HOSPITAL_ACCESS_ROLE_KEYS,
    STOCK_GUACD_IMAGE,
    CONTROLLED_CAPABILITY_KEY,
    DEFAULT_SCHEMA,
    SubprocessComposeRenderer,
    RoleSnapshot,
    _collaboration_roles,
    _collaboration_file_roles,
    _hospital_access_roles,
    build_compose_render,
    decode_compose_serialized_value,
    import_actual,
    map_database_clients,
    parse_env,
    render_role_expectations,
    synthetic_role_snapshots_from_compose,
    validate_role_database_snapshot,
)
from runtime_release.core import ReleaseError  # noqa: E402
from test_runtime_release_config import (  # noqa: E402
    SOURCE,
    actual_env_text,
)


@pytest.mark.parametrize("enabled", ["false", "true"])
def test_collaboration_role_projection_from_existing_snapshot(enabled):
    compose = (ROOT / "deploy/p2-003/docker-compose.yml").read_text(encoding="utf-8")
    roles = {role: RoleSnapshot(role, {}) for role in COLLABORATION_ROLE_KEYS}
    services = {role: {"environment": {key: enabled}} for role, key in COLLABORATION_ROLE_KEYS.items()}
    values = {"BROWSER_TRANSPORT_MODE": "https"}
    if enabled == "true":
        values[COLLABORATION_ENABLED_KEY] = enabled
    result = _collaboration_roles(roles, {"services": services}, compose, values)
    assert {role: dict(snapshot.environment) for role, snapshot in result.items()} == {
        role: {key: enabled} for role, key in COLLABORATION_ROLE_KEYS.items()
    }
    services["gateway"]["environment"].clear()
    with pytest.raises(ReleaseError, match="CONFIG_COLLABORATION_INVALID"):
        _collaboration_roles(roles, {"services": services}, compose, values)
    if enabled == "true":
        services["gateway"]["environment"][COLLABORATION_ROLE_KEYS["gateway"]] = enabled
        with pytest.raises(ReleaseError, match="CONFIG_COLLABORATION_INVALID"):
            _collaboration_roles(roles, {"services": services}, compose, {**values, "BROWSER_TRANSPORT_MODE": "http"})


def test_hospital_access_requires_one_matching_value_across_consumers():
    compose = (ROOT / "deploy/p2-003/docker-compose.yml").read_text(encoding="utf-8")
    roles = {role: RoleSnapshot(role, {}) for role in HOSPITAL_ACCESS_ROLE_KEYS}
    services = {
        role: {"environment": {key: "true"}} for role, key in HOSPITAL_ACCESS_ROLE_KEYS.items()
    }
    values = {HOSPITAL_ACCESS_KEY: "true", "BROWSER_TRANSPORT_MODE": "https"}
    result = _hospital_access_roles(roles, {"services": services}, compose, values)
    assert {role: dict(item.environment) for role, item in result.items()} == {
        role: {key: "true"} for role, key in HOSPITAL_ACCESS_ROLE_KEYS.items()
    }
    with pytest.raises(ReleaseError, match="CONFIG_HOSPITAL_ACCESS_INVALID"):
        _hospital_access_roles(roles, {"services": services}, compose, {
            **values, "BROWSER_TRANSPORT_MODE": "http",
        })
    services["revoke-worker"]["environment"]["APP_HOSPITAL_ACCESS_ENFORCED"] = "false"
    with pytest.raises(ReleaseError, match="CONFIG_HOSPITAL_ACCESS_INVALID"):
        _hospital_access_roles(roles, {"services": services}, compose, values)


def test_hospital_access_is_recognized_by_role_snapshot_validation():
    values = {
        **parse_env(actual_env_text()),
        HOSPITAL_ACCESS_KEY: "true",
        "BROWSER_TRANSPORT_MODE": "https",
    }
    roles = {
        item.client: RoleSnapshot(item.client, {}, database_client=item)
        for item in map_database_clients(values)
    }
    for role, key in HOSPITAL_ACCESS_ROLE_KEYS.items():
        roles[role] = replace(roles[role], environment={key: "true"})
    validate_role_database_snapshot(values, roles)


def test_collaboration_files_requires_versioned_guacd_and_both_backend_roles():
    compose = (ROOT / "deploy/p2-003/docker-compose.yml").read_text(encoding="utf-8")
    role_key = COLLABORATION_FILES_ROLE_KEY
    roles = {role: RoleSnapshot(role, {}) for role in ("api", "revoke-worker")}
    image = "remote-ops/guacd:v0.18.1-rc.1"
    values = {
        "API_IMAGE": "remote-ops/api:v0.18.1-rc.1",
        GUACD_IMAGE_KEY: image,
        COLLABORATION_FILES_KEY: "true",
    }
    services = {
        "api": {"environment": {role_key: "true"}},
        "revoke-worker": {"environment": {role_key: "true"}},
        "guacd": {"image": image},
    }
    projected = _collaboration_file_roles(roles, {"services": services}, compose, values)
    assert all(snapshot.environment[role_key] == "true" for snapshot in projected.values())
    with pytest.raises(ReleaseError, match="CONFIG_COLLABORATION_FILES_INVALID"):
        _collaboration_file_roles(roles, {"services": services}, compose, {
            **values, GUACD_IMAGE_KEY: STOCK_GUACD_IMAGE,
        })
    services["revoke-worker"]["environment"].clear()
    with pytest.raises(ReleaseError, match="CONFIG_COLLABORATION_FILES_INVALID"):
        _collaboration_file_roles(roles, {"services": services}, compose, values)


def test_historical_collaboration_compose_removes_file_capability_projection():
    roles = {
        "api": RoleSnapshot("api", {COLLABORATION_FILES_ROLE_KEY: "true"}),
        "revoke-worker": RoleSnapshot("revoke-worker", {COLLABORATION_FILES_ROLE_KEY: "true"}),
    }
    rendered = {"services": {"api": {}, "revoke-worker": {}, "guacd": {"image": STOCK_GUACD_IMAGE}}}
    projected = _collaboration_file_roles(roles, rendered, "historical", {})
    assert all(COLLABORATION_FILES_ROLE_KEY not in snapshot.environment
               for snapshot in projected.values())


class ComposeReadbackGateTests(unittest.TestCase):
    def test_real_compose_config_readback_uses_full_actual_fixture(self) -> None:
        executable = os.environ.get("REMOTEOPS_TEST_COMPOSE")
        if not executable:
            self.skipTest(
                "PENDING resource: REMOTEOPS_TEST_COMPOSE approved existing Compose CLI binary is unset"
            )
        if not Path(executable).is_file():
            self.skipTest(
                "PENDING resource: REMOTEOPS_TEST_COMPOSE approved existing Compose CLI binary is unavailable"
            )

        compose_path = ROOT / "deploy" / "p2-003" / "docker-compose.yml"
        compose_text = compose_path.read_text(encoding="utf-8")
        fixture_text = actual_env_text()
        with TemporaryDirectory(prefix="remoteops-version-") as project_root:
            source = replace(SOURCE, version_root=project_root)
            baseline_env = parse_env(fixture_text, schema=DEFAULT_SCHEMA)
            baseline_renderer = SubprocessComposeRenderer(executable=executable)
            baseline_json = baseline_renderer.render_json(
                compose_text,
                baseline_env,
                project_directory=project_root,
            )
            baseline_roles = synthetic_role_snapshots_from_compose(
                baseline_json,
                baseline_env,
            )
            draft = import_actual(
                fixture_text,
                environment="synthetic",
                source=source,
                role_values=baseline_roles,
            )
            values = dict(draft.values)
            values["APP_CORS_ORIGINS"] = (
                '["$(printf no-shell)", "O\'Reilly$literal", "$$literal"]'
            )
            rendered_input = replace(draft, values=values)
            role_expectations = render_role_expectations(
                baseline_roles,
                base_values=draft.values,
                target_values=values,
                approved_fields=("APP_CORS_ORIGINS",),
            )

            result_false = build_compose_render(
                compose_text,
                rendered_input,
                renderer=SubprocessComposeRenderer(executable=executable),
                capability_resolver=_Resolver(False),
                role_expectations=role_expectations,
            )
            result_true = build_compose_render(
                compose_text,
                rendered_input,
                renderer=SubprocessComposeRenderer(executable=executable),
                capability_resolver=_Resolver(True),
                role_expectations=role_expectations,
            )
            result_false_repeat = build_compose_render(
                compose_text,
                rendered_input,
                renderer=SubprocessComposeRenderer(executable=executable),
                capability_resolver=_Resolver(False),
                role_expectations=role_expectations,
            )
            self.assertEqual(len(fixture_text.splitlines()), 113)
            self.assertEqual(len(baseline_roles), 12)
            self.assertEqual(result_false.compose_text, compose_text)
            self.assertEqual(result_true.compose_text, compose_text)
            self.assertEqual(
                result_false.compose_fingerprint,
                result_false_repeat.compose_fingerprint,
            )
            self.assertIn(
                "${APP_PROXMOX_BACKGROUND_REFRESH_ENABLED:-false}",
                result_false.compose_text,
            )
            self.assertIn("$", result_false.compose_text)
            self.assertEqual(
                result_false.compose_json["services"]["api"]["environment"][
                    "APP_DATABASE_NAME"
                ],
                "app_actual",
            )
            self.assertEqual(
                result_false.compose_json["services"]["gateway"]["environment"][
                    "GATEWAY_DATABASE_USER"
                ],
                "gateway_user",
            )
            self.assertEqual(
                result_false.compose_json["services"]["guacamole"]["environment"][
                    "MYSQL_DATABASE"
                ],
                "guac_actual",
            )
            serialized_origins = result_false.compose_json["services"]["api"][
                "environment"
            ]["APP_CORS_ORIGINS"]
            self.assertEqual(
                json.loads(decode_compose_serialized_value(serialized_origins)),
                json.loads(values["APP_CORS_ORIGINS"]),
            )
            self.assertEqual(
                result_true.compose_json["services"]["api"]["environment"][
                    "APP_CORS_ORIGINS"
                ],
                serialized_origins,
            )
            self.assertIn(
                Path(values["GUACAMOLE_ENTRYPOINT_HOST_PATH"]).name,
                json.dumps(
                    result_false.compose_json["services"]["guacamole"]["volumes"],
                    sort_keys=True,
                ),
            )
            self.assertIn(
                project_root,
                json.dumps(
                    result_false.compose_json["services"]["guacamole"]["volumes"],
                    sort_keys=True,
                ),
            )
            self.assertNotIn(CONTROLLED_CAPABILITY_KEY, rendered_input.values)
            self.assertEqual(
                result_false.compose_json["services"]["proxmox-refresh-worker"][
                    "environment"
                ][CONTROLLED_CAPABILITY_KEY],
                "false",
            )
            self.assertEqual(
                result_true.compose_json["services"]["proxmox-refresh-worker"][
                    "environment"
                ][CONTROLLED_CAPABILITY_KEY],
                "true",
            )
            for label, mutate in (
                (
                    "environment",
                    lambda model: model["services"]["api"]["environment"].__setitem__(
                        "APP_CORS_ORIGINS", "[\"wrong\"]"
                    ),
                ),
                (
                    "secret-target",
                    lambda model: model["services"]["api"]["secrets"][0].__setitem__(
                        "target", "wrong-target"
                    ),
                ),
                (
                    "secret-source",
                    lambda model: model["secrets"]["app_db_password"].__setitem__(
                        "file", "/wrong/source"
                    ),
                ),
                (
                    "command",
                    lambda model: model["services"]["api"].__setitem__(
                        "command", ["wrong-command"]
                    ),
                ),
                (
                    "network",
                    lambda model: model["services"]["api"]["networks"].pop("app-db", None),
                ),
            ):
                with self.subTest(label=label):
                    with self.assertRaisesRegex(Exception, "CONFIG_ROLE_REFERENCE_UNEXPRESSED"):
                        build_compose_render(
                            compose_text,
                            rendered_input,
                            renderer=TamperingRenderer(executable, mutate),
                            capability_resolver=_Resolver(False),
                            role_expectations=role_expectations,
                        )

        parser_path = ROOT / "deploy" / "p2-003" / "scripts" / "proxmox-refresh-env.py"
        spec = importlib.util.spec_from_file_location(
            "synthetic_proxmox_refresh_env", parser_path
        )
        if spec is None or spec.loader is None:
            self.fail("unable to load original proxmox-refresh-env.py parser")
        parser = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(parser)
        self.assertTrue(
            parser.enabled_value(b"APP_PROXMOX_BACKGROUND_REFRESH_ENABLED=true\n")
        )
        self.assertFalse(
            parser.enabled_value(b"APP_PROXMOX_BACKGROUND_REFRESH_ENABLED=false\n")
        )
        self.assertIn(
            "APP_PROXMOX_BACKGROUND_REFRESH_ENABLED=false",
            result_false.env_text,
        )
        self.assertIn(
            "APP_PROXMOX_BACKGROUND_REFRESH_ENABLED=true", result_true.env_text
        )
        self.assertFalse(parser.enabled_value(result_false.env_text.encode("utf-8")))
        self.assertTrue(parser.enabled_value(result_true.env_text.encode("utf-8")))

class TamperingRenderer:
    def __init__(self, executable: str, mutate) -> None:
        self.renderer = SubprocessComposeRenderer(executable=executable)
        self.mutate = mutate

    def render_json(self, compose_text, env, *, project_directory=None):
        model = self.renderer.render_json(
            compose_text,
            env,
            project_directory=project_directory,
        )
        self.mutate(model)
        return model


class _Resolver:
    def __init__(self, value: bool) -> None:
        self.value = value

    def resolve(self, *, environment, version_root, source_commit, config_revision):
        from runtime_release.config import CapabilityObservation

        return CapabilityObservation(
            key=CONTROLLED_CAPABILITY_KEY,
            value=self.value,
            resolver="inherit_active",
            validated=True,
            source_commit=source_commit,
            config_revision=config_revision,
        )


if __name__ == "__main__":
    unittest.main()
