from __future__ import annotations

import json
import os
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch


TOOLS = Path(__file__).parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

from runtime_release.config import (  # noqa: E402
    AUTHORITATIVE_KEY_NAMES,
    AUTHORITATIVE_KEY_SOURCE_ID,
    CONTROLLED_CAPABILITY_KEY,
    ConfigRevision,
    CapabilityObservation,
    CurrentConfigStore,
    DEFAULT_SCHEMA,
    ReleaseError,
    RenderedConfiguration,
    RoleSnapshot,
    RUNTIME_ROLE_NAMES,
    SecretReference,
    VolumeReference,
    SourceIdentity,
    build_compose_render,
    create_plan,
    import_actual,
    map_database_clients,
    parse_env,
    reconcile_config,
    render_env,
    render_role_expectations,
    project_generated_material_role_expectations,
    synthetic_role_snapshots_from_compose,
    validate_plan,
    validate_secret_role_isolation,
)


SOURCE = SourceIdentity(
    version_root="/synthetic/releases/v2",
    source_commit="a" * 40,
    material_digest="b" * 64,
)


class Resolver:
    def __init__(self, value: bool = True, stale_revision: str | None = None) -> None:
        self.value = value
        self.stale_revision = stale_revision
        self.calls: list[dict[str, Any]] = []

    def resolve(self, **kwargs: Any) -> CapabilityObservation:
        self.calls.append(kwargs)
        return CapabilityObservation(
            key=CONTROLLED_CAPABILITY_KEY,
            value=self.value,
            resolver="inherit_active",
            validated=True,
            source_commit=kwargs["source_commit"],
            config_revision=self.stale_revision if self.stale_revision is not None else kwargs.get("config_revision"),
        )


class FakeComposeAdapter:
    def __init__(self, rendered: dict[str, Any]) -> None:
        self.rendered = rendered
        self.calls: list[tuple[str, dict[str, str]]] = []

    def render_json(
        self,
        compose_text: str,
        env: dict[str, str],
        *,
        project_directory: str | None = None,
    ) -> dict[str, Any]:
        self.calls.append((compose_text, dict(env)))
        return self.rendered


def values() -> dict[str, str]:
    result = DEFAULT_SCHEMA.example_values()
    result.update(
        {
            "COMPOSE_PROJECT_NAME": "synthetic",
            "APP_MYSQL_DATABASE": "app_actual",
            "APP_MYSQL_USER": "app_user",
            "GATEWAY_MYSQL_DATABASE": "gateway_actual",
            "GATEWAY_MYSQL_USER": "gateway_user",
            "GUACAMOLE_MYSQL_DATABASE": "guac_actual",
            "GUACAMOLE_MYSQL_USER": "guac_user",
            "APP_CORS_ORIGINS": '["http://literal$origin"]',
            "APP_PROXMOX_API_BASE_URL": "https://pve.example.invalid/api2/json",
        }
    )
    return result


def actual_values() -> dict[str, str]:
    template = Path(__file__).parents[2] / "deploy" / "p2-003" / ".env.example"
    result = parse_env(template, schema=DEFAULT_SCHEMA)
    # This fixture is the historical 113-field actual snapshot. Optional
    # Keep this historical113-field fixture frozen. Optional newer features
    # are supplied explicitly by their dedicated tests, never backfilled.
    result = {key:value for key,value in result.items() if not key.startswith('APP_LDAP_')
              and key not in {'APP_RESOURCE_ONBOARDING_ENABLED','APP_COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_ENABLED'}}
    result.update(
        {
            "APP_MYSQL_VOLUME_NAME": "synthetic-app-volume",
            "GATEWAY_MYSQL_VOLUME_NAME": "synthetic-gateway-volume",
            "GUAC_MYSQL_VOLUME_NAME": "synthetic-guac-volume",
            "GUAC_SCHEMA_VOLUME_NAME": "synthetic-schema-volume",
            "GUAC_TRANSFER_VOLUME_NAME": "synthetic-transfer-volume",
            "OFFLINE_IMAGE_DIR": "/synthetic/offline-images",
            "APP_MYSQL_DATABASE": "app_actual",
            "APP_MYSQL_USER": "app_user",
            "GATEWAY_MYSQL_DATABASE": "gateway_actual",
            "GATEWAY_MYSQL_USER": "gateway_user",
            "GUACAMOLE_MYSQL_DATABASE": "guac_actual",
            "GUACAMOLE_MYSQL_USER": "guac_user",
            CONTROLLED_CAPABILITY_KEY: "true",
        }
    )
    return result


def actual_env_text(control: str = "true") -> str:
    values = actual_values()
    values[CONTROLLED_CAPABILITY_KEY] = control
    return "".join(f"{key}={values[key]}\n" for key in sorted(values))


def role_snapshots(actual: bool = False) -> dict[str, RoleSnapshot]:
    raw = {
        "app-mysql": {
            "environment": {
                "MYSQL_DATABASE": "app_actual",
                "MYSQL_USER": "app_user",
            }
        },
        "api": {
            "environment": {
                "APP_DATABASE_HOST": "app-mysql",
                "APP_DATABASE_PORT": "3306",
                "APP_DATABASE_NAME": "app_actual",
                "APP_DATABASE_USER": "app_user",
            },
            "secret_refs": ["app_db_password", "app_gateway_key"],
            "bind_refs": ["guac-transfer:/transfer:rw"],
        },
        "sync-worker": {"APP_DATABASE_NAME": "app_actual", "APP_DATABASE_USER": "app_user"},
        "revoke-worker": {"APP_DATABASE_NAME": "app_actual", "APP_DATABASE_USER": "app_user"},
        "proxmox-refresh-worker": {"APP_DATABASE_NAME": "app_actual", "APP_DATABASE_USER": "app_user"},
        "frontend": {},
        "gateway-db": {
            "environment": {
                "MYSQL_DATABASE": "gateway_actual",
                "MYSQL_USER": "gateway_user",
            }
        },
        "gateway": {"GATEWAY_DATABASE_NAME": "gateway_actual", "GATEWAY_DATABASE_USER": "gateway_user"},
        "gateway-worker": {"GATEWAY_DATABASE_NAME": "gateway_actual", "GATEWAY_DATABASE_USER": "gateway_user"},
        "guac-db": {
            "environment": {
                "MYSQL_DATABASE": "guac_actual",
                "MYSQL_USER": "guac_user",
            }
        },
        "guacd": {"environment": {"LOG_LEVEL": "info"}},
        "guacamole": {"MYSQL_DATABASE": "guac_actual", "MYSQL_USERNAME": "guac_user"},
    }
    if actual:
        raw["api"].update(
            command=["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8443"],
            ports=["127.0.0.1:8010:8443"],
            networks=["app-db", "remote-ops-control", "api-ingress", "proxmox-egress"],
            volumes=["guac-transfer:/transfer:rw"],
        )
        raw["sync-worker"].update(
            command=["python", "-m", "app.tasks.feishu_sync_scheduler"],
            networks=["app-db", "feishu-egress"],
            volumes=[],
        )
        raw["revoke-worker"].update(
            command=["remote-ops-guacamole-revoke-worker"],
            networks=["app-db", "remote-ops-control", "proxmox-egress"],
            volumes=["guac-transfer:/transfer:rw"],
        )
        raw["proxmox-refresh-worker"].update(
            command=["python", "-m", "app.tasks.proxmox_refresh_scheduler"],
            networks=["app-db", "proxmox-egress"],
            volumes=[],
        )
        raw["gateway"].update(
            command=["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8443"],
            ports=["127.0.0.1:8090:8443"],
            networks=["gateway-db", "remote-ops-control", "guac-extension-control", "gateway-ingress"],
            volumes=[],
        )
        raw["gateway-worker"].update(
            command=["python", "-m", "app.worker"],
            networks=["gateway-db", "remote-ops-control"],
            volumes=[],
        )
        raw["guacamole"].update(
            command=[],
            user="0:0",
            ports=["127.0.0.1:8180:8080"],
            networks=["guac-backend", "operator-ingress", "guac-extension-control"],
            volumes=[
                "./scripts/guacamole-entrypoint.sh:/run/remote-ops/guacamole-entrypoint.sh:ro",
                "../../extensions/remote-ops-guacamole.jar:/etc/guacamole/extensions/remote-ops-guacamole.jar:ro",
                "guac-transfer:/transfer:ro",
            ],
        )
    for value in raw.values():
        value.setdefault("command", [])
        value.setdefault("user", None)
        value.setdefault("ports", [])
        value.setdefault("networks", [])
        value.setdefault("volumes", value.get("bind_refs", []))
    return {role: RoleSnapshot.from_mapping(role, value) for role, value in raw.items()}


def actual_draft():
    return import_actual(
        actual_env_text(),
        environment="synthetic",
        source=SOURCE,
        role_values=role_snapshots(),
    )


def revision(revision_id: str, **updates: str) -> ConfigRevision:
    draft = actual_draft()
    static_values = dict(draft.values)
    static_values.update(updates)
    return ConfigRevision.from_values(
        revision_id,
        draft.environment,
        draft.source,
        static_values,
        role_values=draft.role_values,
        capability_rules=draft.capability_rules,
    )


class ConfigTests(unittest.TestCase):
    def test_schema_owns_template_and_actual_consumer_keys(self) -> None:
        self.assertGreaterEqual(len(DEFAULT_SCHEMA.fields), 107)
        self.assertEqual(len(AUTHORITATIVE_KEY_NAMES), 113)
        self.assertEqual(AUTHORITATIVE_KEY_SOURCE_ID, "GOV_V2_01_CACHED_ENV_01")
        self.assertTrue(DEFAULT_SCHEMA.authoritative_coverage_complete)
        self.assertTrue(
            DEFAULT_SCHEMA.from_authoritative_names(AUTHORITATIVE_KEY_NAMES)
            .authoritative_coverage_complete
        )
        self.assertEqual(
            DEFAULT_SCHEMA.field(CONTROLLED_CAPABILITY_KEY).ownership,
            "controlled_capability",
        )
        self.assertEqual(DEFAULT_SCHEMA.field("API_IMAGE").ownership, "generated")
        for key in (
            "APP_ENVIRONMENT",
            "APP_LOG_LEVEL",
            "APP_LOCAL_PASSWORD_ENABLED",
            "APP_MYSQL_VOLUME_NAME",
            "GATEWAY_MYSQL_VOLUME_NAME",
        ):
            self.assertIsNotNone(DEFAULT_SCHEMA.field(key))

    def test_env_roundtrip_is_literal_and_rejects_duplicate_or_unknown(self) -> None:
        source = "A='literal$one'\nB=\"quote\\\" and $two\"\nC='back\\\\slash\\'quote'\n"
        parsed = parse_env(source, schema=None)
        self.assertEqual(
            parsed,
            {"A": "literal$one", "B": 'quote" and $two', "C": "back\\slash'quote"},
        )
        rendered = render_env(parsed, schema=None)
        self.assertEqual(parse_env(rendered, schema=None), parsed)
        with self.assertRaisesRegex(ReleaseError, "ENV_DUPLICATE_KEY"):
            parse_env("A=one\nA=two\n", schema=None)
        with self.assertRaisesRegex(ReleaseError, "CONFIG_UNKNOWN_KEY"):
            parse_env("NO_SUCH_KEY=value\n", schema=DEFAULT_SCHEMA)

    def test_volume_string_inference_preserves_bind_and_named_volume_types(self) -> None:
        self.assertEqual(
            VolumeReference.from_value(
                "./scripts/guacamole-entrypoint.sh:/run/entrypoint.sh:ro"
            ).type,
            "bind",
        )
        self.assertEqual(
            VolumeReference.from_value(
                "../../extensions/remote-ops-guacamole.jar:/etc/guacamole/extensions/remote-ops-guacamole.jar:ro"
            ).type,
            "bind",
        )
        self.assertEqual(
            VolumeReference.from_value(
                r"C:\\releases\\v2\\entrypoint.sh:/run/entrypoint.sh:ro"
            ).type,
            "bind",
        )
        self.assertEqual(
            VolumeReference.from_value(
                "guac-transfer:/transfer:rw"
            ).type,
            "volume",
        )

    def test_import_maps_seven_application_clients_without_standard_fallback(self) -> None:
        with self.assertRaisesRegex(ReleaseError, "CONFIG_ROLE_SNAPSHOT_MISSING"):
            import_actual(actual_env_text(), environment="synthetic", source=SOURCE, role_values={})
        role_values = role_snapshots()
        draft = import_actual(
            actual_env_text(),
            environment="synthetic",
            source=SOURCE,
            role_values=role_values,
        )
        clients = map_database_clients(draft.values)
        self.assertEqual(len(clients), 7)
        self.assertEqual(
            {client.client for client in clients},
            {
                "api",
                "sync-worker",
                "revoke-worker",
                "proxmox-refresh-worker",
                "gateway",
                "gateway-worker",
                "guacamole",
            },
        )
        self.assertEqual(
            {client.database for client in clients},
            {"app_actual", "gateway_actual", "guac_actual"},
        )
        self.assertEqual(draft.role_values["api"].environment["APP_DATABASE_NAME"], "app_actual")
        self.assertIn("app_db_password", draft.role_values["api"].allowed_secrets)
        self.assertEqual(draft.role_values["api"].fact_scope, "actual")
        role_values["api"] = RoleSnapshot.from_mapping(
            "api",
            {
                "environment": {
                    "APP_DATABASE_NAME": "standard_wrong",
                    "APP_DATABASE_USER": "app_user",
                },
                "command": [],
                "user": None,
                "ports": [],
                "networks": [],
                "volumes": [],
            },
        )
        with self.assertRaisesRegex(ReleaseError, "CONFIG_DATABASE_MAPPING_MISMATCH"):
            import_actual(actual_env_text(), environment="synthetic", source=SOURCE, role_values=role_values)
        missing = dict(draft.values)
        del missing["APP_MYSQL_DATABASE"]
        with self.assertRaisesRegex(ReleaseError, "CONFIG_DATABASE_MAPPING_INCOMPLETE"):
            map_database_clients(missing)

    def test_complete_role_environment_allowlist_rejects_unexpressed_key(self) -> None:
        roles = role_snapshots()
        roles["api"] = replace(
            roles["api"],
            environment={
                **roles["api"].environment,
                "UNDECLARED_ROLE_ENVIRONMENT": "value",
            },
        )
        with self.assertRaisesRegex(ReleaseError, "CONFIG_UNKNOWN_ROLE_KEY"):
            import_actual(
                actual_env_text(),
                environment="synthetic",
                source=SOURCE,
                role_values=roles,
            )

    def test_typed_secret_references_reject_duplicate_sources(self) -> None:
        value = role_snapshots()["api"].to_mapping()
        value["secret_refs"] = ["app_db_password", "app_db_password"]
        with self.assertRaisesRegex(ReleaseError, "SECRET_REFERENCE_INVALID"):
            RoleSnapshot.from_mapping("api", value)

    def test_controlled_capability_uses_validated_resolver(self) -> None:
        draft = import_actual(
            actual_env_text(),
            environment="synthetic",
            source=SOURCE,
            role_values=role_snapshots(),
        )
        with self.assertRaisesRegex(ReleaseError, "CAPABILITY_RESOLVER_REQUIRED"):
            render_env(draft, schema=DEFAULT_SCHEMA, source=SOURCE)
        resolver = Resolver(value=False)
        rendered = render_env(
            draft,
            schema=DEFAULT_SCHEMA,
            source=SOURCE,
            environment="synthetic",
            config_revision="base",
            capability_resolver=resolver,
        )
        self.assertIn("APP_PROXMOX_BACKGROUND_REFRESH_ENABLED=false", rendered)
        self.assertEqual(len(resolver.calls), 1)
        revision = ConfigRevision.from_draft("r-render", draft)
        revision_rendered = render_env(
            revision,
            capability_resolver=Resolver(value=True),
        )
        self.assertIn("APP_MYSQL_DATABASE='app_actual'", revision_rendered)
        self.assertIn("APP_PROXMOX_BACKGROUND_REFRESH_ENABLED=true", revision_rendered)
        stale = Resolver(value=False, stale_revision="old")
        with self.assertRaisesRegex(ReleaseError, "CAPABILITY_OBSERVATION_STALE"):
            render_env(
                draft,
                schema=DEFAULT_SCHEMA,
                source=SOURCE,
                environment="synthetic",
                config_revision="target",
                capability_resolver=stale,
            )

    def test_actual_control_bool_becomes_private_fact_and_static_revision_rule(self) -> None:
        draft_true = actual_draft()
        self.assertTrue(draft_true.actual_capability_facts[CONTROLLED_CAPABILITY_KEY])
        self.assertNotIn(CONTROLLED_CAPABILITY_KEY, draft_true.values)
        self.assertNotIn(CONTROLLED_CAPABILITY_KEY, draft_true.to_mapping()["values"])
        self.assertNotIn("actual_capability_facts", draft_true.to_mapping())
        draft_false_values = actual_env_text(control="false")
        draft_false = import_actual(
            draft_false_values,
            environment="synthetic",
            source=SOURCE,
            role_values=role_snapshots(),
        )
        self.assertFalse(draft_false.actual_capability_facts[CONTROLLED_CAPABILITY_KEY])
        self.assertEqual(
            draft_false.capability_rules[CONTROLLED_CAPABILITY_KEY].resolver,
            "inherit_active",
        )
        with self.assertRaisesRegex(ReleaseError, "CONTROL_FIELD_STATIC_VALUE_FORBIDDEN"):
            ConfigRevision.from_values(
                "bad",
                "synthetic",
                SOURCE,
                {**draft_true.values, CONTROLLED_CAPABILITY_KEY: "true"},
                role_values=draft_true.role_values,
                capability_rules=draft_true.capability_rules,
            )

    def test_compose_readback_and_secret_role_isolation(self) -> None:
        compose = {
            "services": {
                "api": {"secrets": ["app_db_password", "app_gateway_key"]},
                "gateway": {"secrets": ["gateway_key", "extension_key"]},
                "guacamole": {"secrets": ["extension_key"]},
            }
        }
        adapter = FakeComposeAdapter(compose)
        compose_values = values()
        compose_values["APP_LOG_LEVEL"] = "O'Reilly$literal"
        compose_values.pop(CONTROLLED_CAPABILITY_KEY)
        result = build_compose_render(
            "services: {}\n",
            compose_values,
            renderer=adapter,
            schema=None,
        )
        self.assertEqual(result.compose_json, compose)
        self.assertIsInstance(result, RenderedConfiguration)
        self.assertEqual(len(adapter.calls), 1)
        self.assertEqual(adapter.calls[0][1]["APP_CORS_ORIGINS"], '["http://literal$origin"]')
        self.assertEqual(adapter.calls[0][1]["APP_LOG_LEVEL"], "O'Reilly$literal")
        validate_secret_role_isolation(compose)
        compose["services"]["gateway"]["secrets"].append("app_db_password")
        with self.assertRaisesRegex(ReleaseError, "SECRET_ROLE_VIOLATION"):
            validate_secret_role_isolation(compose)

    def test_known_compose_role_secret_projection_is_isolated(self) -> None:
        validate_secret_role_isolation(
            {
                "services": {
                    "app-mysql": {"secrets": ["app_db_password", "app_db_root_password"]},
                    "app-migrate": {"secrets": ["app_db_password"]},
                    "api": {
                        "secrets": [
                            "app_db_password",
                            "app_gateway_key",
                            "app_control_key",
                            "app_event_key",
                            "proxmox_api_token",
                            "proxmox_ca_bundle.crt",
                            "gateway_tls_ca",
                            "api_tls_cert",
                            "api_tls_key",
                        ]
                    },
                    "sync-worker": {"secrets": ["app_db_password", "feishu_app_secret", "feishu_base_app_token"]},
                    "gateway": {
                        "secrets": [
                            "gateway_db_password",
                            "gateway_key",
                            "control_key",
                            "event_key",
                            "extension_key",
                            "api_tls_ca",
                            "gateway_tls_cert",
                            "gateway_tls_key",
                        ]
                    },
                    "gateway-migrate": {
                        "secrets": ["gateway_db_password", "gateway_key", "control_key", "event_key"]
                    },
                    "gateway-worker": {
                        "secrets": [
                            "gateway_db_password",
                            "gateway_key",
                            "control_key",
                            "event_key",
                            "api_tls_ca",
                        ]
                    },
                    "guac-db": {"secrets": ["guac_db_password", "guac_db_root_password"]},
                    "guac-db-init": {"secrets": ["guac_db_password"]},
                    "guacamole": {
                        "secrets": ["guac_db_password", "extension_key", "gateway_tls_ca", "guac_connection_catalog"]
                    },
                }
            }
        )

    def test_actual_role_refs_must_be_expressed_by_compose_readback(self) -> None:
        draft = actual_draft()
        services: dict[str, dict[str, Any]] = {}
        for role, snapshot in draft.role_values.items():
            client = snapshot.database_client
            environment = dict(snapshot.environment)
            if client is not None and client.database_role == "app":
                environment.update({
                    "APP_DATABASE_NAME": client.database,
                    "APP_DATABASE_USER": client.username,
                })
            elif client is not None and client.database_role == "gateway":
                environment.update({
                    "GATEWAY_DATABASE_NAME": client.database,
                    "GATEWAY_DATABASE_USER": client.username,
                })
            elif client is not None:
                environment.update({
                    "MYSQL_DATABASE": client.database,
                    "MYSQL_USERNAME": client.username,
                })
            services[role] = {
                "environment": environment,
                "secrets": [item.compose_name for item in snapshot.secret_refs],
                "volumes": (
                    [{"type": "volume", "source": "synthetic_guac-transfer", "target": "/transfer"}]
                    if snapshot.bind_refs
                    else []
                ),
            }
        secret_sources = {}
        for snapshot in draft.role_values.values():
            for secret in snapshot.secret_refs:
                secret_sources[secret.compose_name] = {
                    "file": str(Path(SOURCE.version_root) / draft.values[secret.source_key])
                }
        rendered = {"services": services, "secrets": secret_sources}
        result = build_compose_render(
            "services: {}\n",
            draft,
            renderer=FakeComposeAdapter(rendered),
            capability_resolver=Resolver(value=False),
        )
        self.assertEqual(result.role_values["api"].database_client.database, "app_actual")
        services["api"]["secrets"] = [
            {"source": "app_db_password", "target": "unauthorized-target"},
            "app_db_password",
            "app_gateway_key",
        ]
        with self.assertRaisesRegex(ReleaseError, "CONFIG_ROLE_REFERENCE_UNEXPRESSED"):
            build_compose_render(
                "services: {}\n",
                draft,
                renderer=FakeComposeAdapter(rendered),
                capability_resolver=Resolver(value=False),
            )
        services["api"]["secrets"] = ["app_db_password", "app_gateway_key"]
        services["api"]["secrets"].append("api_tls_cert")
        with self.assertRaisesRegex(ReleaseError, "CONFIG_ROLE_REFERENCE_UNEXPRESSED"):
            build_compose_render(
                "services: {}\n",
                draft,
                renderer=FakeComposeAdapter(rendered),
                capability_resolver=Resolver(value=False),
            )
        services["api"]["secrets"].pop()
        approved_values = dict(draft.values)
        approved_values["APP_MYSQL_DATABASE"] = "app_next"
        approved_roles = render_role_expectations(
            draft.role_values,
            base_values=draft.values,
            target_values=approved_values,
            approved_fields=("APP_MYSQL_DATABASE",),
        )
        approved_draft = replace(
            draft,
            values=approved_values,
            role_values=approved_roles,
        )
        with self.assertRaisesRegex(ReleaseError, "CONFIG_ROLE_REFERENCE_UNEXPRESSED"):
            build_compose_render(
                "services: {}\n",
                approved_draft,
                renderer=FakeComposeAdapter(rendered),
                capability_resolver=Resolver(value=False),
            )
        for role in (
            "api",
            "sync-worker",
            "revoke-worker",
            "proxmox-refresh-worker",
        ):
            services[role]["environment"]["APP_DATABASE_NAME"] = "app_next"
        services["app-mysql"]["environment"]["MYSQL_DATABASE"] = "app_next"
        build_compose_render(
            "services: {}\n",
            approved_draft,
            renderer=FakeComposeAdapter(rendered),
            capability_resolver=Resolver(value=False),
        )
        for role in (
            "api",
            "sync-worker",
            "revoke-worker",
            "proxmox-refresh-worker",
        ):
            services[role]["environment"]["APP_DATABASE_NAME"] = "app_actual"
        services["app-mysql"]["environment"]["MYSQL_DATABASE"] = "app_actual"
        services["api"]["volumes"][0]["type"] = "bind"
        with self.assertRaisesRegex(ReleaseError, "CONFIG_ROLE_REFERENCE_UNEXPRESSED"):
            build_compose_render(
                "services: {}\n",
                draft,
                renderer=FakeComposeAdapter(rendered),
                capability_resolver=Resolver(value=False),
            )
        services["api"]["volumes"][0]["type"] = "volume"
        controlled_roles = dict(draft.role_values)
        controlled_roles["proxmox-refresh-worker"] = replace(
            controlled_roles["proxmox-refresh-worker"],
            environment={
                **controlled_roles["proxmox-refresh-worker"].environment,
                CONTROLLED_CAPABILITY_KEY: "true",
            },
        )
        services["proxmox-refresh-worker"]["environment"][
            CONTROLLED_CAPABILITY_KEY
        ] = "false"
        controlled_draft = replace(draft, role_values=controlled_roles)
        build_compose_render(
            "services: {}\n",
            controlled_draft,
            renderer=FakeComposeAdapter(rendered),
            capability_resolver=Resolver(value=False),
        )
        services["proxmox-refresh-worker"]["environment"][
            CONTROLLED_CAPABILITY_KEY
        ] = "true"
        build_compose_render(
            "services: {}\n",
            controlled_draft,
            renderer=FakeComposeAdapter(rendered),
            capability_resolver=Resolver(value=True),
        )
        with self.assertRaisesRegex(ReleaseError, "CONFIG_ROLE_UNKNOWN"):
            build_compose_render(
                "services: {}\n",
                draft,
                renderer=FakeComposeAdapter(
                    {
                        "services": {**services, "unknown-rendered-role": {}},
                        "secrets": secret_sources,
                    }
                ),
                capability_resolver=Resolver(value=False),
            )
        ordinary_roles = dict(draft.role_values)
        ordinary_roles["api"] = replace(
            ordinary_roles["api"],
            environment={**ordinary_roles["api"].environment, "APP_LOG_LEVEL": "debug"},
        )
        services["api"]["environment"]["APP_LOG_LEVEL"] = "info"
        with self.assertRaisesRegex(ReleaseError, "CONFIG_ROLE_REFERENCE_UNEXPRESSED"):
            build_compose_render(
                "services: {}\n",
                replace(draft, role_values=ordinary_roles),
                renderer=FakeComposeAdapter(rendered),
                capability_resolver=Resolver(value=False),
            )
        target_roles = dict(draft.role_values)
        target_roles["api"] = replace(
            target_roles["api"],
            secret_refs=(
                SecretReference("app_db_password", "APP_DB_PASSWORD_FILE", "wrong-target"),
            ),
        )
        services["api"]["secrets"] = [
            {"source": "app_db_password", "target": "actual-target"}
        ]
        with self.assertRaisesRegex(ReleaseError, "CONFIG_ROLE_REFERENCE_UNEXPRESSED"):
            build_compose_render(
                "services: {}\n",
                replace(draft, role_values=target_roles),
                renderer=FakeComposeAdapter(rendered),
                capability_resolver=Resolver(value=False),
            )
        services["api"]["secrets"] = ["app_db_password", "app_gateway_key"]
        secret_sources["app_db_password"]["file"] = "/wrong/top-level/source"
        with self.assertRaisesRegex(ReleaseError, "CONFIG_ROLE_REFERENCE_UNEXPRESSED"):
            build_compose_render(
                "services: {}\n",
                draft,
                renderer=FakeComposeAdapter(rendered),
                capability_resolver=Resolver(value=False),
            )
        services["api"]["environment"]["APP_DATABASE_NAME"] = "wrong"
        with self.assertRaisesRegex(ReleaseError, "CONFIG_ROLE_REFERENCE_UNEXPRESSED"):
            build_compose_render(
                "services: {}\n",
                draft,
                renderer=FakeComposeAdapter({"services": services, "secrets": secret_sources}),
                capability_resolver=Resolver(value=False),
            )

    def test_production_render_requires_complete_runtime_role_facts(self) -> None:
        draft = actual_draft()
        incomplete = dict(draft.role_values)
        del incomplete["api"]
        with self.assertRaisesRegex(ReleaseError, "CONFIG_ROLE_SNAPSHOT_MISSING"):
            build_compose_render(
                "services: {}\n",
                replace(draft, role_values=incomplete),
                renderer=FakeComposeAdapter({"services": {}}),
                capability_resolver=Resolver(value=False),
            )

    def test_render_role_expectations_projects_only_approved_target_fields(self) -> None:
        draft = actual_draft()
        base = dict(draft.values)
        target = dict(base)
        target["APP_MYSQL_DATABASE"] = "app_next"
        expectations = render_role_expectations(
            draft.role_values,
            base_values=base,
            target_values=target,
            approved_fields=("APP_MYSQL_DATABASE",),
        )
        self.assertEqual(
            expectations["api"].environment["APP_DATABASE_NAME"],
            "app_next",
        )
        self.assertEqual(expectations["api"].database_client.database, "app_next")
        self.assertEqual(
            expectations["app-mysql"].environment["MYSQL_DATABASE"],
            "app_next",
        )
        self.assertEqual(
            expectations["gateway"].environment["GATEWAY_DATABASE_NAME"],
            "gateway_actual",
        )
        db_target = dict(base)
        db_target.update(
            {
                "GATEWAY_MYSQL_DATABASE": "gateway_next",
                "GATEWAY_MYSQL_USER": "gateway_user_next",
                "GUACAMOLE_MYSQL_DATABASE": "guac_next",
                "GUACAMOLE_MYSQL_USER": "guac_user_next",
            }
        )
        db_expectations = render_role_expectations(
            draft.role_values,
            base_values=base,
            target_values=db_target,
            approved_fields=(
                "GATEWAY_MYSQL_DATABASE",
                "GATEWAY_MYSQL_USER",
                "GUACAMOLE_MYSQL_DATABASE",
                "GUACAMOLE_MYSQL_USER",
            ),
        )
        self.assertEqual(
            db_expectations["gateway"].database_client.database,
            "gateway_next",
        )
        self.assertEqual(
            db_expectations["gateway-db"].environment["MYSQL_USER"],
            "gateway_user_next",
        )
        self.assertEqual(
            db_expectations["guacamole"].database_client.username,
            "guac_user_next",
        )
        self.assertEqual(
            db_expectations["guac-db"].environment["MYSQL_DATABASE"],
            "guac_next",
        )
        target["APP_CORS_ORIGINS"] = '["https://wrong"]'
        with self.assertRaisesRegex(ReleaseError, "CONFIG_PLAN_FIELD_UNAUTHORIZED"):
            render_role_expectations(
                draft.role_values,
                base_values=base,
                target_values=target,
                approved_fields=("APP_MYSQL_DATABASE",),
            )

    def test_complete_compose_snapshot_rejects_unknown_service_and_preserves_twelve_roles(self) -> None:
        services = {
            role: {
                "environment": {},
                "secrets": [],
                "command": [],
                "ports": [],
                "networks": {},
                "volumes": [],
                "image": "synthetic/image:actual",
            }
            for role in RUNTIME_ROLE_NAMES
        }
        snapshots = synthetic_role_snapshots_from_compose(
            {"services": services},
            values(),
        )
        self.assertEqual(set(snapshots), set(RUNTIME_ROLE_NAMES))
        with self.assertRaisesRegex(ReleaseError, "CONFIG_ROLE_UNKNOWN"):
            synthetic_role_snapshots_from_compose(
                {"services": {**services, "unknown-role": services["api"]}},
                values(),
            )

    def test_generated_material_projection_is_explicit_and_fixed(self) -> None:
        draft = actual_draft()
        actual = {
            role: replace(snapshot, image="synthetic/old:actual")
            for role, snapshot in draft.role_values.items()
        }
        base = dict(draft.values)
        target = dict(base)
        target["API_IMAGE"] = "synthetic/api:new"
        target["FE012_21_IMAGE_REVISION"] = replace(SOURCE, version_root="/synthetic/releases/v2-new").source_commit
        target["OFFLINE_IMAGE_DIR"] = "/synthetic/releases/v2-new/offline-images"
        projected = project_generated_material_role_expectations(
            actual,
            base_values=base,
            target_values=target,
            base_source=SOURCE,
            target_source=replace(SOURCE, version_root="/synthetic/releases/v2-new"),
        )
        self.assertEqual(projected["api"].image, "synthetic/api:new")
        target["BROWSER_NGINX_TEMPLATE"] = "wrong-generated-change"
        with self.assertRaisesRegex(ReleaseError, "CONFIG_PLAN_FIELD_UNSUPPORTED"):
            project_generated_material_role_expectations(
                actual,
                base_values=base,
                target_values=target,
                base_source=SOURCE,
                target_source=replace(SOURCE, version_root="/synthetic/releases/v2-new"),
            )

    def test_generated_guac_database_image_projection_is_limited_to_two_roles(self) -> None:
        draft = actual_draft()
        actual = {
            **draft.role_values,
            "guac-db": replace(draft.role_values["guac-db"], image="mysql:8.0"),
        }
        config_values = {**draft.values, "FE012_21_IMAGE_REVISION": SOURCE.source_commit}
        arguments = dict(base_values=config_values, target_values=config_values,
                         base_source=SOURCE, target_source=SOURCE)
        for include_init in (False, True):
            facts = dict(actual)
            if include_init:
                facts["guac-db-init"] = replace(actual["guac-db"], role="guac-db-init")
            old_projection = project_generated_material_role_expectations(facts, **arguments)
            projected = project_generated_material_role_expectations(
                facts, guac_db_image="mysql:8.4", **arguments,
            )
            self.assertEqual(old_projection, facts)
            changed = {role for role in facts if projected[role] != facts[role]}
            self.assertEqual(changed, {"guac-db", "guac-db-init"} if include_init else {"guac-db"})
            self.assertTrue(all(projected[role] == replace(facts[role], image="mysql:8.4")
                                for role in changed))
        with self.assertRaisesRegex(ReleaseError, "CONFIG_ROLE_REFERENCE_UNEXPRESSED"):
            project_generated_material_role_expectations(
                {role: fact for role, fact in actual.items() if role != "guac-db"},
                guac_db_image="mysql:8.4", **arguments,
            )

    def test_generated_image_projection_distinguishes_runtime_and_known_auxiliary_roles(self) -> None:
        draft = actual_draft()
        actual = {
            role: replace(snapshot, image="synthetic/old:actual")
            for role, snapshot in draft.role_values.items()
        }
        actual["frontend"] = RoleSnapshot.from_mapping(
            "frontend",
            {
                "environment": {},
                "image": "synthetic/old:actual",
                "command": [],
                "user": None,
                "ports": [],
                "networks": [],
                "volumes": [],
            },
        )
        target = dict(draft.values)
        target.update(
            {
                "API_IMAGE": "synthetic/api:new",
                "GATEWAY_IMAGE": "synthetic/gateway:new",
                "FRONTEND_IMAGE": "synthetic/frontend:new",
                "FE012_21_IMAGE_REVISION": SOURCE.source_commit,
            }
        )
        projected = project_generated_material_role_expectations(
            actual,
            base_values=draft.values,
            target_values=target,
            base_source=SOURCE,
            target_source=SOURCE,
        )
        self.assertEqual(projected["api"].image, "synthetic/api:new")
        self.assertEqual(projected["gateway"].image, "synthetic/gateway:new")
        self.assertEqual(projected["frontend"].image, "synthetic/frontend:new")

        missing_runtime = dict(actual)
        del missing_runtime["api"]
        with self.assertRaisesRegex(ReleaseError, "CONFIG_ROLE_REFERENCE_UNEXPRESSED"):
            project_generated_material_role_expectations(
                missing_runtime,
                base_values=draft.values,
                target_values=target,
                base_source=SOURCE,
                target_source=SOURCE,
            )

        # Known profiled helpers may be absent from the fixed twelve-role
        # actual snapshot. When present, their image is still projected.
        auxiliary = RoleSnapshot.from_mapping(
            "app-migrate",
            {
                "environment": {},
                "image": "synthetic/old:actual",
                "command": [],
                "user": None,
                "ports": [],
                "networks": [],
                "volumes": [],
            },
        )
        projected = project_generated_material_role_expectations(
            {**actual, "app-migrate": auxiliary},
            base_values=draft.values,
            target_values=target,
            base_source=SOURCE,
            target_source=SOURCE,
        )
        self.assertEqual(projected["app-migrate"].image, "synthetic/api:new")

    def test_generated_material_projection_rebinds_relative_jar_volume(self) -> None:
        draft = actual_draft()
        old_root = "/synthetic/releases/v2"
        new_root = "/synthetic/releases/v2-new"
        old_relative = "../../extensions/remote-ops-guacamole.jar"
        roles = dict(draft.role_values)
        roles["guacamole"] = replace(
            roles["guacamole"],
            volumes=(
                VolumeReference(
                    old_relative,
                    "/etc/guacamole/extensions/remote-ops-guacamole.jar",
                    True,
                ),
            ),
            bind_refs=(
                f"{old_relative}:/etc/guacamole/extensions/remote-ops-guacamole.jar:ro",
            ),
        )
        base = dict(draft.values)
        target = dict(base)
        target["GUACAMOLE_EXTENSION_JAR_HOST_PATH"] = old_relative
        target["FE012_21_IMAGE_REVISION"] = replace(
            SOURCE, version_root=new_root
        ).source_commit
        projected = project_generated_material_role_expectations(
            roles,
            base_values=base,
            target_values=target,
            base_source=replace(SOURCE, version_root=old_root),
            target_source=replace(SOURCE, version_root=new_root),
        )
        self.assertEqual(
            projected["guacamole"].volumes[0].source,
            os.path.normpath(os.path.join(new_root, old_relative)),
        )

    def test_generated_material_projection_rebinds_unchanged_absolute_path(self) -> None:
        draft = actual_draft()
        old_root = str((Path.cwd() / "synthetic-releases-v2").resolve())
        new_root = str((Path.cwd() / "synthetic-releases-v2-new").resolve())
        old_absolute = os.path.join(old_root, "extensions/remote-ops-guacamole.jar")
        roles = dict(draft.role_values)
        roles["guacamole"] = replace(
            roles["guacamole"],
            volumes=(
                VolumeReference(
                    old_absolute,
                    "/etc/guacamole/extensions/remote-ops-guacamole.jar",
                    True,
                ),
            ),
            bind_refs=(
                f"{old_absolute}:/etc/guacamole/extensions/remote-ops-guacamole.jar:ro",
            ),
        )
        base = dict(draft.values)
        base["GUACAMOLE_EXTENSION_JAR_HOST_PATH"] = old_absolute
        base["FE012_21_IMAGE_REVISION"] = SOURCE.source_commit
        projected = project_generated_material_role_expectations(
            roles,
            base_values=base,
            target_values=base,
            base_source=replace(SOURCE, version_root=old_root),
            target_source=replace(SOURCE, version_root=new_root),
        )
        self.assertEqual(
            projected["guacamole"].volumes[0].source,
            os.path.normpath(os.path.join(new_root, "extensions/remote-ops-guacamole.jar")),
        )

    def test_control_field_adopt_is_rejected_but_ordinary_adopt_and_restore_work(self) -> None:
        base = values()
        current = dict(base)
        current[CONTROLLED_CAPABILITY_KEY] = "true"
        current["APP_LOG_LEVEL"] = "DEBUG"
        target = dict(base)
        with self.assertRaisesRegex(ReleaseError, "CONTROL_FIELD_ADOPT_UNSUPPORTED"):
            reconcile_config(base, current, target, action="adopt")
        with self.assertRaisesRegex(ReleaseError, "CONTROL_FIELD_RESTORE_UNSUPPORTED"):
            reconcile_config(base, current, target, action="restore")
        adopted = reconcile_config(
            base,
            current,
            target,
            action="adopt",
            fields=("APP_LOG_LEVEL",),
        )
        self.assertEqual(adopted.values["APP_LOG_LEVEL"], "DEBUG")
        restored = reconcile_config(
            base,
            current,
            target,
            action="restore",
            fields=("APP_LOG_LEVEL",),
        )
        self.assertEqual(restored.values["APP_LOG_LEVEL"], base["APP_LOG_LEVEL"])

    def test_generated_field_reconcile_is_rejected(self) -> None:
        base = values()
        current = dict(base)
        current["API_IMAGE"] = "synthetic/api_image:changed"
        with self.assertRaisesRegex(ReleaseError, "GENERATED_FIELD_RECONCILE_UNSUPPORTED"):
            reconcile_config(base, current, base, action="adopt")

    def test_stale_plan_fingerprint_is_rejected(self) -> None:
        base = revision("base")
        target = revision("target", APP_LOG_LEVEL="DEBUG")
        plan = create_plan(base, target, allowed_fields=("APP_LOG_LEVEL",))
        changed = dict(base.values)
        changed["APP_LOG_LEVEL"] = "WARNING"
        with self.assertRaisesRegex(ReleaseError, "CONFIG_PLAN_STALE"):
            validate_plan(
                plan,
                current_revision="base",
                current_values=changed,
                source=SOURCE,
                role_values=base.role_values,
                capability_rules=base.capability_rules,
            )
        validate_plan(
            plan,
            current_revision="base",
            current_values=base.values,
            source=SOURCE,
            role_values=base.role_values,
            capability_rules=base.capability_rules,
        )

    def test_plan_rejects_unallowed_and_generated_target_differences(self) -> None:
        base = revision("base")
        target = revision("target", APP_LOG_LEVEL="DEBUG", APP_CORS_ORIGINS='["https://synthetic"]')
        with self.assertRaisesRegex(ReleaseError, "CONFIG_PLAN_FIELD_UNAUTHORIZED"):
            create_plan(base, target, allowed_fields=("APP_LOG_LEVEL",))
        generated = revision("generated", API_IMAGE="synthetic/api:changed")
        with self.assertRaisesRegex(ReleaseError, "CONFIG_PLAN_FIELD_UNSUPPORTED"):
            create_plan(base, generated, allowed_fields=("API_IMAGE",))

    def test_plan_binds_observed_ordinary_drift_and_rejects_second_external_drift(self) -> None:
        base = revision("base")
        observed = dict(base.values)
        observed["APP_LOG_LEVEL"] = "DEBUG"
        target = revision("target", APP_LOG_LEVEL="DEBUG")
        plan = create_plan(
            base,
            target,
            current_values=observed,
            allowed_fields=("APP_LOG_LEVEL",),
        )
        self.assertNotEqual(plan.current_fingerprint, base.content_fingerprint)
        validate_plan(
            plan,
            current_revision="base",
            current_values=observed,
            source=SOURCE,
            role_values=base.role_values,
            capability_rules=base.capability_rules,
        )
        observed["APP_LOG_LEVEL"] = "WARNING"
        with self.assertRaisesRegex(ReleaseError, "CONFIG_PLAN_STALE"):
            validate_plan(
                plan,
                current_revision="base",
                current_values=observed,
                source=SOURCE,
                role_values=base.role_values,
                capability_rules=base.capability_rules,
            )

    def test_current_config_publish_is_cas_and_does_not_rewrite_active_selection(self) -> None:
        with TemporaryDirectory() as directory:
            store = CurrentConfigStore(
                Path(directory),
                environment="synthetic",
                reader=lambda path, **_: Path(path).read_bytes(),
            )
            base = revision("base")
            target = revision("target", APP_LOG_LEVEL="DEBUG")
            with patch("runtime_release.core.fsync_directory"):
                store.bootstrap(base)
            active = {"environment_ref": "synthetic", "config_revision_at_selection": "legacy"}
            with patch("runtime_release.core.fsync_directory"):
                store.write_active_selection(active)
                store.publish(base_revision="base", revision=target)
            self.assertEqual(store.read_current().revision, "target")
            self.assertEqual(store.read_active_selection(), active)
            loaded = store.read_revision("target")
            self.assertEqual(loaded.role_values["api"].environment["APP_DATABASE_NAME"], "app_actual")
            self.assertNotIn(CONTROLLED_CAPABILITY_KEY, loaded.values)
            third = revision("third", APP_LOG_LEVEL="ERROR")
            with patch("runtime_release.core.fsync_directory"):
                store.force_pointer_for_test(third)
            with self.assertRaisesRegex(ReleaseError, "CURRENT_CONFIG_EXTERNAL_DRIFT"):
                store.publish(base_revision="base", revision=target)

    def test_revision_serialization_never_contains_secret_content(self) -> None:
        draft = actual_draft()
        revision = ConfigRevision.from_draft("r1", draft)
        raw = json.dumps(revision.to_mapping(), sort_keys=True)
        self.assertNotIn("actual-secret", raw)
        self.assertNotIn(CONTROLLED_CAPABILITY_KEY, revision.values)
        self.assertEqual(
            revision.capability_rules[CONTROLLED_CAPABILITY_KEY].resolver,
            "inherit_active",
        )


if __name__ == "__main__":
    unittest.main()
