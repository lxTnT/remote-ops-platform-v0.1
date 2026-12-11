"""Typed configuration, render and revision primitives for GOV-V2-02.

The module owns the configuration seam and bounded runtime Secret checks.
It does not sample an environment, talk to Docker/MySQL, or perform a control action. Callers hand
it an actual snapshot and, when Compose readback is needed, an adapter.  That
keeps the behaviour useful in a local fixture while leaving the real process
and capability seams to the parent and operations workers.
"""

from __future__ import annotations

import json
import os
import re
import ssl
import stat
import subprocess
import tempfile
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Mapping, Protocol, Sequence, runtime_checkable

from .core import (
    ReleaseError,
    atomic_write,
    canonical_bytes,
    file_identity,
    read_ordinary,
    sha256,
)


CONTROLLED_CAPABILITY_KEY = "APP_PROXMOX_BACKGROUND_REFRESH_ENABLED"
COLLABORATION_ENABLED_KEY = "REMOTE_OPS_COLLABORATION_ENABLED"
HOSPITAL_ACCESS_KEY = "REMOTE_OPS_HOSPITAL_ACCESS_ENFORCED"
COLLABORATION_FILES_KEY = "REMOTE_OPS_COLLABORATION_FILE_TRANSFER_ENABLED"
COLLABORATION_FILES_ROLE_KEY = "APP_COLLABORATION_FILE_TRANSFER_ENABLED"
GUACD_IMAGE_KEY = "REMOTE_OPS_GUACD_IMAGE"
STOCK_GUACD_IMAGE = "guacamole/guacd:1.6.0"
COLLABORATION_FILES_ROLES = frozenset({"api", "revoke-worker"})
COLLABORATION_ROLE_KEYS = {
    "api": "APP_COLLABORATION_ENABLED",
    "revoke-worker": "APP_COLLABORATION_ENABLED",
    "gateway": "GATEWAY_COLLABORATION_ENABLED",
    "guacamole": COLLABORATION_ENABLED_KEY,
}
HOSPITAL_ACCESS_ROLE_KEYS = {
    "api": "APP_HOSPITAL_ACCESS_ENFORCED",
    "revoke-worker": "APP_HOSPITAL_ACCESS_ENFORCED",
    "gateway": "GATEWAY_HOSPITAL_ACCESS_ENFORCED",
    "guacamole": HOSPITAL_ACCESS_KEY,
}
CONFIG_SCHEMA_VERSION = 2
CURRENT_CONFIG_FILE = "current-config.json"
ACTIVE_SELECTION_FILE = "active-deployment.json"
REVISION_DIRECTORY = "revisions"
AUTHORITATIVE_KEY_SOURCE_ID = "GOV_V2_01_CACHED_ENV_01"
AUTHORITATIVE_KEY_SOURCE_SHA256 = (
    "9367e7ff20d4e47437849916208c17b965dee2b17f1dc9c582ed47e170f98834"
)


# This is the complete key set present in the V0.2 P2-003 template.  The six
# recovered names absent from that template are added to the authoritative set
# below.  The consumer-only additions are kept in the schema as read/reference
# fields so actual role consumers remain visible without being counted as part
# of the original 113-name environment inventory.
TEMPLATE_KEYS: tuple[str, ...] = (
    "COMPOSE_PROJECT_NAME",
    "API_IMAGE",
    "GATEWAY_IMAGE",
    "FRONTEND_IMAGE",
    "FE012_21_IMAGE_REVISION",
    "FE012_21_PACKAGE_PROVENANCE_FILE",
    "FE012_21_HOST_BACKEND_DATABASE_URL",
    "FE012_21_HOST_GATEWAY_DATABASE_URL",
    "FE012_21_EVENT_CAPABILITIES",
    "APP_MYSQL_DATABASE",
    "APP_MYSQL_USER",
    "APP_DB_PASSWORD_FILE",
    "APP_DB_ROOT_PASSWORD_FILE",
    "GATEWAY_MYSQL_DATABASE",
    "GATEWAY_MYSQL_USER",
    "GATEWAY_DB_PASSWORD_FILE",
    "GATEWAY_DB_ROOT_PASSWORD_FILE",
    "GUACAMOLE_MYSQL_DATABASE",
    "GUACAMOLE_MYSQL_USER",
    "GUAC_DB_PASSWORD_FILE",
    "GUAC_DB_ROOT_PASSWORD_FILE",
    "APP_GATEWAY_KEY_FILE",
    "APP_CONTROL_KEY_FILE",
    "APP_EVENT_KEY_FILE",
    "GATEWAY_EXTENSION_KEY_FILE",
    "API_TLS_CERT_FILE",
    "API_TLS_KEY_FILE",
    "GATEWAY_TLS_CERT_FILE",
    "GATEWAY_TLS_KEY_FILE",
    "API_TLS_CA_FILE",
    "GATEWAY_TLS_CA_FILE",
    "PROXMOX_CA_CERT_HOST_PATH",
    "PROXMOX_API_TOKEN_FILE",
    "APP_PROXMOX_API_BASE_URL",
    "APP_PROXMOX_TIMEOUT_SECONDS",
    "APP_PROXMOX_REFRESH_BUDGET_SECONDS",
    "APP_PROXMOX_SNAPSHOT_MAX_AGE_SECONDS",
    CONTROLLED_CAPABILITY_KEY,
    "APP_PROXMOX_BACKGROUND_REFRESH_TARGET_SECONDS",
    "APP_PROXMOX_BACKGROUND_REFRESH_LEAD_SECONDS",
    "APP_PROXMOX_BACKGROUND_REFRESH_INTERVAL_SECONDS",
    "APP_PROXMOX_BACKGROUND_REFRESH_BATCH_SIZE",
    "APP_PROXMOX_BACKGROUND_REFRESH_ROUND_BUDGET_SECONDS",
    "APP_PROXMOX_BACKGROUND_REFRESH_REQUEST_TIMEOUT_SECONDS",
    "APP_PROXMOX_BACKGROUND_REFRESH_CONCURRENCY",
    "APP_PROXMOX_BACKGROUND_REFRESH_MIN_START_GAP_SECONDS",
    "APP_PROXMOX_BACKGROUND_REFRESH_CLAIM_LEASE_SECONDS",
    "APP_PROXMOX_BACKGROUND_REFRESH_BACKOFF_BASE_SECONDS",
    "APP_PROXMOX_BACKGROUND_REFRESH_BACKOFF_MAX_SECONDS",
    "APP_PROXMOX_BACKGROUND_REFRESH_SUCCESS_JITTER_SECONDS",
    "APP_PROXMOX_BACKGROUND_REFRESH_FAILURE_JITTER_RATIO",
    "GUACAMOLE_EXTENSION_JAR_HOST_PATH",
    "GUACAMOLE_EXTENSION_JAR_SHA256",
    "GUACAMOLE_ENTRYPOINT_HOST_PATH",
    "GUACAMOLE_CONNECTION_CATALOG_HOST_PATH",
    "BROWSER_TRANSPORT_MODE",
    "BROWSER_NGINX_TEMPLATE",
    "BROWSER_NGINX_CONFIG_FILE",
    "GATEWAY_BROWSER_ALLOWED_ORIGINS",
    "GATEWAY_HANDOFF_ALLOWED_PATHS",
    "GATEWAY_GUACAMOLE_BROWSER_ORIGIN",
    "GATEWAY_LAUNCH_TTL_SECONDS",
    "GATEWAY_BROWSER_TICKET_TTL_SECONDS",
    "GATEWAY_BROWSER_SESSION_REAP_GRACE_SECONDS",
    "GATEWAY_BROWSER_SESSION_REAP_INTERVAL_SECONDS",
    "APP_CORS_ORIGINS",
    "APP_P2_003E_ACCEPTANCE_UI_ENABLED",
    "APP_P2_003E_ACCEPTANCE_GATE_TTL_SECONDS",
    "API_BIND_PORT",
    "GATEWAY_BIND_PORT",
    "GUACAMOLE_BIND_PORT",
    "GUACAMOLE_SESSION_STATUS_POLL_MILLIS",
    "GUACAMOLE_TRANSFER_STATUS_POLL_MILLIS",
    "APP_GUACAMOLE_DISCONNECT_ALERT_SECONDS",
    "APP_GUACAMOLE_REVOKE_MAX_ATTEMPTS",
    "APP_GUACAMOLE_REVOKE_RETRY_SECONDS",
    "APP_GUACAMOLE_REVOKE_LEASE_SECONDS",
    "APP_WORKSPACE_DISCONNECT_GRACE_SECONDS",
    "APP_WORKSPACE_EXPIRY_SCAN_INTERVAL_SECONDS",
    "APP_WORKSPACE_EXPIRY_SCAN_BATCH_SIZE",
    "APP_WORKSPACE_RELEASE_FINALIZE_BATCH_SIZE",
    "APP_FILE_TRANSFER_ENABLED",
    "APP_FILE_TRANSFER_VOLUME_LIMIT_RATIO",
    "APP_FILE_TRANSFER_HOST_MIN_FREE_BYTES",
    "APP_FILE_TRANSFER_DIRECTORY_GID",
    "APP_FILE_TRANSFER_OUTBOX_RETRY_SECONDS",
    "APP_FILE_TRANSFER_OUTBOX_LEASE_SECONDS",
    "APP_FILE_TRANSFER_OUTBOX_MAX_ATTEMPTS",
    "APP_FILE_TRANSFER_RELEASE_WAIT_SECONDS",
    "FRONTEND_BIND_PORT",
    "P2_003_INGRESS_EGRESS_EVIDENCE_FILE",
    "P2_003_FEISHU_EGRESS_EVIDENCE_FILE",
    "P2_003_RDP_EGRESS_EVIDENCE_FILE",
    "P2_003_PROXMOX_EGRESS_EVIDENCE_FILE",
    "P2_003E_FIXTURE_FILE",
    "APP_FEISHU_APP_ID",
    "APP_FEISHU_API_BASE_URL",
    "APP_FEISHU_BASE_APP_TOKEN_FILE",
    "APP_FEISHU_APP_SECRET_FILE",
    "APP_FEISHU_BASE_TABLE_ID",
    "APP_FEISHU_BASE_VIEW_ID",
    "APP_FEISHU_BASE_FIELD_MAPPING",
    "APP_FEISHU_SYNC_PAGE_SIZE",
    "APP_FEISHU_SYNC_TIMEOUT_SECONDS",
    "APP_FEISHU_SYNC_MAX_RETRIES",
    "APP_FEISHU_SYNC_INTERVAL_SECONDS",
    "APP_FEISHU_OAUTH_ENABLED",
)


# Names observed in the actual Compose/scripts consumer set but absent from
# the old .env.example.  They are intentionally explicit instead of being
# silently generated from a shell scan at runtime.
CONSUMER_ONLY_KEYS: tuple[str, ...] = (
    COLLABORATION_ENABLED_KEY,
    HOSPITAL_ACCESS_KEY,
    COLLABORATION_FILES_KEY,
    GUACD_IMAGE_KEY,
    "APP_RESOURCE_ONBOARDING_ENABLED",
    "APP_RESOURCE_ONBOARDING_SOCKET_PATH",
    "APP_COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_ENABLED",
    "RESOURCE_ONBOARDING_SOCKET_HOST_DIRECTORY",
    "RESOURCE_ONBOARDING_SOCKET_GID",
    "APP_REGISTRATION_SOURCE_JSON",
    "APP_REGISTRATION_ENABLED",
    "REGISTRATION_SOURCE_PROOF_FILE",
    "REGISTRATION_SOURCE_PROOF_SHA256",
    "APP_ENVIRONMENT",
    "APP_LOCAL_PASSWORD_ENABLED",
    "APP_LOG_LEVEL",
    "APP_MYSQL_VOLUME_NAME",
    "GATEWAY_LOG_LEVEL",
    "GATEWAY_MYSQL_VOLUME_NAME",
    "GUAC_MYSQL_VOLUME_NAME",
    "GUAC_SCHEMA_VOLUME_NAME",
    "GUAC_TRANSFER_VOLUME_NAME",
    "APP_PROXMOX_API_TOKEN",
    "APP_RUNTIME_DB_PASSWORD_FILE",
    "FE012_21_EVENT_CONTRACT_VERSION",
    "FE012_21_HOST_DATABASE_URL",
    "FE012_21_HOST_ROLE",
    "FE012_21_PREFLIGHT_MODE",
    "REMOTE_OPS_CONNECTION_CATALOG_FILE",
    "REMOTE_OPS_TRANSFER_GID",
)

LDAP_DEFAULTS = {
    'APP_LDAP_ENABLED': 'false', 'APP_LDAP_HOST': '', 'APP_LDAP_PORT': '389',
    'APP_LDAP_TRANSPORT': 'starttls',
    'APP_LDAP_UPN_SUFFIX': '', 'APP_LDAP_BASE_DN': '', 'APP_LDAP_DIRECTORY_ID': '',
    'APP_LDAP_NETBIOS_DOMAIN': '',
    'APP_LDAP_QUERY_USERNAME': '', 'APP_LDAP_QUERY_PASSWORD_FILE': '', 'APP_LDAP_CA_FILE': '',
    'APP_LDAP_CONNECT_TIMEOUT_SECONDS': '5', 'APP_LDAP_RECEIVE_TIMEOUT_SECONDS': '5',
    'APP_LDAP_REQUEST_TIMEOUT_SECONDS': '20', 'APP_LDAP_RECHECK_SECONDS': '300',
    'APP_LDAP_LOGIN_MAX_ATTEMPTS': '5', 'APP_LDAP_LOGIN_LOCK_SECONDS': '900',
    'APP_LDAP_SELF_SERVICE_ENABLED': 'false',
    'APP_LDAP_QUERY_PASSWORD_SOURCE_SHA256': '', 'APP_LDAP_CA_SOURCE_SHA256': '',
}
LDAP_LEGACY_SUFFIX = "APP_LDAP_UPN_SUFFIX"
LDAP_DIRECTORY_LOOKUP = "directory_attributes"
LDAP_DIRECTORY_LOOKUP_MARKER = "# remoteops-ldap-login: " + LDAP_DIRECTORY_LOOKUP
LDAP_DIRECT_BIND_MARKER = "# remoteops-ldap-direct-bind: netbios"
LDAP_SELF_SERVICE_KEY = "APP_LDAP_SELF_SERVICE_ENABLED"
LDAP_REVOKE_POLICY_FIELD = "APP_LDAP_RECHECK_SECONDS"
LDAP_REVOKE_COMPAT_SOURCE = "fa9799421524673b67e7417d0a8308d00725ec64"
LDAP_REVOKE_COMPAT_VERSION = "v0.18.1-rc.1"
_LDAP_REVOKE_COMPAT_TEMPLATE = "e78cb6da4217de14610a96ac8fa09e4f0b9dcb7d28c5adb0cd21377db7af0fe3"
LDAP_WORKER_POLICY_KEYS = frozenset({
    "APP_LDAP_ENABLED", "APP_LDAP_DIRECTORY_ID", "APP_LDAP_RECHECK_SECONDS",
})
LDAP_SECRET_TARGETS = {'ldap_query_password': ('APP_LDAP_QUERY_PASSWORD_FILE', '/run/secrets/ldap_query_password'),
                       'ldap_ca': ('APP_LDAP_CA_FILE', '/run/secrets/ldap_ca')}
LDAP_SOURCE_HASHES = {'ldap_query_password':'APP_LDAP_QUERY_PASSWORD_SOURCE_SHA256', 'ldap_ca':'APP_LDAP_CA_SOURCE_SHA256'}
TEMPLATE_KEYS = (*TEMPLATE_KEYS, *LDAP_DEFAULTS)

AUTHORITATIVE_KEY_NAMES: tuple[str, ...] = tuple(
    sorted(
        {
            *(key for key in TEMPLATE_KEYS if key not in LDAP_DEFAULTS),
            "APP_MYSQL_VOLUME_NAME",
            "GATEWAY_MYSQL_VOLUME_NAME",
            "GUAC_MYSQL_VOLUME_NAME",
            "GUAC_SCHEMA_VOLUME_NAME",
            "GUAC_TRANSFER_VOLUME_NAME",
            "OFFLINE_IMAGE_DIR",
        }
    )
)


GENERATED_KEYS = frozenset(
    {
        "API_IMAGE",
        "GATEWAY_IMAGE",
        "FRONTEND_IMAGE",
        COLLABORATION_FILES_KEY,
        GUACD_IMAGE_KEY,
        "FE012_21_IMAGE_REVISION",
        "FE012_21_PACKAGE_PROVENANCE_FILE",
        "GUACAMOLE_EXTENSION_JAR_HOST_PATH",
        "GUACAMOLE_EXTENSION_JAR_SHA256",
        "BROWSER_NGINX_TEMPLATE",
        "BROWSER_NGINX_CONFIG_FILE",
        "APP_PROXMOX_API_TOKEN",
        "APP_RUNTIME_DB_PASSWORD_FILE",
        "FE012_21_EVENT_CONTRACT_VERSION",
        "FE012_21_HOST_DATABASE_URL",
        "FE012_21_HOST_ROLE",
        "FE012_21_PREFLIGHT_MODE",
        "REMOTE_OPS_CONNECTION_CATALOG_FILE",
        "REMOTE_OPS_TRANSFER_GID",
        "OFFLINE_IMAGE_DIR",
    }
)


INTEGER_KEYS = frozenset(
    key
    for key in (
        *TEMPLATE_KEYS,
        *CONSUMER_ONLY_KEYS,
    )
    if key.endswith(
        (
            "_SECONDS",
            "_MILLIS",
            "_PORT",
            "_SIZE",
            "_ATTEMPTS",
            "_RETRIES",
            "_CONCURRENCY",
            "_BYTES",
            "_GID",
        )
    )
    and not key.endswith("_RATIO")
)
FLOAT_KEYS = frozenset(
    {
        "APP_FILE_TRANSFER_VOLUME_LIMIT_RATIO",
        "APP_PROXMOX_BACKGROUND_REFRESH_FAILURE_JITTER_RATIO",
    }
)
BOOL_KEYS = frozenset(
    {
        'APP_LDAP_ENABLED',
        "APP_LDAP_SELF_SERVICE_ENABLED",
        "APP_RESOURCE_ONBOARDING_ENABLED",
        COLLABORATION_ENABLED_KEY,
        HOSPITAL_ACCESS_KEY,
        COLLABORATION_FILES_KEY,
        "APP_COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_ENABLED",
        CONTROLLED_CAPABILITY_KEY,
        "APP_FILE_TRANSFER_ENABLED",
        "APP_P2_003E_ACCEPTANCE_UI_ENABLED",
        "APP_FEISHU_OAUTH_ENABLED",
        "APP_LOCAL_PASSWORD_ENABLED",
    }
)
JSON_KEYS = frozenset(
    {
        "APP_CORS_ORIGINS",
        "GATEWAY_BROWSER_ALLOWED_ORIGINS",
        "GATEWAY_HANDOFF_ALLOWED_PATHS",
        "APP_FEISHU_BASE_FIELD_MAPPING",
    }
)
SECRET_REF_KEYS = frozenset(
    key
    for key in (*TEMPLATE_KEYS, *CONSUMER_ONLY_KEYS)
    if key.endswith("_FILE") or key.endswith("_TOKEN") or key.endswith("_SECRET")
)


@dataclass(frozen=True)
class FieldSpec:
    name: str
    ownership: str
    value_type: str = "string"
    roles: tuple[str, ...] = ()
    secret_ref: bool = False
    writable: bool = True
    source: str = "template"

    def normalize(self, value: Any) -> str:
        if self.name == "APP_COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_ENABLED" and isinstance(value, str):
            if value not in {"true", "false"}:
                raise _error("CONFIG_INVALID_VALUE")
        if self.name == "APP_REGISTRATION_SOURCE_JSON" and value:
            from .c2_shared import source
            try:
                return source.canonical(source.parse_source(value).mapping()).decode('utf-8')
            except (ValueError, TypeError):
                raise _error('REGISTRATION_SOURCE_INVALID') from None
        if self.name == "APP_REGISTRATION_ENABLED":
            if str(value).lower() not in {'true','false'}:
                raise _error('REGISTRATION_SOURCE_INVALID')
            return str(value).lower()
        if isinstance(value, bool):
            text = "true" if value else "false"
        elif value is None:
            text = ""
        elif self.value_type == "json" and not isinstance(value, str):
            text = json.dumps(
                value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            )
        else:
            text = str(value)
        if self.value_type == "bool":
            lowered = text.strip().lower()
            if lowered not in {"true", "false"}:
                raise _error("CONFIG_INVALID_VALUE")
            return lowered
        if self.value_type == "int":
            if not re.fullmatch(r"[0-9]+", text.strip()):
                raise _error("CONFIG_INVALID_VALUE")
            return str(int(text.strip()))
        if self.value_type == "float":
            try:
                number = float(text.strip())
            except ValueError as exc:
                raise _error("CONFIG_INVALID_VALUE") from exc
            if number != number or number in {float("inf"), float("-inf")}:
                raise _error("CONFIG_INVALID_VALUE")
            return format(number, ".15g")
        if self.value_type == "json":
            try:
                parsed = json.loads(text)
            except (TypeError, ValueError) as exc:
                raise _error("CONFIG_INVALID_VALUE") from exc
            return json.dumps(
                parsed, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            )
        if "\x00" in text or "\r" in text or "\n" in text:
            raise _error("CONFIG_INVALID_VALUE")
        return text


@dataclass(frozen=True)
class ConfigSchema:
    fields: Mapping[str, FieldSpec]
    authoritative_expected_count: int = 113
    authoritative_key_names: tuple[str, ...] = AUTHORITATIVE_KEY_NAMES
    unresolved_authoritative_names: tuple[str, ...] = ()

    def field(self, name: str) -> FieldSpec | None:
        return self.fields.get(name)

    @property
    def authoritative_coverage_complete(self) -> bool:
        return (
            not self.unresolved_authoritative_names
            and len(set(self.authoritative_key_names))
            == len(self.authoritative_key_names)
            and len(self.authoritative_key_names) == self.authoritative_expected_count
        )

    def validate_keys(
        self, values: Mapping[str, Any], *, allow_unknown: bool = False
    ) -> None:
        unknown = sorted(set(values) - set(self.fields))
        if unknown and not allow_unknown:
            raise _error("CONFIG_UNKNOWN_KEY")

    def normalize(
        self,
        values: Mapping[str, Any],
        *,
        allow_unknown: bool = False,
        include_defaults: bool = False,
    ) -> dict[str, str]:
        self.validate_keys(values, allow_unknown=allow_unknown)
        normalized: dict[str, str] = {}
        if include_defaults:
            normalized.update(self.example_values())
        for name, value in values.items():
            spec = self.fields.get(name)
            if spec is None:
                if allow_unknown:
                    normalized[name] = str(value)
                continue
            normalized[name] = spec.normalize(value)
        return normalized

    def example_values(self) -> dict[str, str]:
        result: dict[str, str] = {}
        for name, spec in self.fields.items():
            if name in LDAP_DEFAULTS:
                continue  # Historical disabled revisions have no directory fields.
            if name in {'APP_RESOURCE_ONBOARDING_ENABLED','APP_RESOURCE_ONBOARDING_SOCKET_PATH',
                        'APP_COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_ENABLED',
                        'RESOURCE_ONBOARDING_SOCKET_HOST_DIRECTORY','RESOURCE_ONBOARDING_SOCKET_GID',
                        'APP_REGISTRATION_SOURCE_JSON','APP_REGISTRATION_ENABLED',
                        'REGISTRATION_SOURCE_PROOF_FILE','REGISTRATION_SOURCE_PROOF_SHA256',
                        HOSPITAL_ACCESS_KEY, COLLABORATION_FILES_KEY, GUACD_IMAGE_KEY}:
                continue  # Optional extension is absent in historical examples/revisions.
            if spec.value_type == "bool":
                value: Any = False
            elif spec.value_type == "int":
                value = 0
            elif spec.value_type == "float":
                value = 0.0
            elif spec.value_type == "json":
                value = {} if "MAPPING" in name else []
            elif spec.secret_ref:
                value = f"./runtime/secrets/{name.lower()}"
            elif name.endswith("_URL"):
                value = "https://synthetic.invalid/"
            elif name.endswith("_IMAGE"):
                value = f"synthetic/{name.lower()}:test"
            elif name.endswith("_SHA256"):
                value = "0" * 64
            elif name == "COMPOSE_PROJECT_NAME":
                value = "remote-ops-synthetic"
            else:
                value = f"synthetic-{name.lower()}"
            result[name] = spec.normalize(value)
        return result

    @classmethod
    def from_sources(cls, env_text: str, compose_text: str = "") -> "ConfigSchema":
        parsed = parse_env(env_text, schema=None)
        names = set(parsed)
        names.update(
            match.group(1)
            for match in re.finditer(r"\$\{([A-Z][A-Z0-9_]*)", compose_text)
        )
        names.update(CONSUMER_ONLY_KEYS)
        return _schema_for_names(names)

    @classmethod
    def from_authoritative_names(
        cls,
        names: Iterable[str],
        *,
        consumer_names: Iterable[str] = CONSUMER_ONLY_KEYS,
    ) -> "ConfigSchema":
        authoritative = tuple(sorted(str(name) for name in names))
        if len(set(authoritative)) != len(authoritative):
            raise _error("CONFIG_DUPLICATE_KEY")
        schema = _schema_for_names((*authoritative, *consumer_names))
        return ConfigSchema(
            fields=schema.fields,
            authoritative_expected_count=len(authoritative),
            authoritative_key_names=authoritative,
            unresolved_authoritative_names=tuple(
                sorted(set(authoritative) - set(schema.fields))
            ),
        )


def _schema_for_names(names: Iterable[str]) -> ConfigSchema:
    fields: dict[str, FieldSpec] = {}
    for name in sorted(set(names)):
        if name in GENERATED_KEYS:
            ownership = "generated"
        elif name == CONTROLLED_CAPABILITY_KEY:
            ownership = "controlled_capability"
        else:
            ownership = "environment"
        value_type = "string"
        if name in BOOL_KEYS:
            value_type = "bool"
        elif name in INTEGER_KEYS:
            value_type = "int"
        elif name in FLOAT_KEYS:
            value_type = "float"
        elif name in JSON_KEYS:
            value_type = "json"
        fields[name] = FieldSpec(
            name=name,
            ownership=ownership,
            value_type=value_type,
            secret_ref=name in SECRET_REF_KEYS,
            source="template" if name in TEMPLATE_KEYS else "consumer",
        )
    unresolved = tuple(sorted(set(AUTHORITATIVE_KEY_NAMES) - set(names)))
    return ConfigSchema(
        fields,
        authoritative_key_names=AUTHORITATIVE_KEY_NAMES,
        unresolved_authoritative_names=unresolved,
    )


DEFAULT_SCHEMA = _schema_for_names(
    (*TEMPLATE_KEYS, *CONSUMER_ONLY_KEYS, *AUTHORITATIVE_KEY_NAMES)
)


@dataclass(frozen=True)
class SourceIdentity:
    version_root: str
    source_commit: str
    material_digest: str | None = None

    def to_mapping(self) -> dict[str, str]:
        result = {
            "version_root": self.version_root,
            "source_commit": self.source_commit,
        }
        if self.material_digest:
            result["material_digest"] = self.material_digest
        return result


@dataclass(frozen=True)
class CapabilityObservation:
    key: str
    value: bool
    resolver: str
    validated: bool
    source_commit: str
    config_revision: str | None = None

    def to_mapping(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "value": self.value,
            "resolver": self.resolver,
            "validated": self.validated,
            "source_commit": self.source_commit,
            "config_revision": self.config_revision,
        }


@dataclass(frozen=True)
class CapabilityRule:
    key: str
    resolver: str = "inherit_active"

    def __post_init__(self) -> None:
        if self.key != CONTROLLED_CAPABILITY_KEY or self.resolver != "inherit_active":
            raise _error("CAPABILITY_RULE_INVALID")

    def to_mapping(self) -> dict[str, str]:
        return {"key": self.key, "resolver": self.resolver}


@runtime_checkable
class CapabilityResolver(Protocol):
    """Read and validate an owned capability; it intentionally has no setter."""

    def resolve(
        self,
        *,
        environment: str,
        version_root: str,
        source_commit: str,
        config_revision: str | None,
    ) -> CapabilityObservation: ...


@dataclass(frozen=True)
class DatabaseClient:
    client: str
    database_role: str
    host: str
    port: int
    database: str
    username: str
    password_ref: str

    def to_mapping(self) -> dict[str, Any]:
        return {
            "client": self.client,
            "database_role": self.database_role,
            "host": self.host,
            "port": self.port,
            "database": self.database,
            "username": self.username,
            "password_ref": self.password_ref,
        }


APP_DATABASE_CLIENTS: tuple[str, ...] = (
    "api",
    "sync-worker",
    "revoke-worker",
    "proxmox-refresh-worker",
)
APP_DATABASE_INIT_CLIENTS: tuple[str, ...] = (
    "app-migrate",
    "admin-cli",
    "p2-003e-readiness",
)
GATEWAY_DATABASE_CLIENTS: tuple[str, ...] = (
    "gateway",
    "gateway-worker",
)
GATEWAY_DATABASE_INIT_CLIENTS: tuple[str, ...] = ("gateway-migrate",)
GUAC_DATABASE_CLIENTS: tuple[str, ...] = ("guacamole",)
GUAC_DATABASE_INIT_CLIENTS: tuple[str, ...] = ("guac-db-init",)

ROLE_LOCAL_DATABASE_KEYS = frozenset(
    {
        "APP_DATABASE_HOST",
        "APP_DATABASE_PORT",
        "APP_DATABASE_NAME",
        "APP_DATABASE_USER",
        "GATEWAY_DATABASE_HOST",
        "GATEWAY_DATABASE_PORT",
        "GATEWAY_DATABASE_NAME",
        "GATEWAY_DATABASE_USER",
        "MYSQL_DATABASE",
        "MYSQL_USER",
        "MYSQL_USERNAME",
        "MYSQL_HOST",
        "MYSQL_HOSTNAME",
    }
)

# Complete actual Compose snapshots include infrastructure services as well as
# the seven application DB clients.  These services carry their own MySQL
# bootstrap fields (and, for guacd, a bounded log-level field) but do not map
# to a writable revision client.  Keep this allowlist role-specific below so
# arbitrary unknown role keys still fail closed.
DATABASE_INFRASTRUCTURE_ROLES = {
    "app-mysql": ("APP_MYSQL_DATABASE", "APP_MYSQL_USER"),
    "gateway-db": ("GATEWAY_MYSQL_DATABASE", "GATEWAY_MYSQL_USER"),
    "guac-db": ("GUACAMOLE_MYSQL_DATABASE", "GUACAMOLE_MYSQL_USER"),
}
NON_DATABASE_RUNTIME_ROLE_KEYS = {
    "frontend": frozenset(),
    "guacd": frozenset({"LOG_LEVEL"}),
}
DATABASE_INFRASTRUCTURE_LOCAL_KEYS = frozenset(
    {
        "MYSQL_DATABASE",
        "MYSQL_USER",
        "MYSQL_PASSWORD_FILE",
        "MYSQL_ROOT_PASSWORD_FILE",
    }
)

# Complete role environment keys copied from the fixed P2-003 Compose
# service declarations.  Interpolated values are sourced from DEFAULT_SCHEMA
# (or the resolver for the controlled capability); literal and secret-file
# paths are role-local facts and remain in the RoleSnapshot.  Keeping this
# per-role allowlist preserves the actual environment while rejecting a
# producer key that is not expressed by the fixed template/consumer set.
ROLE_ENVIRONMENT_KEYS = {
    "app-mysql": DATABASE_INFRASTRUCTURE_LOCAL_KEYS,
    "api": frozenset(
        {
            "APP_API_TLS_CERT_FILE",
            "APP_API_TLS_KEY_FILE",
            "APP_BROWSER_TRANSPORT_MODE",
            "APP_CORS_ORIGINS",
            "APP_DATABASE_HOST",
            "APP_DATABASE_NAME",
            "APP_DATABASE_PORT",
            "APP_DATABASE_USER",
            "APP_ENVIRONMENT",
            "APP_FEISHU_OAUTH_ENABLED",
            "APP_FILE_TRANSFER_DIRECTORY_GID",
            "APP_FILE_TRANSFER_DIRECTORY_ROOT",
            "APP_FILE_TRANSFER_ENABLED",
            "APP_FILE_TRANSFER_HOST_MIN_FREE_BYTES",
            "APP_FILE_TRANSFER_OUTBOX_LEASE_SECONDS",
            "APP_FILE_TRANSFER_OUTBOX_MAX_ATTEMPTS",
            "APP_FILE_TRANSFER_OUTBOX_RETRY_SECONDS",
            "APP_FILE_TRANSFER_RELEASE_WAIT_SECONDS",
            "APP_FILE_TRANSFER_VOLUME_LIMIT_RATIO",
            "APP_GUACAMOLE_DISCONNECT_ALERT_SECONDS",
            "APP_GUACAMOLE_GATEWAY_CA_CERT_FILE",
            "APP_GUACAMOLE_GATEWAY_URL",
            "APP_LOCAL_PASSWORD_ENABLED",
            "APP_LOG_LEVEL",
            "APP_P2_003E_ACCEPTANCE_GATE_TTL_SECONDS",
            "APP_P2_003E_ACCEPTANCE_UI_ENABLED",
            "APP_PROXMOX_API_BASE_URL",
            "APP_PROXMOX_CA_CERT_FILE",
            "APP_PROXMOX_REFRESH_BUDGET_SECONDS",
            "APP_PROXMOX_SNAPSHOT_MAX_AGE_SECONDS",
            "APP_PROXMOX_TIMEOUT_SECONDS",
            "EVENT_CONTRACT_VERSION",
            "FE012_21_EVENT_CAPABILITIES",
            "FE012_21_EVENT_CONTRACT_VERSION",
        }
    ),
    "frontend": frozenset(),
    "sync-worker": frozenset(
        {
            "APP_BROWSER_TRANSPORT_MODE",
            "APP_CORS_ORIGINS",
            "APP_DATABASE_HOST",
            "APP_DATABASE_NAME",
            "APP_DATABASE_PORT",
            "APP_DATABASE_USER",
            "APP_ENVIRONMENT",
            "APP_FEISHU_API_BASE_URL",
            "APP_FEISHU_APP_ID",
            "APP_FEISHU_APP_SECRET_FILE",
            "APP_FEISHU_BASE_APP_TOKEN_FILE",
            "APP_FEISHU_BASE_FIELD_MAPPING",
            "APP_FEISHU_BASE_TABLE_ID",
            "APP_FEISHU_BASE_VIEW_ID",
            "APP_FEISHU_SYNC_INTERVAL_SECONDS",
            "APP_FEISHU_SYNC_MAX_RETRIES",
            "APP_FEISHU_SYNC_PAGE_SIZE",
            "APP_FEISHU_SYNC_TIMEOUT_SECONDS",
            "EVENT_CONTRACT_VERSION",
            "FE012_21_EVENT_CAPABILITIES",
            "FE012_21_EVENT_CONTRACT_VERSION",
        }
    ),
    "revoke-worker": frozenset(
        {
            "APP_BROWSER_TRANSPORT_MODE",
            "APP_CORS_ORIGINS",
            "APP_DATABASE_HOST",
            "APP_DATABASE_NAME",
            "APP_DATABASE_PORT",
            "APP_DATABASE_USER",
            "APP_ENVIRONMENT",
            "APP_FILE_TRANSFER_DIRECTORY_GID",
            "APP_FILE_TRANSFER_DIRECTORY_ROOT",
            "APP_FILE_TRANSFER_ENABLED",
            "APP_FILE_TRANSFER_HOST_MIN_FREE_BYTES",
            "APP_FILE_TRANSFER_OUTBOX_LEASE_SECONDS",
            "APP_FILE_TRANSFER_OUTBOX_MAX_ATTEMPTS",
            "APP_FILE_TRANSFER_OUTBOX_RETRY_SECONDS",
            "APP_FILE_TRANSFER_RELEASE_WAIT_SECONDS",
            "APP_FILE_TRANSFER_VOLUME_LIMIT_RATIO",
            "APP_GUACAMOLE_DISCONNECT_ALERT_SECONDS",
            "APP_GUACAMOLE_GATEWAY_CA_CERT_FILE",
            "APP_GUACAMOLE_GATEWAY_URL",
            "APP_GUACAMOLE_REVOKE_LEASE_SECONDS",
            "APP_GUACAMOLE_REVOKE_MAX_ATTEMPTS",
            "APP_GUACAMOLE_REVOKE_RETRY_SECONDS",
            "APP_PROXMOX_API_BASE_URL",
            "APP_PROXMOX_CA_CERT_FILE",
            "APP_PROXMOX_REFRESH_BUDGET_SECONDS",
            "APP_PROXMOX_SNAPSHOT_MAX_AGE_SECONDS",
            "APP_PROXMOX_TIMEOUT_SECONDS",
            "APP_WORKSPACE_DISCONNECT_GRACE_SECONDS",
            "APP_WORKSPACE_EXPIRY_SCAN_BATCH_SIZE",
            "APP_WORKSPACE_EXPIRY_SCAN_INTERVAL_SECONDS",
            "APP_WORKSPACE_RELEASE_FINALIZE_BATCH_SIZE",
            "EVENT_CONTRACT_VERSION",
            "FE012_21_EVENT_CAPABILITIES",
            "FE012_21_EVENT_CONTRACT_VERSION",
        }
    ),
    "proxmox-refresh-worker": frozenset(
        {
            "APP_DATABASE_HOST",
            "APP_DATABASE_NAME",
            "APP_DATABASE_PORT",
            "APP_DATABASE_USER",
            "APP_PROXMOX_API_BASE_URL",
            "APP_PROXMOX_BACKGROUND_REFRESH_BACKOFF_BASE_SECONDS",
            "APP_PROXMOX_BACKGROUND_REFRESH_BACKOFF_MAX_SECONDS",
            "APP_PROXMOX_BACKGROUND_REFRESH_BATCH_SIZE",
            "APP_PROXMOX_BACKGROUND_REFRESH_CLAIM_LEASE_SECONDS",
            "APP_PROXMOX_BACKGROUND_REFRESH_CONCURRENCY",
            CONTROLLED_CAPABILITY_KEY,
            "APP_PROXMOX_BACKGROUND_REFRESH_FAILURE_JITTER_RATIO",
            "APP_PROXMOX_BACKGROUND_REFRESH_INTERVAL_SECONDS",
            "APP_PROXMOX_BACKGROUND_REFRESH_LEAD_SECONDS",
            "APP_PROXMOX_BACKGROUND_REFRESH_MIN_START_GAP_SECONDS",
            "APP_PROXMOX_BACKGROUND_REFRESH_REQUEST_TIMEOUT_SECONDS",
            "APP_PROXMOX_BACKGROUND_REFRESH_ROUND_BUDGET_SECONDS",
            "APP_PROXMOX_BACKGROUND_REFRESH_SUCCESS_JITTER_SECONDS",
            "APP_PROXMOX_BACKGROUND_REFRESH_TARGET_SECONDS",
            "APP_PROXMOX_CA_CERT_FILE",
            "APP_PROXMOX_SNAPSHOT_MAX_AGE_SECONDS",
            "EVENT_CONTRACT_VERSION",
            "FE012_21_EVENT_CAPABILITIES",
            "FE012_21_EVENT_CONTRACT_VERSION",
        }
    ),
    "gateway-db": DATABASE_INFRASTRUCTURE_LOCAL_KEYS,
    "gateway": frozenset(
        {
            "EVENT_CONTRACT_VERSION",
            "FE012_21_EVENT_CAPABILITIES",
            "FE012_21_EVENT_CONTRACT_VERSION",
            "GATEWAY_API_BASE_URL",
            "GATEWAY_BROWSER_ALLOWED_ORIGINS",
            "GATEWAY_BROWSER_SESSION_REAP_GRACE_SECONDS",
            "GATEWAY_BROWSER_SESSION_REAP_INTERVAL_SECONDS",
            "GATEWAY_BROWSER_TICKET_TTL_SECONDS",
            "GATEWAY_BROWSER_TRANSPORT_MODE",
            "GATEWAY_DATABASE_HOST",
            "GATEWAY_DATABASE_NAME",
            "GATEWAY_DATABASE_PORT",
            "GATEWAY_DATABASE_USER",
            "GATEWAY_ENVIRONMENT",
            "GATEWAY_GUACAMOLE_BROWSER_ORIGIN",
            "GATEWAY_HANDOFF_ALLOWED_PATHS",
            "GATEWAY_LAUNCH_TTL_SECONDS",
            "GATEWAY_LOG_LEVEL",
            "GATEWAY_TLS_CERT_FILE",
            "GATEWAY_TLS_KEY_FILE",
        }
    ),
    "gateway-worker": frozenset(
        {
            "EVENT_CONTRACT_VERSION",
            "FE012_21_EVENT_CAPABILITIES",
            "FE012_21_EVENT_CONTRACT_VERSION",
            "GATEWAY_API_BASE_URL",
            "GATEWAY_BROWSER_ALLOWED_ORIGINS",
            "GATEWAY_BROWSER_SESSION_REAP_GRACE_SECONDS",
            "GATEWAY_BROWSER_SESSION_REAP_INTERVAL_SECONDS",
            "GATEWAY_BROWSER_TICKET_TTL_SECONDS",
            "GATEWAY_BROWSER_TRANSPORT_MODE",
            "GATEWAY_DATABASE_HOST",
            "GATEWAY_DATABASE_NAME",
            "GATEWAY_DATABASE_PORT",
            "GATEWAY_DATABASE_USER",
            "GATEWAY_ENVIRONMENT",
            "GATEWAY_GUACAMOLE_BROWSER_ORIGIN",
            "GATEWAY_HANDOFF_ALLOWED_PATHS",
            "GATEWAY_LAUNCH_TTL_SECONDS",
        }
    ),
    "guac-db": DATABASE_INFRASTRUCTURE_LOCAL_KEYS,
    "guacd": frozenset({"LOG_LEVEL"}),
    "guacamole": frozenset(
        {
            "GUACD_HOSTNAME",
            "MYSQL_DATABASE",
            "MYSQL_HOSTNAME",
            "MYSQL_PASSWORD_FILE",
            "MYSQL_USERNAME",
            "REMOTE_OPS_CONNECTION_CATALOG_FILE",
            "REMOTE_OPS_EXTENSION_KEY_FILE",
            "REMOTE_OPS_GATEWAY_CA_FILE",
            "REMOTE_OPS_GATEWAY_URL",
            "REMOTE_OPS_SESSION_COOKIE_NAME",
            "REMOTE_OPS_SESSION_STATUS_POLL_MILLIS",
            "REMOTE_OPS_TICKET_COOKIE_NAME",
            "REMOTE_OPS_TRANSFER_GID",
            "REMOTE_OPS_TRANSFER_STATUS_POLL_MILLIS",
            "WEBAPP_CONTEXT",
        }
    ),
}


SERVICE_PREFLIGHT_ROLES = frozenset(
    {'api', 'gateway', 'gateway-worker', 'proxmox-refresh-worker', 'revoke-worker', 'sync-worker'}
)
ROLE_ENVIRONMENT_KEYS['api'] = ROLE_ENVIRONMENT_KEYS['api'] | (frozenset(LDAP_DEFAULTS)-set(LDAP_SOURCE_HASHES.values()))
ROLE_ENVIRONMENT_KEYS['revoke-worker'] |= LDAP_WORKER_POLICY_KEYS
for _service_role in SERVICE_PREFLIGHT_ROLES:
    ROLE_ENVIRONMENT_KEYS[_service_role] = ROLE_ENVIRONMENT_KEYS[_service_role] | {'FE012_21_PREFLIGHT_MODE'}
ROLE_ENVIRONMENT_KEYS['api'] = ROLE_ENVIRONMENT_KEYS['api'] | {'APP_REGISTRATION_SOURCE_JSON', 'APP_REGISTRATION_ENABLED'}
ROLE_ENVIRONMENT_KEYS['api'] = ROLE_ENVIRONMENT_KEYS['api'] | {'APP_RESOURCE_ONBOARDING_ENABLED', 'APP_RESOURCE_ONBOARDING_SOCKET_PATH'}
ROLE_ENVIRONMENT_KEYS['api'] = ROLE_ENVIRONMENT_KEYS['api'] | {'APP_COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_ENABLED'}
for _role, _key in COLLABORATION_ROLE_KEYS.items():
    ROLE_ENVIRONMENT_KEYS[_role] = ROLE_ENVIRONMENT_KEYS[_role] | {_key}
for _role, _key in HOSPITAL_ACCESS_ROLE_KEYS.items():
    ROLE_ENVIRONMENT_KEYS[_role] = ROLE_ENVIRONMENT_KEYS[_role] | {_key}
for _role in COLLABORATION_FILES_ROLES:
    ROLE_ENVIRONMENT_KEYS[_role] = ROLE_ENVIRONMENT_KEYS[_role] | {COLLABORATION_FILES_ROLE_KEY}


def map_database_clients(values: Mapping[str, Any]) -> tuple[DatabaseClient, ...]:
    normalized = DEFAULT_SCHEMA.normalize(values, allow_unknown=True)
    required = ("APP_MYSQL_DATABASE", "APP_MYSQL_USER")
    if any(not normalized.get(key) for key in required):
        raise _error("CONFIG_DATABASE_MAPPING_INCOMPLETE")
    clients = [
        DatabaseClient(
            client=client,
            database_role="app",
            host="app-mysql",
            port=3306,
            database=normalized["APP_MYSQL_DATABASE"],
            username=normalized["APP_MYSQL_USER"],
            password_ref="APP_DB_PASSWORD_FILE",
        )
        for client in APP_DATABASE_CLIENTS
    ]
    if normalized.get("GATEWAY_MYSQL_DATABASE") and normalized.get(
        "GATEWAY_MYSQL_USER"
    ):
        clients.extend(
            DatabaseClient(
                client=client,
                database_role="gateway",
                host="gateway-db",
                port=3306,
                database=normalized["GATEWAY_MYSQL_DATABASE"],
                username=normalized["GATEWAY_MYSQL_USER"],
                password_ref="GATEWAY_DB_PASSWORD_FILE",
            )
            for client in GATEWAY_DATABASE_CLIENTS
        )
    if normalized.get("GUACAMOLE_MYSQL_DATABASE") and normalized.get(
        "GUACAMOLE_MYSQL_USER"
    ):
        clients.extend(
            DatabaseClient(
                client=client,
                database_role="guacamole",
                host="guac-db",
                port=3306,
                database=normalized["GUACAMOLE_MYSQL_DATABASE"],
                username=normalized["GUACAMOLE_MYSQL_USER"],
                password_ref="GUAC_DB_PASSWORD_FILE",
            )
            for client in GUAC_DATABASE_CLIENTS
        )
    return tuple(clients)


def map_all_database_clients(values: Mapping[str, Any]) -> tuple[DatabaseClient, ...]:
    """Return runtime clients plus their explicitly named migration/readiness roles."""
    runtime = list(map_database_clients(values))
    normalized = DEFAULT_SCHEMA.normalize(values, allow_unknown=True)
    if normalized.get("APP_MYSQL_DATABASE") and normalized.get("APP_MYSQL_USER"):
        runtime.extend(
            DatabaseClient(
                client=client,
                database_role="app",
                host="app-mysql",
                port=3306,
                database=normalized["APP_MYSQL_DATABASE"],
                username=normalized["APP_MYSQL_USER"],
                password_ref="APP_DB_PASSWORD_FILE",
            )
            for client in APP_DATABASE_INIT_CLIENTS
        )
    if normalized.get("GATEWAY_MYSQL_DATABASE") and normalized.get(
        "GATEWAY_MYSQL_USER"
    ):
        runtime.extend(
            DatabaseClient(
                client=client,
                database_role="gateway",
                host="gateway-db",
                port=3306,
                database=normalized["GATEWAY_MYSQL_DATABASE"],
                username=normalized["GATEWAY_MYSQL_USER"],
                password_ref="GATEWAY_DB_PASSWORD_FILE",
            )
            for client in GATEWAY_DATABASE_INIT_CLIENTS
        )
    if normalized.get("GUACAMOLE_MYSQL_DATABASE") and normalized.get(
        "GUACAMOLE_MYSQL_USER"
    ):
        runtime.extend(
            DatabaseClient(
                client=client,
                database_role="guacamole",
                host="guac-db",
                port=3306,
                database=normalized["GUACAMOLE_MYSQL_DATABASE"],
                username=normalized["GUACAMOLE_MYSQL_USER"],
                password_ref="GUAC_DB_PASSWORD_FILE",
            )
            for client in GUAC_DATABASE_INIT_CLIENTS
        )
    return tuple(runtime)


def validate_role_database_snapshot(
    values: Mapping[str, Any],
    role_values: Mapping[str, RoleSnapshot],
    *,
    schema: ConfigSchema = DEFAULT_SCHEMA,
) -> None:
    """Check actual role-local DB fields against the central three-DB mapping."""
    normalized = schema.normalize(values, allow_unknown=True)
    clients = {item.client: item for item in map_database_clients(normalized)}
    app_roles = set(
        (*APP_DATABASE_CLIENTS, *APP_DATABASE_INIT_CLIENTS, "p2-003e-readiness-gate")
    )
    gateway_roles = set((*GATEWAY_DATABASE_CLIENTS, *GATEWAY_DATABASE_INIT_CLIENTS))
    guac_roles = set((*GUAC_DATABASE_CLIENTS, *GUAC_DATABASE_INIT_CLIENTS))
    required_roles = (
        set(APP_DATABASE_CLIENTS)
        | set(GATEWAY_DATABASE_CLIENTS)
        | set(GUAC_DATABASE_CLIENTS)
    )
    if not required_roles <= set(role_values):
        raise _error("CONFIG_ROLE_SNAPSHOT_MISSING")
    for role, snapshot in role_values.items():
        raw = snapshot.environment
        if 'FE012_21_PREFLIGHT_MODE' in raw and (
            role not in SERVICE_PREFLIGHT_ROLES or raw['FE012_21_PREFLIGHT_MODE'] != 'SERVICE'
        ):
            raise _error('CONFIG_PREFLIGHT_MODE_INVALID')
        if role in DATABASE_INFRASTRUCTURE_ROLES:
            database_key, user_key = DATABASE_INFRASTRUCTURE_ROLES[role]
            unknown = set(raw) - ROLE_ENVIRONMENT_KEYS[role]
            if unknown:
                raise _error("CONFIG_UNKNOWN_ROLE_KEY")
            expected_name = normalized.get(database_key)
            expected_user = normalized.get(user_key)
            if raw.get("MYSQL_DATABASE") not in {None, expected_name}:
                raise _error("CONFIG_DATABASE_MAPPING_MISMATCH")
            if raw.get("MYSQL_USER") not in {None, expected_user}:
                raise _error("CONFIG_DATABASE_MAPPING_MISMATCH")
            continue
        if role in NON_DATABASE_RUNTIME_ROLE_KEYS:
            unknown = set(raw) - ROLE_ENVIRONMENT_KEYS[role]
            if unknown:
                raise _error("CONFIG_UNKNOWN_ROLE_KEY")
            continue
        if role in app_roles:
            name_key, user_key = "APP_DATABASE_NAME", "APP_DATABASE_USER"
            expected_name, expected_user = (
                normalized.get("APP_MYSQL_DATABASE"),
                normalized.get("APP_MYSQL_USER"),
            )
            host_keys, expected_host = ("APP_DATABASE_HOST",), "app-mysql"
            port_keys, expected_port = ("APP_DATABASE_PORT",), "3306"
        elif role in gateway_roles:
            name_key, user_key = "GATEWAY_DATABASE_NAME", "GATEWAY_DATABASE_USER"
            expected_name = normalized.get("GATEWAY_MYSQL_DATABASE")
            expected_user = normalized.get("GATEWAY_MYSQL_USER")
            host_keys, expected_host = ("GATEWAY_DATABASE_HOST",), "gateway-db"
            port_keys, expected_port = ("GATEWAY_DATABASE_PORT",), "3306"
        elif role in guac_roles:
            name_key, user_key = "MYSQL_DATABASE", "MYSQL_USERNAME"
            expected_name = normalized.get("GUACAMOLE_MYSQL_DATABASE")
            expected_user = normalized.get("GUACAMOLE_MYSQL_USER")
            host_keys, expected_host = ("MYSQL_HOST", "MYSQL_HOSTNAME"), "guac-db"
            port_keys, expected_port = (), "3306"
        else:
            raise _error("CONFIG_ROLE_UNKNOWN")
        role_keys = ROLE_ENVIRONMENT_KEYS.get(role)
        unknown = (
            set(raw) - role_keys
            if role_keys is not None
            else set(raw) - ROLE_LOCAL_DATABASE_KEYS - set(schema.fields)
        )
        if unknown:
            raise _error("CONFIG_UNKNOWN_ROLE_KEY")
        actual = dict(raw)
        if name_key in actual and actual[name_key] != expected_name:
            raise _error("CONFIG_DATABASE_MAPPING_MISMATCH")
        if user_key in actual and actual[user_key] != expected_user:
            raise _error("CONFIG_DATABASE_MAPPING_MISMATCH")
        if any(actual.get(key) not in {None, expected_host} for key in host_keys):
            raise _error("CONFIG_DATABASE_MAPPING_MISMATCH")
        if any(actual.get(key) not in {None, expected_port} for key in port_keys):
            raise _error("CONFIG_DATABASE_MAPPING_MISMATCH")
        if role in clients and snapshot.database_client != clients[role]:
            raise _error("CONFIG_DATABASE_MAPPING_MISMATCH")


@dataclass(frozen=True)
class SecretBinding:
    compose_name: str
    source_key: str
    allowed_roles: frozenset[str]
    target: str = ""


SECRET_BINDINGS: tuple[SecretBinding, ...] = (
    SecretBinding('ldap_query_password', 'APP_LDAP_QUERY_PASSWORD_FILE', frozenset({'api'}), '/run/secrets/ldap_query_password'),
    SecretBinding('ldap_ca', 'APP_LDAP_CA_FILE', frozenset({'api'}), '/run/secrets/ldap_ca'),
    SecretBinding(
        "app_db_password",
        "APP_DB_PASSWORD_FILE",
        frozenset(
            (
                *APP_DATABASE_CLIENTS,
                *APP_DATABASE_INIT_CLIENTS,
                "p2-003e-readiness-gate",
                "p2-003e-empty-mysql",
                "p2-003e-empty-validator",
                "app-mysql",
            )
        ),
    ),
    SecretBinding(
        "app_db_root_password",
        "APP_DB_ROOT_PASSWORD_FILE",
        frozenset({"app-mysql", "p2-003e-empty-mysql"}),
    ),
    SecretBinding(
        "gateway_db_password",
        "GATEWAY_DB_PASSWORD_FILE",
        frozenset(
            {"gateway-db", *GATEWAY_DATABASE_CLIENTS, *GATEWAY_DATABASE_INIT_CLIENTS}
        ),
    ),
    SecretBinding(
        "gateway_db_root_password",
        "GATEWAY_DB_ROOT_PASSWORD_FILE",
        frozenset({"gateway-db"}),
    ),
    SecretBinding(
        "guac_db_password",
        "GUAC_DB_PASSWORD_FILE",
        frozenset({"guac-db-init", "guac-db", "guacamole"}),
    ),
    SecretBinding(
        "guac_db_root_password", "GUAC_DB_ROOT_PASSWORD_FILE", frozenset({"guac-db"})
    ),
    SecretBinding(
        "app_gateway_key", "APP_GATEWAY_KEY_FILE", frozenset({"api", "revoke-worker"})
    ),
    SecretBinding(
        "gateway_key",
        "APP_GATEWAY_KEY_FILE",
        frozenset({"gateway-migrate", "gateway", "gateway-worker"}),
    ),
    SecretBinding(
        "app_control_key", "APP_CONTROL_KEY_FILE", frozenset({"api", "revoke-worker"})
    ),
    SecretBinding(
        "control_key",
        "APP_CONTROL_KEY_FILE",
        frozenset({"gateway-migrate", "gateway", "gateway-worker"}),
    ),
    SecretBinding(
        "app_event_key", "APP_EVENT_KEY_FILE", frozenset({"api", "revoke-worker"})
    ),
    SecretBinding(
        "event_key",
        "APP_EVENT_KEY_FILE",
        frozenset({"gateway-migrate", "gateway", "gateway-worker"}),
    ),
    SecretBinding(
        "extension_key",
        "GATEWAY_EXTENSION_KEY_FILE",
        frozenset({"gateway", "guacamole"}),
    ),
    SecretBinding(
        "proxmox_api_token",
        "PROXMOX_API_TOKEN_FILE",
        frozenset({"api", "revoke-worker", "proxmox-refresh-worker"}),
    ),
    SecretBinding(
        "proxmox_ca_bundle.crt",
        "PROXMOX_CA_CERT_HOST_PATH",
        frozenset({"api", "revoke-worker", "proxmox-refresh-worker"}),
    ),
    SecretBinding(
        "api_tls_ca", "API_TLS_CA_FILE", frozenset({"gateway", "gateway-worker"})
    ),
    SecretBinding(
        "gateway_tls_ca",
        "GATEWAY_TLS_CA_FILE",
        frozenset({"api", "revoke-worker", "guacamole"}),
    ),
    SecretBinding("api_tls_cert", "API_TLS_CERT_FILE", frozenset({"api"})),
    SecretBinding("api_tls_key", "API_TLS_KEY_FILE", frozenset({"api"})),
    SecretBinding("gateway_tls_cert", "GATEWAY_TLS_CERT_FILE", frozenset({"gateway"})),
    SecretBinding("gateway_tls_key", "GATEWAY_TLS_KEY_FILE", frozenset({"gateway"})),
    SecretBinding(
        "guac_connection_catalog",
        "GUACAMOLE_CONNECTION_CATALOG_HOST_PATH",
        frozenset({"p2-003e-readiness", "p2-003e-readiness-gate", "guacamole"}),
    ),
    SecretBinding(
        "feishu_app_secret", "APP_FEISHU_APP_SECRET_FILE", frozenset({"sync-worker"})
    ),
    SecretBinding(
        "feishu_base_app_token",
        "APP_FEISHU_BASE_APP_TOKEN_FILE",
        frozenset({"sync-worker"}),
    ),
)
_SECRET_BY_NAME = {binding.compose_name: binding for binding in SECRET_BINDINGS}


@dataclass(frozen=True)
class SecretReference:
    compose_name: str
    source_key: str
    target: str = ""

    @classmethod
    def from_value(cls, role: str, value: str | Mapping[str, Any]) -> "SecretReference":
        if isinstance(value, str):
            binding = _SECRET_BY_NAME.get(value)
            if binding is None or role not in binding.allowed_roles:
                raise _error("SECRET_ROLE_VIOLATION")
            return cls(binding.compose_name, binding.source_key, binding.target)
        if not isinstance(value, Mapping):
            raise _error("SECRET_REFERENCE_INVALID")
        compose_name = value.get("compose_name") or value.get("name")
        if not isinstance(compose_name, str):
            raise _error("SECRET_REFERENCE_INVALID")
        binding = _SECRET_BY_NAME.get(compose_name)
        if binding is None or role not in binding.allowed_roles:
            raise _error("SECRET_ROLE_VIOLATION")
        source_key = value.get("source_key", binding.source_key)
        target = value.get("target", binding.target)
        if source_key != binding.source_key or not isinstance(target, str):
            raise _error("SECRET_REFERENCE_INVALID")
        return cls(compose_name, source_key, target)

    def to_mapping(self) -> dict[str, str]:
        return {
            "compose_name": self.compose_name,
            "source_key": self.source_key,
            "target": self.target,
        }


@dataclass(frozen=True)
class PortReference:
    target: int
    published: int | None = None
    host_ip: str | None = None
    protocol: str = "tcp"

    @classmethod
    def from_value(cls, value: str | Mapping[str, Any]) -> "PortReference":
        if isinstance(value, Mapping):
            try:
                return cls(
                    target=int(value["target"]),
                    published=int(value["published"]) if value.get("published") is not None else None,
                    host_ip=str(value["host_ip"]) if value.get("host_ip") is not None else None,
                    protocol=str(value.get("protocol", "tcp")),
                )
            except (KeyError, TypeError, ValueError) as exc:
                raise _error("ROLE_PORT_INVALID") from exc
        if not isinstance(value, str):
            raise _error("ROLE_PORT_INVALID")
        parts = value.split(":")
        try:
            if len(parts) == 1:
                return cls(target=int(parts[0]))
            if len(parts) == 2:
                return cls(target=int(parts[1]), published=int(parts[0]))
            if len(parts) >= 3:
                return cls(target=int(parts[-1]), published=int(parts[-2]), host_ip=parts[-3] or None)
        except ValueError as exc:
            raise _error("ROLE_PORT_INVALID") from exc
        raise _error("ROLE_PORT_INVALID")

    def to_mapping(self) -> dict[str, Any]:
        return {
            "target": self.target,
            "published": self.published,
            "host_ip": self.host_ip,
            "protocol": self.protocol,
        }


@dataclass(frozen=True)
class VolumeReference:
    source: str
    target: str
    read_only: bool = False
    type: str = "volume"

    @classmethod
    def from_value(cls, value: str | Mapping[str, Any]) -> "VolumeReference":
        if isinstance(value, Mapping):
            source = value.get("source")
            target = value.get("target")
            if not isinstance(source, str) or not isinstance(target, str):
                raise _error("ROLE_VOLUME_INVALID")
            return cls(
                source=source,
                target=target,
                read_only=bool(value.get("read_only", False)),
                type=str(value.get("type", "volume")),
            )
        if not isinstance(value, str):
            raise _error("ROLE_VOLUME_INVALID")
        parts = value.split(":")
        if len(parts) < 2:
            raise _error("ROLE_VOLUME_INVALID")
        if (
            len(parts) >= 3
            and len(parts[0]) == 1
            and parts[0].isalpha()
            and parts[1].startswith(("/", "\\"))
        ):
            source = f"{parts[0]}:{parts[1]}"
            target = parts[2]
            mode = parts[3] if len(parts) > 3 else "rw"
        else:
            source = parts[0]
            target = parts[1]
            mode = parts[2] if len(parts) > 2 else "rw"
        source_is_path = (
            os.path.isabs(source)
            or source.startswith(("./", "../", ".\\", "..\\", "/", "\\"))
            or bool(re.match(r"^[A-Za-z]:[\\/]", source))
        )
        return cls(
            source,
            target,
            mode == "ro",
            "bind" if source_is_path else "volume",
        )

    def to_mapping(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "target": self.target,
            "read_only": self.read_only,
            "type": self.type,
        }


@dataclass(frozen=True)
class NetworkReference:
    name: str
    attributes: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def from_value(cls, value: str | Mapping[str, Any]) -> "NetworkReference":
        if isinstance(value, str):
            return cls(value)
        if not isinstance(value, Mapping):
            raise _error("ROLE_NETWORK_INVALID")
        name = value.get("name") or value.get("network")
        if not isinstance(name, str):
            raise _error("ROLE_NETWORK_INVALID")
        attributes = {
            str(key): item for key, item in value.items() if key not in {"name", "network"}
        }
        return cls(name, attributes)

    def to_mapping(self) -> dict[str, Any]:
        return {"name": self.name, **dict(sorted(self.attributes.items()))}


def _numeric_groups(value):
    if not isinstance(value, (list, tuple)):
        raise _error("ROLE_GROUP_INVALID")
    result = tuple(str(item) for item in value)
    if any(not re.fullmatch(r"[0-9]+", item) or int(item) > 4294967294 for item in result):
        raise _error("ROLE_GROUP_INVALID")
    if len(set(result)) != len(result):
        raise _error("ROLE_GROUP_INVALID")
    return result


@dataclass(frozen=True)
class RoleSnapshot:
    role: str
    environment: Mapping[str, str]
    image: str | None = None
    secret_refs: tuple[SecretReference, ...] = ()
    allowed_secrets: tuple[str, ...] = ()
    bind_refs: tuple[str, ...] = ()
    command: tuple[str, ...] = ()
    user: str | None = None
    ports: tuple[PortReference, ...] = ()
    networks: tuple[NetworkReference, ...] = ()
    volumes: tuple[VolumeReference, ...] = ()
    database_client: DatabaseClient | None = None
    fact_scope: str = "actual"
    group_add: tuple[str, ...] = ()

    @classmethod
    def from_mapping(cls, role: str, value: Mapping[str, Any]) -> "RoleSnapshot":
        if not isinstance(value, Mapping):
            raise _error("ROLE_SNAPSHOT_INVALID")
        fact_scope = value.get("fact_scope", "actual")
        if fact_scope != "actual":
            raise _error("ROLE_FACT_SCOPE_INVALID")
        required_semantics = ("command", "user", "ports", "networks", "volumes")
        if any(key not in value for key in required_semantics):
            raise _error("ROLE_SEMANTIC_FIELD_MISSING")
        image = value.get("image")
        if image is not None and not isinstance(image, str):
            raise _error("ROLE_IMAGE_INVALID")
        nested = value.get("environment")
        if nested is None:
            reserved = {
                "secret_refs",
                "allowed_secrets",
                "bind_refs",
                "database_client",
                "fact_scope",
                "command",
                "user",
                "ports",
                "networks",
                "volumes",
                "image",
                "group_add",
            }
            nested = {key: item for key, item in value.items() if key not in reserved}
        if not isinstance(nested, Mapping):
            raise _error("ROLE_SNAPSHOT_INVALID")
        environment = {str(key): str(item) for key, item in nested.items()}
        raw_secrets = value.get("secret_refs", ())
        if not isinstance(raw_secrets, (list, tuple)):
            raise _error("ROLE_SNAPSHOT_INVALID")
        secret_refs = tuple(
            SecretReference.from_value(role, item) for item in raw_secrets
        )
        if len({item.compose_name for item in secret_refs}) != len(secret_refs):
            raise _error("SECRET_REFERENCE_INVALID")
        raw_allowed = value.get("allowed_secrets")
        if raw_allowed is None:
            raw_allowed = tuple(
                sorted(
                    name
                    for name, binding in _SECRET_BY_NAME.items()
                    if role in binding.allowed_roles and (name not in LDAP_SECRET_TARGETS
                        or any(ref.compose_name == name for ref in secret_refs))
                )
            )
        if not isinstance(raw_allowed, (list, tuple)) or any(
            not isinstance(item, str) for item in raw_allowed
        ):
            raise _error("ROLE_SNAPSHOT_INVALID")
        allowed_secrets = tuple(sorted(set(raw_allowed)))
        if any(
            name not in _SECRET_BY_NAME
            or role not in _SECRET_BY_NAME[name].allowed_roles
            for name in allowed_secrets
        ):
            raise _error("SECRET_ROLE_VIOLATION")
        if any(item.compose_name not in allowed_secrets for item in secret_refs):
            raise _error("SECRET_ROLE_VIOLATION")
        raw_command = value.get("command")
        if isinstance(raw_command, str):
            command = (raw_command,)
        elif isinstance(raw_command, (list, tuple)) and all(
            isinstance(item, str) for item in raw_command
        ):
            command = tuple(raw_command)
        else:
            raise _error("ROLE_COMMAND_INVALID")
        raw_ports = value.get("ports")
        if not isinstance(raw_ports, (list, tuple)):
            raise _error("ROLE_PORT_INVALID")
        ports = tuple(PortReference.from_value(item) for item in raw_ports)
        raw_networks = value.get("networks")
        if isinstance(raw_networks, Mapping):
            raw_networks = [
                {"name": name, **(attrs if isinstance(attrs, Mapping) else {})}
                for name, attrs in raw_networks.items()
            ]
        if not isinstance(raw_networks, (list, tuple)):
            raise _error("ROLE_NETWORK_INVALID")
        networks = tuple(NetworkReference.from_value(item) for item in raw_networks)
        raw_volumes = value.get("volumes")
        if not isinstance(raw_volumes, (list, tuple)):
            raise _error("ROLE_VOLUME_INVALID")
        volumes = tuple(VolumeReference.from_value(item) for item in raw_volumes)
        raw_binds = value.get("bind_refs")
        if raw_binds is None:
            raw_binds = tuple(
                f"{item.source}:{item.target}:{'ro' if item.read_only else 'rw'}"
                for item in volumes
            )
        if not isinstance(raw_binds, (list, tuple)) or any(
            not isinstance(item, str) for item in raw_binds
        ):
            raise _error("ROLE_SNAPSHOT_INVALID")
        user = value.get("user")
        if user is not None and not isinstance(user, str):
            raise _error("ROLE_USER_INVALID")
        return cls(
            role,
            environment,
            image,
            secret_refs,
            allowed_secrets,
            tuple(raw_binds),
            command,
            user,
            ports,
            networks,
            volumes,
            None,
            fact_scope,
            _numeric_groups(value.get("group_add", ())),
        )

    def with_database_client(self, client: DatabaseClient) -> "RoleSnapshot":
        return replace(self, database_client=client)

    def to_mapping(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "environment": dict(sorted(self.environment.items())),
            "image": self.image,
            "secret_refs": [item.to_mapping() for item in self.secret_refs],
            "allowed_secrets": list(self.allowed_secrets),
            "bind_refs": list(self.bind_refs),
            "command": list(self.command),
            "user": self.user,
            "ports": [item.to_mapping() for item in self.ports],
            "networks": [item.to_mapping() for item in self.networks],
            "volumes": [item.to_mapping() for item in self.volumes],
            "database_client": self.database_client.to_mapping()
            if self.database_client
            else None,
            "fact_scope": self.fact_scope,
            **({"group_add": list(self.group_add)} if self.group_add else {}),
        }


RUNTIME_ROLE_NAMES: tuple[str, ...] = (
    "app-mysql",
    "api",
    "frontend",
    "sync-worker",
    "revoke-worker",
    "proxmox-refresh-worker",
    "gateway-db",
    "gateway",
    "gateway-worker",
    "guac-db",
    "guacd",
    "guacamole",
)
KNOWN_ROLE_NAMES = frozenset(
    {
        *RUNTIME_ROLE_NAMES,
        "app-migrate",
        "admin-cli",
        "p2-003e-readiness",
        "p2-003e-readiness-gate",
        "p2-003e-empty-mysql",
        "p2-003e-empty-validator",
        "gateway-migrate",
        "guac-schema",
        "guac-db-init",
    }
)


def synthetic_role_snapshots_from_compose(
    compose_json: Mapping[str, Any],
    values: Mapping[str, Any],
    *,
    required_roles: Sequence[str] = RUNTIME_ROLE_NAMES,
) -> dict[str, RoleSnapshot]:
    """Build complete actual role facts from a real rendered Compose model."""
    services = compose_json.get("services")
    if not isinstance(services, Mapping):
        raise _error("COMPOSE_READBACK_INVALID")
    unknown = set(services) - KNOWN_ROLE_NAMES
    if unknown:
        raise _error("CONFIG_ROLE_UNKNOWN")
    missing = set(required_roles) - set(services)
    if missing:
        raise _error("CONFIG_ROLE_SNAPSHOT_MISSING")
    clients = {item.client: item for item in map_database_clients(values)}
    snapshots: dict[str, RoleSnapshot] = {}
    for role in required_roles:
        service = services[role]
        if not isinstance(service, Mapping):
            raise _error("ROLE_SNAPSHOT_INVALID")
        raw_environment = service.get("environment", {})
        if isinstance(raw_environment, list):
            environment = {
                item.split("=", 1)[0]: decode_compose_serialized_value(item.split("=", 1)[1])
                for item in raw_environment
                if isinstance(item, str) and "=" in item
            }
        elif isinstance(raw_environment, Mapping):
            environment = {
                str(key): decode_compose_serialized_value(str(item))
                for key, item in raw_environment.items()
            }
        else:
            raise _error("ROLE_SNAPSHOT_INVALID")
        if role == "revoke-worker":
            ldap_policy = {key: value for key, value in environment.items()
                           if key.startswith("APP_LDAP_")}
            if ldap_policy and ldap_policy != _ldap_worker_environment(values):
                raise _error("CONFIG_LDAP_INVALID")
        secret_refs = tuple(
            SecretReference.from_value(role, item)
            for item in _iter_secret_names_with_specs(service.get("secrets", []))
        )
        if len({item.compose_name for item in secret_refs}) != len(secret_refs):
            raise _error("SECRET_REFERENCE_INVALID")
        raw_command = service.get("command")
        command = (
            tuple(raw_command)
            if isinstance(raw_command, list)
            else ((raw_command,) if isinstance(raw_command, str) else ())
        )
        raw_networks = service.get("networks", {})
        if isinstance(raw_networks, Mapping):
            raw_networks = [
                {"name": name, **(attrs if isinstance(attrs, Mapping) else {})}
                for name, attrs in raw_networks.items()
            ]
        ports = tuple(PortReference.from_value(item) for item in service.get("ports", []))
        networks = tuple(NetworkReference.from_value(item) for item in (raw_networks or []))
        volumes = tuple(VolumeReference.from_value(item) for item in service.get("volumes", []))
        bind_refs = tuple(
            f"{item.source}:{item.target}:{'ro' if item.read_only else 'rw'}"
            for item in volumes
        )
        image = service.get("image")
        if image is not None and not isinstance(image, str):
            raise _error("ROLE_IMAGE_INVALID")
        snapshots[role] = RoleSnapshot(
            role=role,
            environment=environment,
            image=image,
            secret_refs=secret_refs,
            allowed_secrets=tuple(
                sorted(name for name, binding in _SECRET_BY_NAME.items() if role in binding.allowed_roles
                       and (name not in LDAP_SECRET_TARGETS or any(ref.compose_name == name for ref in secret_refs)))
            ),
            bind_refs=bind_refs,
            command=command,
            user=str(service["user"]) if service.get("user") is not None else None,
            ports=ports,
            networks=networks,
            volumes=volumes,
            database_client=clients.get(role),
            fact_scope="actual",
            group_add=_numeric_groups(service.get("group_add", ())),
        )
    return snapshots


def _iter_secret_names_with_specs(value: Any) -> Iterable[str | Mapping[str, Any]]:
    if isinstance(value, list):
        for item in value:
            if isinstance(item, str):
                yield item
            elif isinstance(item, Mapping) and isinstance(item.get("source"), str):
                yield {
                    "compose_name": item["source"],
                    "target": item.get("target", ""),
                }
    elif isinstance(value, Mapping):
        for name, item in value.items():
            yield {"compose_name": str(name), "target": item.get("target", "") if isinstance(item, Mapping) else ""}


MATERIAL_ROLE_IMAGE_PROJECTIONS = {
    "API_IMAGE": frozenset(
        {
            # These are all services in the fixed P2-003 template which
            # consume API_IMAGE.  The three acceptance helpers are known
            # auxiliary roles; they are intentionally listed here so a
            # complete snapshot can project them when present without
            # treating their absence as a missing runtime fact.
            "app-migrate",
            "api",
            "sync-worker",
            "admin-cli",
            "p2-003e-readiness",
            "p2-003e-readiness-gate",
            "p2-003e-empty-validator",
            "revoke-worker",
            "proxmox-refresh-worker",
        }
    ),
    "GATEWAY_IMAGE": frozenset({"gateway-migrate", "gateway", "gateway-worker"}),
    "FRONTEND_IMAGE": frozenset({"frontend"}),
    GUACD_IMAGE_KEY: frozenset({"guacd"}),
}

# The role snapshot seam requires the twelve always-present runtime services.
# The remaining image consumers are fixed, known Compose helpers.  A helper
# snapshot may omit those services when its profile was not part of the real
# readback, but an omitted runtime service must remain a hard failure.  This
# explicit split prevents a broad "missing role is okay" fallback from
# weakening actual-role coverage.
MATERIAL_REQUIRED_IMAGE_ROLES = frozenset(
    {
        *RUNTIME_ROLE_NAMES,
    }
).intersection(
    set().union(*MATERIAL_ROLE_IMAGE_PROJECTIONS.values())
)
MATERIAL_KNOWN_AUXILIARY_IMAGE_ROLES = frozenset(
    set().union(*MATERIAL_ROLE_IMAGE_PROJECTIONS.values())
) - MATERIAL_REQUIRED_IMAGE_ROLES


def _material_source_path(value: str, source_root: str) -> str:
    """Resolve a material path against its source identity root."""
    return os.path.normpath(
        value if os.path.isabs(value) else os.path.join(source_root, value)
    )


def _material_target_path(
    value: str,
    *,
    base_source: SourceIdentity,
    target_source: SourceIdentity,
) -> str:
    """Resolve a target path, rebasing an old absolute root when necessary.

    Material records from an imported snapshot may contain an absolute path
    rooted at the accepted source while the target revision keeps that same
    path field unchanged.  A source-root change must still move the bind to
    the target tree.  Explicit paths outside the old root remain explicit.
    """
    target_path = _material_source_path(value, target_source.version_root)
    if base_source.version_root == target_source.version_root or not os.path.isabs(value):
        return target_path
    base_root = os.path.normpath(base_source.version_root)
    try:
        relative = os.path.relpath(os.path.normpath(value), base_root)
    except ValueError:
        return target_path
    if relative == os.pardir or relative.startswith(os.pardir + os.sep):
        return target_path
    return os.path.normpath(os.path.join(target_source.version_root, relative))

MATERIAL_ROLE_PATH_FIELDS = frozenset(
    {
        "GUACAMOLE_ENTRYPOINT_HOST_PATH",
        "GUACAMOLE_EXTENSION_JAR_HOST_PATH",
    }
)


def project_generated_material_role_expectations(
    actual_roles: Mapping[str, RoleSnapshot],
    *,
    base_values: Mapping[str, Any],
    target_values: Mapping[str, Any],
    base_source: SourceIdentity,
    target_source: SourceIdentity,
    schema: ConfigSchema = DEFAULT_SCHEMA,
    guac_db_image: str | None = None,
) -> dict[str, RoleSnapshot]:
    """Project only fixed material-generated fields onto actual role facts."""
    base = schema.normalize(base_values)
    target = schema.normalize(target_values)
    changed = {key for key in set(base) | set(target) if str(base.get(key)) != str(target.get(key))}
    allowed = set(MATERIAL_ROLE_IMAGE_PROJECTIONS) | MATERIAL_ROLE_PATH_FIELDS | {
        "FE012_21_IMAGE_REVISION",
        "FE012_21_PACKAGE_PROVENANCE_FILE",
        "GUACAMOLE_EXTENSION_JAR_HOST_PATH",
        "GUACAMOLE_EXTENSION_JAR_SHA256",
        "OFFLINE_IMAGE_DIR",
        COLLABORATION_FILES_KEY,
    }
    if any(key in changed and key not in allowed for key in GENERATED_KEYS):
        raise _error("CONFIG_PLAN_FIELD_UNSUPPORTED")
    if "FE012_21_IMAGE_REVISION" in target and target["FE012_21_IMAGE_REVISION"] != target_source.source_commit:
        raise _error("CONFIG_INPUT_IDENTITY_MISMATCH")
    if base_source.version_root == target_source.version_root and base_source.source_commit != target_source.source_commit:
        raise _error("CONFIG_INPUT_IDENTITY_MISMATCH")
    result = dict(actual_roles)
    for key, roles in MATERIAL_ROLE_IMAGE_PROJECTIONS.items():
        if key not in changed:
            continue
        image = target.get(key, STOCK_GUACD_IMAGE if key == GUACD_IMAGE_KEY else None)
        if not image:
            raise _error("CONFIG_GENERATED_VALUE_MISSING")
        for role in roles:
            snapshot = result.get(role)
            if snapshot is None:
                if role in MATERIAL_KNOWN_AUXILIARY_IMAGE_ROLES:
                    # Profiled/readiness helpers are optional in the
                    # twelve-role actual snapshot.  If present, however,
                    # they are projected and validated exactly like runtime
                    # roles.
                    continue
                raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")
            if snapshot.image is None:
                raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")
            result[role] = replace(snapshot, image=image)
    if guac_db_image is not None:
        if guac_db_image != "mysql:8.4":
            raise _error("CONFIG_GUAC_DB_IMAGE_INVALID")
        for role in ("guac-db", "guac-db-init"):
            snapshot = result.get(role)
            if snapshot is None and role == "guac-db-init":
                continue
            if snapshot is None or snapshot.image is None:
                raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")
            result[role] = replace(snapshot, image=guac_db_image)
    for path_field, target_value in target.items():
        if path_field not in MATERIAL_ROLE_PATH_FIELDS:
            continue
        if path_field not in target or (
            path_field not in changed
            and base_source.version_root == target_source.version_root
        ):
            continue
        base_value = base.get(path_field)
        if not isinstance(base_value, str) or not isinstance(target_value, str):
            raise _error("CONFIG_GENERATED_VALUE_MISSING")
        base_path = _material_source_path(base_value, base_source.version_root)
        target_path = _material_target_path(
            target_value,
            base_source=base_source,
            target_source=target_source,
        )
        matched = False
        updated: dict[str, RoleSnapshot] = {}
        for role, snapshot in result.items():
            volumes = tuple(
                replace(volume, source=target_path)
                if os.path.normpath(
                    _material_source_path(volume.source, base_source.version_root)
                ) == base_path
                else volume
                for volume in snapshot.volumes
            )
            if volumes != snapshot.volumes:
                matched = True
                updated[role] = replace(
                    snapshot,
                    volumes=volumes,
                    bind_refs=tuple(
                        f"{item.source}:{item.target}:{'ro' if item.read_only else 'rw'}"
                        for item in volumes
                    ),
                )
            else:
                updated[role] = snapshot
        if not matched and path_field in changed:
            raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")
        if not matched:
            continue
        result = updated
    return result


def _iter_secret_names(value: Any) -> Iterable[str]:
    if isinstance(value, list):
        for item in value:
            if isinstance(item, str):
                yield item
            elif isinstance(item, Mapping) and isinstance(item.get("source"), str):
                yield str(item["source"])
    elif isinstance(value, Mapping):
        for name in value:
            yield str(name)


def _default_secret_target(compose_name: str) -> str:
    # Compose's service-secret target is the filename under /run/secrets;
    # short syntax defaults that filename to the source name.
    return compose_name


def _iter_secret_specs(value: Any) -> Iterable[tuple[str, str | None]]:
    if isinstance(value, list):
        for item in value:
            if isinstance(item, str):
                yield item, _default_secret_target(item)
            elif isinstance(item, Mapping) and isinstance(item.get("source"), str):
                target = item.get("target")
                yield item["source"], str(target) if target is not None else None
    elif isinstance(value, Mapping):
        for name, item in value.items():
            if isinstance(item, Mapping):
                target = item.get("target")
                yield str(name), str(target) if target is not None else None
            else:
                yield str(name), None


def service_effective_config(
    compose_json: Mapping[str, Any], role: str
) -> dict[str, Any] | None:
    """Include the definitions of exactly the secrets this service consumes."""
    services = compose_json.get("services", {})
    definitions = compose_json.get("secrets", {})
    if not isinstance(services, Mapping) or not isinstance(definitions, Mapping):
        raise _error("COMPOSE_READBACK_INVALID")
    if role not in services:
        return None
    service = services[role]
    if not isinstance(service, Mapping):
        raise _error("COMPOSE_READBACK_INVALID")
    raw = service.get("secrets", [])
    if not isinstance(raw, (list, Mapping)):
        raise _error("SECRET_REFERENCE_INVALID")
    specs = tuple(_iter_secret_specs(raw))
    if len(specs) != len(raw) or len({name for name, _ in specs}) != len(specs):
        raise _error("SECRET_REFERENCE_INVALID")
    selected = {}
    for name, _target in specs:
        if (
            not name or name not in definitions
            or not isinstance(definitions[name], Mapping)
        ):
            raise _error("RUNTIME_SECRET_REFERENCE_INVALID")
        selected[name] = dict(definitions[name])
    return {"service": dict(service), "referenced_secrets": selected}


def validate_secret_role_isolation(compose_json: Mapping[str, Any]) -> None:
    services = compose_json.get("services")
    if not isinstance(services, Mapping):
        raise _error("COMPOSE_READBACK_INVALID")
    for role, service in services.items():
        if not isinstance(service, Mapping):
            continue
        for secret_name in _iter_secret_names(service.get("secrets", [])):
            binding = _SECRET_BY_NAME.get(secret_name)
            if binding is None or role not in binding.allowed_roles:
                raise _error("SECRET_ROLE_VIOLATION")


_ROLE_DATABASE_TARGETS = {
    **{
        role: (
            "APP_MYSQL_DATABASE",
            "APP_MYSQL_USER",
            "APP_DATABASE_NAME",
            "APP_DATABASE_USER",
        )
        for role in (
            *APP_DATABASE_CLIENTS,
            *APP_DATABASE_INIT_CLIENTS,
            "p2-003e-readiness-gate",
        )
    },
    "app-mysql": (
        "APP_MYSQL_DATABASE",
        "APP_MYSQL_USER",
        "MYSQL_DATABASE",
        "MYSQL_USER",
    ),
    **{
        role: (
            "GATEWAY_MYSQL_DATABASE",
            "GATEWAY_MYSQL_USER",
            "GATEWAY_DATABASE_NAME",
            "GATEWAY_DATABASE_USER",
        )
        for role in (*GATEWAY_DATABASE_CLIENTS, *GATEWAY_DATABASE_INIT_CLIENTS)
    },
    "gateway-db": (
        "GATEWAY_MYSQL_DATABASE",
        "GATEWAY_MYSQL_USER",
        "MYSQL_DATABASE",
        "MYSQL_USER",
    ),
    "guacamole": (
        "GUACAMOLE_MYSQL_DATABASE",
        "GUACAMOLE_MYSQL_USER",
        "MYSQL_DATABASE",
        "MYSQL_USERNAME",
    ),
    "guac-db": (
        "GUACAMOLE_MYSQL_DATABASE",
        "GUACAMOLE_MYSQL_USER",
        "MYSQL_DATABASE",
        "MYSQL_USER",
    ),
    "guac-db-init": (
        "GUACAMOLE_MYSQL_DATABASE",
        "GUACAMOLE_MYSQL_USER",
        "MYSQL_DATABASE",
        "MYSQL_USERNAME",
    ),
}


_BROWSER_TEMPLATES = {
    "http": "remote-ops-p2-003-http.conf.template",
    "https": "remote-ops-p2-003.conf.template",
}
_BROWSER_MODE_FIELDS = frozenset({"BROWSER_TRANSPORT_MODE", "BROWSER_NGINX_TEMPLATE"})


def validate_browser_target(values: Mapping[str, str]) -> None:
    """Check the native browser consumer's pure contract before a mode effect.

    A proven candidate selector is not yet an executable target. In particular,
    historical paths remain readable but are never rewritten here. These rules
    mirror validate-browser-origin.py without loading code from the material.
    """
    from urllib.parse import urlsplit

    try:
        mode = values["BROWSER_TRANSPORT_MODE"]
        if (mode not in _BROWSER_TEMPLATES
                or values["BROWSER_NGINX_TEMPLATE"] != _BROWSER_TEMPLATES[mode]
                or not values.get("BROWSER_NGINX_CONFIG_FILE")):
            raise ValueError()
        origins = []
        for key in ("APP_CORS_ORIGINS", "GATEWAY_BROWSER_ALLOWED_ORIGINS",
                    "GATEWAY_GUACAMOLE_BROWSER_ORIGIN"):
            value = values[key]
            if key != "GATEWAY_GUACAMOLE_BROWSER_ORIGIN":
                decoded = json.loads(value)
                if (not isinstance(decoded, list) or len(decoded) != 1
                        or not isinstance(decoded[0], str)):
                    raise ValueError()
                value = decoded[0]
            if (not isinstance(value, str) or not value or value != value.strip()
                    or any(marker in value for marker in
                           ("<", ">", "REPLACE_WITH", "approved-browser-origin"))):
                raise ValueError()
            parsed = urlsplit(value)
            if (parsed.scheme != mode or not parsed.hostname or parsed.username
                    or parsed.password or parsed.path or parsed.query or parsed.fragment):
                raise ValueError()
            port = parsed.port
            if port is not None and not 1 <= port <= 65_535:
                raise ValueError()
            origins.append(value)
        if len(set(origins)) != 1:
            raise ValueError()
    except (KeyError, TypeError, ValueError):
        raise _error("CONFIG_BROWSER_TARGET_INVALID") from None


def browser_mode_template_transition(
    base: Mapping[str, str], target: Mapping[str, str], *,
    source: SourceIdentity | None, approved_fields: Sequence[str],
) -> str | None:
    """Allow only a mode-driven selector for the accepted source's sealed files.

    This does not change generated ownership or normalize stored revisions.
    The importer may use the returned basename for a *new* mode revision,
    because the original native browser validator consumes that selector.
    """
    old_mode, new_mode = base.get("BROWSER_TRANSPORT_MODE"), target.get("BROWSER_TRANSPORT_MODE")
    old_template, new_template = base.get("BROWSER_NGINX_TEMPLATE"), target.get("BROWSER_NGINX_TEMPLATE")
    if old_mode == new_mode:
        return None  # A template-only change retains the generated-field denial.
    if (old_mode not in _BROWSER_TEMPLATES or new_mode not in _BROWSER_TEMPLATES
            or old_template == new_template):
        raise _error("CONFIG_PLAN_FIELD_UNSUPPORTED")
    if not _BROWSER_MODE_FIELDS.issubset(approved_fields):
        raise _error("CONFIG_PLAN_FIELD_UNAUTHORIZED")
    if source is None:
        raise _error("CONFIG_PLAN_FIELD_UNSUPPORTED")
    try:
        root = Path(source.version_root)
        if (not root.is_absolute() or str(root) != source.version_root or root.resolve(strict=True) != root
                or not re.fullmatch(r"[0-9a-f]{40}", source.source_commit)):
            raise ValueError()
        for directory in (root, root / "nginx"):
            info = directory.lstat()
            if (not stat.S_ISDIR(info.st_mode) or directory.resolve(strict=True) != directory
                    or os.name == "posix" and (info.st_uid != 0 or info.st_mode & 0o022)):
                raise ValueError()
        for mode, raw in ((old_mode, old_template), (new_mode, new_template)):
            name = _BROWSER_TEMPLATES[mode]
            # Accept the logical selector or exact canonical same-root layout,
            # never an external same-basename file or a normalized traversal.
            if raw not in {name, "nginx/" + name, str(root / "nginx" / name)}:
                raise ValueError()
        manifest_path = root / "MANIFEST-SHA256.txt"
        if os.name == "posix" and manifest_path.lstat().st_mode & 0o022:
            raise ValueError()
        manifest = {}
        for line in read_ordinary(manifest_path).decode("utf-8").splitlines():
            digest, separator, name = line.partition("  ")
            relative = PurePosixPath(name)
            if (not separator or not re.fullmatch(r"[0-9a-f]{64}", digest)
                    or not name or relative.is_absolute() or ".." in relative.parts
                    or "\\" in name or name in manifest):
                raise ValueError()
            manifest[name] = digest
        material = {}
        names = ("VERSION.json", "SOURCE-COMMIT.txt",
                 *("nginx/" + name for name in _BROWSER_TEMPLATES.values()))
        for name in names:
            path = root / name
            if os.name == "posix" and path.lstat().st_mode & 0o022:
                raise ValueError()
            material[name] = read_ordinary(path)
            if sha256(material[name]) != manifest.get(name):
                raise ValueError()
        version = json.loads(material["VERSION.json"])
        if (not isinstance(version, dict) or version.get("schema_version") != 2 or version.get("layout") != "flat-v2"
                or version.get("source_commit") != source.source_commit
                or material["SOURCE-COMMIT.txt"].decode("ascii").strip() != source.source_commit
                or source.material_digest is not None
                and sha256(canonical_bytes(version)) != source.material_digest):
            raise ValueError()
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, ReleaseError):
        raise _error("CONFIG_PLAN_FIELD_UNSUPPORTED") from None
    return _BROWSER_TEMPLATES[new_mode]


def _ldap_revoke_compat_source(source):
    return source is not None and source.source_commit == LDAP_REVOKE_COMPAT_SOURCE


def _verify_ldap_revoke_compat_material(source, template=None):
    """Require the exact sealed pre-fix material before adding one worker projection."""
    root = Path(source.version_root)
    try:
        if (
            not root.is_absolute()
            or root.name != LDAP_REVOKE_COMPAT_VERSION
            or root.resolve(strict=True) != root
            or not source.material_digest
        ):
            raise ValueError()
        for directory in (root, root / "templates"):
            if (not directory.is_dir() or directory.resolve(strict=True) != directory
                    or os.name == "posix"
                    and (directory.stat().st_uid != 0 or directory.stat().st_mode & 0o022)):
                raise ValueError()
        static = {name: read_ordinary(root / name) for name in (
            "VERSION.json", "SOURCE-COMMIT.txt", "templates/docker-compose.yml",
        )}
        version = json.loads(static["VERSION.json"])
        if (
            version["product_version"] != LDAP_REVOKE_COMPAT_VERSION
            or version["layout"] != "flat-v2"
            or version["schema_version"] != 2
            or version["source_commit"] != source.source_commit
            or static["SOURCE-COMMIT.txt"].decode("ascii").strip() != source.source_commit
            or sha256(canonical_bytes(version)) != source.material_digest
            or sha256(static["templates/docker-compose.yml"]) != _LDAP_REVOKE_COMPAT_TEMPLATE
            or (template is not None and template.encode("utf-8") != static["templates/docker-compose.yml"])
        ):
            raise ValueError()
        manifest = read_ordinary(root / "MANIFEST-SHA256.txt").decode("ascii").splitlines()
        for name, content in static.items():
            entries = [line for line in manifest if line.endswith("  " + name)]
            if entries != [sha256(content) + "  " + name]:
                raise ValueError()
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, ReleaseError):
        raise _error("CONFIG_LDAP_REVOKE_COMPAT_MATERIAL_INVALID") from None


def ldap_revoke_policy_transition(base, target, *, source, approved_fields):
    """Only materialize or omit the existing API default in a worker-only plan."""
    field = LDAP_REVOKE_POLICY_FIELD
    if not _ldap_revoke_compat_source(source) or base.get(field) == target.get(field):
        return False
    if (
        set(approved_fields) != {field}
        or {k: v for k, v in base.items() if k != field}
        != {k: v for k, v in target.items() if k != field}
        or {base.get(field), target.get(field)} != {None, LDAP_DEFAULTS[field]}
    ):
        raise _error("CONFIG_LDAP_REVOKE_COMPAT_SCOPE_INVALID")
    _verify_ldap_revoke_compat_material(source)
    return True


def render_role_expectations(
    actual_roles: Mapping[str, RoleSnapshot],
    *,
    base_values: Mapping[str, Any],
    target_values: Mapping[str, Any],
    approved_fields: Sequence[str],
    role_overrides: Mapping[str, RoleSnapshot] | None = None,
    source: SourceIdentity | None = None,
    schema: ConfigSchema = DEFAULT_SCHEMA,
) -> dict[str, RoleSnapshot]:
    """Project an approved target onto complete actual role facts."""
    base = _normalize_observed_values(base_values, schema=schema)
    target = _normalize_observed_values(target_values, schema=schema)
    approved = set(approved_fields)
    changed = {
        key
        for key in set(base) | set(target)
        if str(base.get(key)) != str(target.get(key))
    }
    ldap_revoke_policy_transition(
        base, target, source=source, approved_fields=approved_fields
    )
    browser_template = browser_mode_template_transition(
        base, target, source=source, approved_fields=approved_fields)
    if browser_template is not None:
        validate_browser_target(target)
    unsupported = {
        key
        for key in changed
        if schema.field(key) is None
        or (schema.field(key).ownership in {"generated", "controlled_capability"}
            and not (key == "BROWSER_NGINX_TEMPLATE" and browser_template is not None))
    }
    if unsupported:
        raise _error("CONFIG_PLAN_FIELD_UNSUPPORTED")
    if changed - approved:
        raise _error("CONFIG_PLAN_FIELD_UNAUTHORIZED")
    expectations = dict(actual_roles)
    target_clients = {item.client: item for item in map_database_clients(target)}
    for role, projection in _ROLE_DATABASE_TARGETS.items():
        snapshot = expectations.get(role)
        if snapshot is None:
            continue
        database_key, user_key, database_env_key, user_env_key = projection
        environment = dict(snapshot.environment)
        changed_role_database = False
        if database_key in changed and database_env_key in environment:
            environment[database_env_key] = target[database_key]
            changed_role_database = True
        if user_key in changed and user_env_key in environment:
            environment[user_env_key] = target[user_key]
            changed_role_database = True
        updated = snapshot
        if changed_role_database:
            updated = replace(updated, environment=environment)
        if snapshot.database_client is not None and role in target_clients:
            updated = replace(updated, database_client=target_clients[role])
        expectations[role] = updated
    for key in changed:
        # LDAP fields and file references are projected by _ldap_roles below.
        if key in LDAP_DEFAULTS or key in {
            "APP_MYSQL_DATABASE",
            "APP_MYSQL_USER",
            "GATEWAY_MYSQL_DATABASE",
            "GATEWAY_MYSQL_USER",
            "GUACAMOLE_MYSQL_DATABASE",
            "GUACAMOLE_MYSQL_USER",
        }:
            continue
        for role, snapshot in tuple(expectations.items()):
            if key in snapshot.environment:
                environment = dict(snapshot.environment)
                environment[key] = target[key]
                expectations[role] = replace(snapshot, environment=environment)
    # MODE is a global selector, while the unchanged Compose contract uses
    # prefixed consumer keys. Derive the mode even for a later ordinary change
    # whose stored actual role facts predate the HTTPS baseline.
    mode = target.get("BROWSER_TRANSPORT_MODE")
    mode_consumers = {
        **{role: "APP_BROWSER_TRANSPORT_MODE" for role in
           (*APP_DATABASE_CLIENTS, *APP_DATABASE_INIT_CLIENTS, "p2-003e-readiness-gate")},
        **{role: "GATEWAY_BROWSER_TRANSPORT_MODE" for role in
           (*GATEWAY_DATABASE_CLIENTS, *GATEWAY_DATABASE_INIT_CLIENTS)},
    }
    for role, key in mode_consumers.items():
        snapshot = expectations.get(role)
        if mode in _BROWSER_TEMPLATES and snapshot is not None:
            environment = dict(snapshot.environment)
            if key in environment:
                environment[key] = mode
            expectations[role] = replace(snapshot, environment=environment)
    for role, override in (role_overrides or {}).items():
        current = expectations.get(role)
        if current is None:
            raise _error("CONFIG_ROLE_UNKNOWN")
        if current.environment != override.environment and f"role.{role}.environment" not in approved:
            raise _error("CONFIG_PLAN_FIELD_UNAUTHORIZED")
        if current.command != override.command and f"role.{role}.command" not in approved:
            raise _error("CONFIG_PLAN_FIELD_UNAUTHORIZED")
        if current.user != override.user and f"role.{role}.user" not in approved:
            raise _error("CONFIG_PLAN_FIELD_UNAUTHORIZED")
        if current.group_add != override.group_add and f"role.{role}.group_add" not in approved:
            raise _error("CONFIG_PLAN_FIELD_UNAUTHORIZED")
        if current.ports != override.ports and f"role.{role}.ports" not in approved:
            raise _error("CONFIG_PLAN_FIELD_UNAUTHORIZED")
        if current.networks != override.networks and f"role.{role}.networks" not in approved:
            raise _error("CONFIG_PLAN_FIELD_UNAUTHORIZED")
        if current.volumes != override.volumes and f"role.{role}.volumes" not in approved:
            raise _error("CONFIG_PLAN_FIELD_UNAUTHORIZED")
        if current.secret_refs != override.secret_refs or current.allowed_secrets != override.allowed_secrets:
            if f"role.{role}.secret_refs" not in approved:
                raise _error("CONFIG_PLAN_FIELD_UNAUTHORIZED")
        expectations[role] = override
    from .c2_config import role_environment
    expectations = {role: replace(snapshot, environment=role_environment(role, snapshot.environment, target))
                    for role,snapshot in expectations.items()}
    expectations = _onboarding_roles(expectations, base, target)
    expectations = _certificate_policy_roles(expectations, target)
    expectations = _ldap_roles(expectations, target)
    return expectations


def _bind_reference_matches(
    reference: str,
    volumes: Any,
    *,
    project_directory: str | None,
) -> bool:
    parts = reference.split(":")
    if len(parts) < 2:
        return False
    expected_source, expected_target = parts[0], parts[1]
    expected_mode = parts[2] if len(parts) > 2 else "rw"
    if expected_mode not in {"ro", "rw"}:
        return False
    if not isinstance(volumes, list):
        return False
    for item in volumes:
        if isinstance(item, str):
            if item == reference:
                return True
            continue
        if not isinstance(item, Mapping):
            continue
        if str(item.get("target", "")) != expected_target:
            continue
        actual_source = str(item.get("source", ""))
        if expected_source.startswith(".") or expected_source.startswith("/"):
            if project_directory is None:
                return False
            expected_path = os.path.normpath(
                expected_source
                if os.path.isabs(expected_source)
                else os.path.join(project_directory, expected_source)
            )
            source_matches = os.path.normpath(actual_source) == expected_path
        else:
            source_matches = (
                actual_source == expected_source
                or actual_source.endswith("_" + expected_source)
            )
        read_only = bool(item.get("read_only", False))
        mode_matches = (expected_mode == "ro") == read_only
        if source_matches and mode_matches:
            return True
    return False


def _volume_reference_matches(
    expected: VolumeReference,
    actual: VolumeReference,
    *,
    project_directory: str | None,
) -> bool:
    """Compare the typed volume tuple without losing Compose path semantics."""
    if (
        expected.type != actual.type
        or expected.target != actual.target
        or expected.read_only != actual.read_only
    ):
        return False
    if expected.type == "bind":
        if project_directory is None and not os.path.isabs(expected.source):
            return False
        expected_source = (
            expected.source
            if os.path.isabs(expected.source)
            else os.path.join(project_directory or "", expected.source)
        )
        return os.path.normpath(expected_source) == os.path.normpath(actual.source)
    if expected.type == "volume":
        return actual.source == expected.source or actual.source.endswith(
            "_" + expected.source
        )
    return expected.source == actual.source


def _validate_role_render_projection(
    compose_json: Mapping[str, Any],
    role_values: Mapping[str, RoleSnapshot],
    *,
    project_directory: str | None = None,
    env_values: Mapping[str, str] | None = None,
) -> None:
    services = compose_json.get("services")
    if not isinstance(services, Mapping):
        raise _error("COMPOSE_READBACK_INVALID")
    if set(services) - KNOWN_ROLE_NAMES:
        raise _error("CONFIG_ROLE_UNKNOWN")
    for role, snapshot in role_values.items():
        service = services.get(role)
        if not isinstance(service, Mapping):
            raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")
        if snapshot.image is not None and service.get("image") != snapshot.image:
            raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")
        secret_specs = tuple(_iter_secret_specs(service.get("secrets", [])))
        if len({source for source, _target in secret_specs}) != len(secret_specs):
            raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")
        service_secrets = dict(secret_specs)
        expected_secrets = {item.compose_name for item in snapshot.secret_refs}
        if set(service_secrets) != expected_secrets:
            raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")
        if not set(service_secrets) <= set(snapshot.allowed_secrets):
            raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")
        for secret in snapshot.secret_refs:
            expected_target = secret.target or _default_secret_target(secret.compose_name)
            actual_target = service_secrets.get(secret.compose_name)
            if actual_target is None or actual_target != expected_target:
                raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")
        raw_environment = service.get("environment", {})
        if isinstance(raw_environment, list):
            if any(
                not isinstance(item, str) or "=" not in item
                for item in raw_environment
            ):
                raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")
            environment = {
                item.split("=", 1)[0]: item.split("=", 1)[1]
                for item in raw_environment
            }
        elif isinstance(raw_environment, Mapping):
            environment = {
                str(key): str(value) for key, value in raw_environment.items()
            }
        else:
            environment = {}
        if set(environment) != set(snapshot.environment):
            raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")
        for key, expected in snapshot.environment.items():
            if key not in environment:
                raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")
            # The capability value is deliberately absent from writable
            # revisions.  A real render resolves its inherit_active rule
            # through the validated resolver, so role evidence recorded at
            # import time may legitimately differ from this target value.
            if key == CONTROLLED_CAPABILITY_KEY and env_values is not None:
                if key not in env_values:
                    raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")
                expected = env_values[key]
            actual_value = decode_compose_serialized_value(environment[key])
            spec = DEFAULT_SCHEMA.field(key)
            if spec is not None and spec.value_type == "json":
                try:
                    if json.loads(actual_value) != json.loads(expected):
                        raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")
                except (TypeError, ValueError) as exc:
                    raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED") from exc
            elif spec is not None and spec.value_type == "float":
                # Validate with the existing finite-value rule, then compare
                # parsed values; .15g normalization may lose distinguishing bits.
                spec.normalize(actual_value)
                spec.normalize(expected)
                if float(actual_value.strip()) != float(expected.strip()):
                    raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")
            elif actual_value != expected:
                raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")
        actual_command = service.get("command")
        if isinstance(actual_command, str):
            actual_command = (actual_command,)
        elif isinstance(actual_command, list):
            actual_command = tuple(str(item) for item in actual_command)
        elif actual_command is None:
            actual_command = ()
        if tuple(actual_command) != snapshot.command:
            raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")
        if (service.get('user') or None) != (snapshot.user or None):
            raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")
        if _numeric_groups(service.get('group_add', ())) != snapshot.group_add:
            raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")
        actual_ports = tuple(
            PortReference.from_value(item) for item in service.get("ports", [])
        )
        if actual_ports != snapshot.ports:
            raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")
        actual_networks = service.get("networks", {})
        if isinstance(actual_networks, Mapping):
            actual_networks = [
                {"name": name, **(attrs if isinstance(attrs, Mapping) else {})}
                for name, attrs in actual_networks.items()
            ]
        actual_network_refs = tuple(
            NetworkReference.from_value(item) for item in (actual_networks or [])
        )
        actual_network_map = {
            item.name: item.attributes for item in actual_network_refs
        }
        defaults = {'aliases': [], 'link_local_ips': [], 'priority': 0, 'gw_priority': 0,
                    'ipv4_address': None, 'ipv6_address': None, 'interface_name': None,
                    'mac_address': None, 'driver_opts': {}}
        def explicit_attributes(attrs):
            return {key: value for key, value in attrs.items()
                    if key not in defaults or value != defaults[key]}
        expected_network_map = {item.name: explicit_attributes(item.attributes) for item in snapshot.networks}
        if (len(actual_network_map) != len(actual_network_refs)
                or {name: explicit_attributes(attrs) for name, attrs in actual_network_map.items()} != expected_network_map):
            raise _error('CONFIG_ROLE_REFERENCE_UNEXPRESSED')
        raw_volumes = service.get("volumes", [])
        if not isinstance(raw_volumes, list):
            raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")
        try:
            actual_volumes = tuple(
                VolumeReference.from_value(item) for item in raw_volumes
            )
        except ReleaseError as exc:
            raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED") from exc
        if len(actual_volumes) != len(snapshot.volumes):
            raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")
        unmatched = list(actual_volumes)
        for expected_volume in snapshot.volumes:
            for index, actual_volume in enumerate(unmatched):
                if _volume_reference_matches(
                    expected_volume,
                    actual_volume,
                    project_directory=project_directory,
                ):
                    del unmatched[index]
                    break
            else:
                raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")
        client = snapshot.database_client
        if client is not None:
            if client.database_role == "app":
                name_key, user_key = "APP_DATABASE_NAME", "APP_DATABASE_USER"
            elif client.database_role == "gateway":
                name_key, user_key = "GATEWAY_DATABASE_NAME", "GATEWAY_DATABASE_USER"
            else:
                name_key, user_key = "MYSQL_DATABASE", "MYSQL_USERNAME"
            if (
                environment.get(name_key) != client.database
                or environment.get(user_key) != client.username
            ):
                raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")
        expected_binds = list(snapshot.bind_refs)
        expected_binds.extend(
            f"{item.source}:{item.target}:{'ro' if item.read_only else 'rw'}"
            for item in snapshot.volumes
        )
        if any(
            not _bind_reference_matches(
                bind,
                service.get("volumes", []),
                project_directory=project_directory,
            )
            for bind in expected_binds
        ):
            raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")
        if env_values is not None:
            top_secrets = compose_json.get("secrets", {})
            if not isinstance(top_secrets, Mapping):
                raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")
            for secret in snapshot.secret_refs:
                definition = top_secrets.get(secret.compose_name)
                if not isinstance(definition, Mapping):
                    raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")
                source_key = secret.source_key
                expected_source = env_values.get(source_key)
                actual_source = definition.get("file")
                if expected_source is None or not isinstance(actual_source, str):
                    raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")
                expected_path = (
                    expected_source
                    if project_directory is None or os.path.isabs(expected_source)
                    else os.path.join(project_directory, expected_source)
                )
                if os.path.normpath(actual_source) != os.path.normpath(expected_path):
                    raise _error("CONFIG_ROLE_REFERENCE_UNEXPRESSED")


PVE_HOST_MAPPING_FIELD = 'PVE_HOST_MAPPING'
PVE_HOST_MAPPING_ROLES = ('api', 'revoke-worker', 'proxmox-refresh-worker')


def normalize_pve_host_mapping(value, values):
    if value is None:
        return None
    if not isinstance(value, Mapping) or set(value) != {'hostname','address'}:
        raise _error('PVE_HOST_MAPPING_INVALID')
    hostname = value['hostname']
    address = value['address']
    from urllib.parse import urlsplit
    import ipaddress
    if (not isinstance(hostname,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]{0,252}',hostname)
            or hostname.lower() != (urlsplit(values.get('APP_PROXMOX_API_BASE_URL','')).hostname or '').lower()
            or not isinstance(address,str)):
        raise _error('PVE_HOST_MAPPING_INVALID')
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        raise _error('PVE_HOST_MAPPING_INVALID') from None
    if parsed.is_unspecified or parsed.is_multicast or parsed.is_loopback:
        raise _error('PVE_HOST_MAPPING_INVALID')
    return {'hostname':hostname.lower(),'address':str(parsed)}


def _pve_mapping_compose(text, mapping):
    if mapping is None:
        return text
    lines = text.splitlines(keepends=True)
    for role in PVE_HOST_MAPPING_ROLES:
        hits = [i for i,line in enumerate(lines) if line.rstrip() == '  '+role+':']
        if len(hits) != 1:
            raise _error('PVE_HOST_MAPPING_ROLE_MISSING')
        start = hits[0]
        end = next((i for i in range(start+1,len(lines)) if re.match(r'^  [A-Za-z0-9_-]+:',lines[i]) or lines[i] and not lines[i][0].isspace()),len(lines))
        if any(re.match(r'^    extra_hosts:',line) for line in lines[start+1:end]):
            raise _error('PVE_HOST_MAPPING_TEMPLATE_CONFLICT')
        lines[start+1:start+1] = ['    extra_hosts:\n','      '+json.dumps(mapping['hostname'])+': '+json.dumps(mapping['address'])+'\n']
    return ''.join(lines)


def validate_pve_host_projection(rendered, mapping):
    for role in PVE_HOST_MAPPING_ROLES:
        service = rendered.get('services',{}).get(role,{})
        hosts = service.get('extra_hosts') or {}
        if isinstance(hosts,list):
            normalized = {}
            for entry in hosts:
                if not isinstance(entry,str) or not ('=' in entry or ':' in entry):
                    raise _error('PVE_HOST_MAPPING_READBACK_INVALID')
                name,address = entry.split('=',1) if '=' in entry else entry.split(':',1)
                if name in normalized:
                    raise _error('PVE_HOST_MAPPING_READBACK_INVALID')
                normalized[name] = address
            hosts = normalized
        expected = {} if mapping is None else {mapping['hostname']:mapping['address']}
        if hosts != expected:
            raise _error('PVE_HOST_MAPPING_READBACK_INVALID')


@dataclass(frozen=True)
class ConfigDraft:
    environment: str
    source: SourceIdentity
    values: Mapping[str, str]
    field_sources: Mapping[str, str]
    database_clients: tuple[DatabaseClient, ...]
    role_values: Mapping[str, RoleSnapshot] = field(default_factory=dict)
    capability_rules: Mapping[str, CapabilityRule] = field(default_factory=dict)
    actual_capability_facts: Mapping[str, bool] = field(
        default_factory=dict, repr=False, compare=False
    )
    sampled_at: str | None = None
    pve_host_mapping: Mapping[str, str] | None = field(default=None, repr=False)

    @property
    def fingerprint(self) -> str:
        return sha256(canonical_bytes(self.to_mapping()))

    def private_capability_evidence(self) -> dict[str, bool]:
        """Return raw actual capability facts for owner-only evidence handling."""
        return dict(self.actual_capability_facts)

    def to_mapping(self) -> dict[str, Any]:
        return {
            "schema_version": CONFIG_SCHEMA_VERSION,
            "environment": self.environment,
            "source": self.source.to_mapping(),
            "values": dict(sorted(self.values.items())),
            **({"pve_host_mapping":dict(self.pve_host_mapping)} if self.pve_host_mapping is not None else {}),
            "field_sources": dict(sorted(self.field_sources.items())),
            "database_clients": [
                client.to_mapping() for client in self.database_clients
            ],
            "role_values": {
                role: role_values.to_mapping()
                for role, role_values in sorted(self.role_values.items())
            },
            "capability_rules": {
                key: rule.to_mapping()
                for key, rule in sorted(self.capability_rules.items())
            },
            **({"sampled_at": self.sampled_at} if self.sampled_at else {}),
        }


@dataclass(frozen=True)
class ActualConfigSnapshot:
    """Synthetic or caller-collected actual input; values remain reference-only."""

    environment: str
    source: SourceIdentity
    values: Mapping[str, Any]
    role_values: Mapping[str, RoleSnapshot | Mapping[str, Any]] = field(
        default_factory=dict
    )
    sampled_at: str | None = None
    pve_host_mapping: Mapping[str, str] | None = field(default=None, repr=False)


def import_actual(
    values_or_text: Mapping[str, Any] | str | ActualConfigSnapshot,
    *,
    environment: str,
    source: SourceIdentity,
    schema: ConfigSchema = DEFAULT_SCHEMA,
    role_values: Mapping[str, RoleSnapshot | Mapping[str, Any]] | None = None,
    sampled_at: str | None = None,
    require_complete: bool = True,
) -> ConfigDraft:
    pve_host_mapping = getattr(values_or_text, 'pve_host_mapping', None)
    if isinstance(values_or_text, ActualConfigSnapshot):
        if values_or_text.environment != environment or values_or_text.source != source:
            raise _error("CONFIG_INPUT_IDENTITY_MISMATCH")
        if role_values is None:
            role_values = values_or_text.role_values
        if sampled_at is None:
            sampled_at = values_or_text.sampled_at
        values_or_text = values_or_text.values
    values = (
        parse_env(values_or_text, schema=schema)
        if isinstance(values_or_text, str)
        else values_or_text
    )
    normalized_all = schema.normalize(values)
    normalized_all = bind_ldap_source_fingerprints(normalized_all)
    if require_complete:
        missing = sorted(set(schema.authoritative_key_names) - set(normalized_all))
        if missing:
            raise _error("CONFIG_MISSING_KEY")
    control_value = normalized_all.get(CONTROLLED_CAPABILITY_KEY)
    if control_value is None:
        raise _error("CAPABILITY_RULE_REQUIRED")
    capability_facts = {CONTROLLED_CAPABILITY_KEY: control_value == "true"}
    normalized = {
        key: value
        for key, value in normalized_all.items()
        if key != CONTROLLED_CAPABILITY_KEY
    }
    field_sources = {name: "actual" for name in normalized}
    field_sources[CONTROLLED_CAPABILITY_KEY] = "inherit_active"
    raw_roles = role_values or {}
    roles = {
        role: item
        if isinstance(item, RoleSnapshot)
        else RoleSnapshot.from_mapping(role, item)
        for role, item in raw_roles.items()
    }
    clients = map_database_clients(normalized)
    by_role = {item.client: item for item in clients}
    roles = {
        role: snapshot.with_database_client(by_role[role])
        if role in by_role
        else snapshot
        for role, snapshot in roles.items()
    }
    validate_role_database_snapshot(normalized, roles, schema=schema)
    return ConfigDraft(
        environment=environment,
        source=source,
        values=normalized,
        field_sources=field_sources,
        database_clients=clients,
        role_values=roles,
        capability_rules={
            CONTROLLED_CAPABILITY_KEY: CapabilityRule(CONTROLLED_CAPABILITY_KEY)
        },
        actual_capability_facts=capability_facts,
        sampled_at=sampled_at,
        pve_host_mapping=normalize_pve_host_mapping(pve_host_mapping, normalized),
    )


@dataclass(frozen=True)
class ConfigRevision:
    revision: str
    environment: str
    source: SourceIdentity
    values: Mapping[str, str]
    config_digest: str
    schema_version: int = CONFIG_SCHEMA_VERSION
    parent_revision: str | None = None
    role_values: Mapping[str, RoleSnapshot] = field(default_factory=dict)
    capability_rules: Mapping[str, CapabilityRule] = field(default_factory=dict)
    pve_host_mapping: Mapping[str, str] | None = field(default=None, repr=False)

    @classmethod
    def from_values(
        cls,
        revision: str,
        environment: str,
        source: SourceIdentity,
        values: Mapping[str, Any],
        *,
        parent_revision: str | None = None,
        role_values: Mapping[str, RoleSnapshot] | None = None,
        capability_rules: Mapping[str, CapabilityRule] | None = None,
        schema: ConfigSchema = DEFAULT_SCHEMA,
        pve_host_mapping: Mapping[str,str] | None = None,
    ) -> "ConfigRevision":
        if CONTROLLED_CAPABILITY_KEY in values:
            raise _error("CONTROL_FIELD_STATIC_VALUE_FORBIDDEN")
        normalized = schema.normalize(values)
        from .c2_config import validate_values
        validate_values(normalized)
        mapping = normalize_pve_host_mapping(pve_host_mapping,normalized)
        if not role_values:
            raise _error("CONFIG_ROLE_SNAPSHOT_MISSING")
        clients = map_database_clients(normalized)
        by_role = {item.client: item for item in clients}
        snapshots = {
            role: snapshot.with_database_client(by_role[role])
            if role in by_role
            else snapshot
            for role, snapshot in role_values.items()
        }
        from .c2_config import role_environment
        snapshots = {role:replace(snapshot,environment=role_environment(role,snapshot.environment,normalized))
                     for role,snapshot in snapshots.items()}
        validate_role_database_snapshot(normalized, snapshots, schema=schema)
        rules = dict(capability_rules or {})
        if set(rules) != {CONTROLLED_CAPABILITY_KEY} or rules.get(
            CONTROLLED_CAPABILITY_KEY
        ) != CapabilityRule(CONTROLLED_CAPABILITY_KEY):
            raise _error("CAPABILITY_RULE_REQUIRED")
        body = {
            "schema_version": CONFIG_SCHEMA_VERSION,
            "environment": environment,
            "source": source.to_mapping(),
            "values": dict(sorted(normalized.items())),
            **({"pve_host_mapping":mapping} if mapping is not None else {}),
            "role_values": {
                key: value.to_mapping() for key, value in sorted(snapshots.items())
            },
            "capability_rules": {
                key: value.to_mapping() for key, value in sorted(rules.items())
            },
        }
        return cls(
            revision=revision,
            environment=environment,
            source=source,
            values=normalized,
            pve_host_mapping=mapping,
            config_digest=sha256(canonical_bytes(body)),
            parent_revision=parent_revision,
            role_values=snapshots,
            capability_rules=rules,
        )

    @classmethod
    def from_draft(
        cls, revision: str, draft: ConfigDraft, *, parent_revision: str | None = None
    ) -> "ConfigRevision":
        return cls.from_values(
            revision,
            draft.environment,
            draft.source,
            draft.values,
            parent_revision=parent_revision,
            role_values=draft.role_values,
            capability_rules=draft.capability_rules,
            pve_host_mapping=draft.pve_host_mapping,
        )

    @classmethod
    def from_mapping(
        cls, value: Mapping[str, Any], *, schema: ConfigSchema = DEFAULT_SCHEMA
    ) -> "ConfigRevision":
        try:
            if value.get("schema_version") != CONFIG_SCHEMA_VERSION:
                raise ValueError("unsupported revision schema")
            source_value = value["source"]
            if not isinstance(source_value, Mapping) or not isinstance(
                value.get("values"), Mapping
            ):
                raise TypeError("revision source and values must be mappings")
            raw_roles = value.get("role_values")
            raw_rules = value.get("capability_rules")
            if not isinstance(raw_roles, Mapping) or not isinstance(raw_rules, Mapping):
                raise TypeError("revision role values and rules must be mappings")
            role_values = {
                str(role): (
                    item
                    if isinstance(item, RoleSnapshot)
                    else RoleSnapshot.from_mapping(str(role), item)
                )
                for role, item in raw_roles.items()
            }
            capability_rules = {
                str(key): (
                    item
                    if isinstance(item, CapabilityRule)
                    else CapabilityRule(str(item["key"]), str(item["resolver"]))
                )
                for key, item in raw_rules.items()
            }
            source = SourceIdentity(
                version_root=str(source_value["version_root"]),
                source_commit=str(source_value["source_commit"]),
                material_digest=source_value.get("material_digest"),
            )
            result = cls.from_values(
                str(value["revision"]),
                str(value["environment"]),
                source,
                value["values"],
                parent_revision=value.get("parent_revision"),
                role_values=role_values,
                capability_rules=capability_rules,
                schema=schema,
                pve_host_mapping=value.get("pve_host_mapping"),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise _error("CONFIG_REVISION_INVALID") from exc
        if result.config_digest != value.get("config_digest"):
            raise _error("CONFIG_REVISION_INVALID")
        return result

    def to_mapping(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "revision": self.revision,
            "environment": self.environment,
            "source": self.source.to_mapping(),
            "config_digest": self.config_digest,
            "values": dict(sorted(self.values.items())),
            **({"pve_host_mapping":dict(self.pve_host_mapping)} if self.pve_host_mapping is not None else {}),
            "role_values": {
                key: value.to_mapping()
                for key, value in sorted(self.role_values.items())
            },
            "capability_rules": {
                key: value.to_mapping()
                for key, value in sorted(self.capability_rules.items())
            },
            **(
                {"parent_revision": self.parent_revision}
                if self.parent_revision
                else {}
            ),
        }

    @property
    def fingerprint(self) -> str:
        return sha256(canonical_bytes(self.to_mapping()))

    @property
    def content_fingerprint(self) -> str:
        """Fingerprint of the immutable config content, excluding its label."""
        body = {
            "schema_version": self.schema_version,
            "environment": self.environment,
            "source": self.source.to_mapping(),
            "values": dict(sorted(self.values.items())),
            **({"pve_host_mapping":dict(self.pve_host_mapping)} if self.pve_host_mapping is not None else {}),
            "role_values": {
                key: value.to_mapping()
                for key, value in sorted(self.role_values.items())
            },
            "capability_rules": {
                key: value.to_mapping()
                for key, value in sorted(self.capability_rules.items())
            },
        }
        return sha256(canonical_bytes(body))


@dataclass(frozen=True)
class DriftEntry:
    key: str
    ownership: str
    base: str | None
    current: str | None
    target: str | None
    kind: str


@dataclass(frozen=True)
class DriftReport:
    entries: tuple[DriftEntry, ...]
    ordinary: tuple[DriftEntry, ...]
    generated: tuple[DriftEntry, ...]
    controlled: tuple[DriftEntry, ...]
    unknown: tuple[DriftEntry, ...]
    unchanged: tuple[str, ...]

    @property
    def has_drift(self) -> bool:
        return bool(self.entries)

    def to_mapping(self) -> dict[str, Any]:
        def encode(entry):
            return {
                "key": entry.key,
                "ownership": entry.ownership,
                "base": entry.base,
                "current": entry.current,
                "target": entry.target,
                "kind": entry.kind,
            }
        return {
            "entries": [encode(entry) for entry in self.entries],
            "ordinary": [encode(entry) for entry in self.ordinary],
            "generated": [encode(entry) for entry in self.generated],
            "controlled": [encode(entry) for entry in self.controlled],
            "unknown": [encode(entry) for entry in self.unknown],
            "unchanged": list(self.unchanged),
        }


def three_way_drift(
    base: Mapping[str, Any],
    current: Mapping[str, Any],
    target: Mapping[str, Any],
    *,
    schema: ConfigSchema = DEFAULT_SCHEMA,
) -> DriftReport:
    keys = set(base) | set(current) | set(target)
    entries: list[DriftEntry] = []
    ordinary: list[DriftEntry] = []
    generated: list[DriftEntry] = []
    controlled: list[DriftEntry] = []
    unknown: list[DriftEntry] = []
    unchanged: list[str] = []
    for key in sorted(keys):
        base_value = None if key not in base else str(base[key])
        current_value = None if key not in current else str(current[key])
        target_value = None if key not in target else str(target[key])
        if current_value == base_value and target_value == base_value:
            unchanged.append(key)
            continue
        spec = schema.field(key)
        ownership = spec.ownership if spec else "unknown"
        if current_value == target_value:
            kind = "planned" if current_value != base_value else "unchanged"
        elif current_value == base_value:
            kind = "target_change"
        elif target_value == base_value:
            kind = "external_change"
        else:
            kind = "conflict"
        entry = DriftEntry(
            key, ownership, base_value, current_value, target_value, kind
        )
        entries.append(entry)
        if spec is None:
            unknown.append(entry)
        elif ownership == "controlled_capability":
            controlled.append(entry)
        elif ownership == "generated":
            generated.append(entry)
        else:
            ordinary.append(entry)
    return DriftReport(
        entries=tuple(entries),
        ordinary=tuple(ordinary),
        generated=tuple(generated),
        controlled=tuple(controlled),
        unknown=tuple(unknown),
        unchanged=tuple(unchanged),
    )


@dataclass(frozen=True)
class ReconcileResult:
    values: Mapping[str, str]
    adopted: tuple[str, ...]
    restored: tuple[str, ...]
    report: DriftReport

    def to_mapping(self) -> dict[str, Any]:
        return {
            "values": dict(sorted(self.values.items())),
            "adopted": list(self.adopted),
            "restored": list(self.restored),
            "report": self.report.to_mapping(),
        }


def reconcile_config(
    base: Mapping[str, Any],
    current: Mapping[str, Any],
    target: Mapping[str, Any],
    *,
    action: str,
    fields: Sequence[str] | None = None,
    schema: ConfigSchema = DEFAULT_SCHEMA,
) -> ReconcileResult:
    if action not in {"adopt", "restore"}:
        raise _error("CONFIG_RECONCILE_ACTION_INVALID")
    report = three_way_drift(base, current, target, schema=schema)
    selected = (
        set(fields) if fields is not None else {entry.key for entry in report.entries}
    )
    known = {entry.key for entry in report.entries}
    if not selected <= known:
        raise _error("CONFIG_UNKNOWN_KEY")
    selected_entries = [entry for entry in report.entries if entry.key in selected]
    if any(entry.ownership == "unknown" for entry in selected_entries):
        raise _error("CONFIG_UNKNOWN_KEY")
    if any(entry.ownership == "controlled_capability" for entry in selected_entries):
        raise _error(
            "CONTROL_FIELD_ADOPT_UNSUPPORTED"
            if action == "adopt"
            else "CONTROL_FIELD_RESTORE_UNSUPPORTED"
        )
    if any(entry.ownership == "generated" for entry in selected_entries):
        raise _error("GENERATED_FIELD_RECONCILE_UNSUPPORTED")
    output = {key: str(value) for key, value in target.items()}
    adopted: list[str] = []
    restored: list[str] = []
    for entry in selected_entries:
        if action == "adopt":
            if entry.current is None:
                output.pop(entry.key, None)
            else:
                output[entry.key] = entry.current
            adopted.append(entry.key)
        else:
            if entry.base is None:
                output.pop(entry.key, None)
            else:
                output[entry.key] = entry.base
            restored.append(entry.key)
    return ReconcileResult(
        values=schema.normalize(output),
        adopted=tuple(adopted),
        restored=tuple(restored),
        report=report,
    )


@dataclass(frozen=True)
class ConfigPlan:
    plan_id: str
    environment: str
    base_revision: str
    target_revision: str
    source: SourceIdentity
    allowed_fields: tuple[str, ...]
    current_fingerprint: str
    target_fingerprint: str
    plan_fingerprint: str

    def to_mapping(self) -> dict[str, Any]:
        return {
            "schema_version": CONFIG_SCHEMA_VERSION,
            "plan_id": self.plan_id,
            "environment": self.environment,
            "base_revision": self.base_revision,
            "target_revision": self.target_revision,
            "source": self.source.to_mapping(),
            "allowed_fields": list(self.allowed_fields),
            "current_fingerprint": self.current_fingerprint,
            "target_fingerprint": self.target_fingerprint,
            "plan_fingerprint": self.plan_fingerprint,
        }


def _normalize_observed_values(
    values: Mapping[str, Any],
    *,
    schema: ConfigSchema,
) -> dict[str, str]:
    normalized = schema.normalize(values)
    control = normalized.pop(CONTROLLED_CAPABILITY_KEY, None)
    if control is not None and control not in {"true", "false"}:
        raise _error("CONFIG_INVALID_VALUE")
    return normalized


def create_plan(
    base: ConfigRevision,
    target: ConfigRevision,
    *,
    allowed_fields: Sequence[str],
    current_values: Mapping[str, Any] | None = None,
    plan_id: str | None = None,
    schema: ConfigSchema = DEFAULT_SCHEMA,
) -> ConfigPlan:
    fields_set = set(allowed_fields)
    for name,(source_key,_target) in LDAP_SECRET_TARGETS.items():
        if LDAP_SOURCE_HASHES[name] in fields_set and source_key not in fields_set:
            raise _error('CONFIG_PLAN_FIELD_UNAUTHORIZED')
        if source_key in fields_set:
            fields_set.add(LDAP_SOURCE_HASHES[name])
    fields = tuple(sorted(fields_set))
    if any(schema.field(name) is None and name != PVE_HOST_MAPPING_FIELD for name in fields):
        raise _error("CONFIG_UNKNOWN_KEY")
    if base.environment != target.environment or base.source != target.source:
        raise _error("CONFIG_INPUT_IDENTITY_MISMATCH")
    def stable_roles(roles, values):
        result={}
        binding = _onboarding_socket(values)
        for role,snapshot in roles.items():
            value=snapshot.to_mapping()
            value['environment'] = {k:v for k,v in value['environment'].items() if k not in LDAP_DEFAULTS}
            value['secret_refs'] = [r for r in value['secret_refs'] if r['compose_name'] not in LDAP_SECRET_TARGETS]
            value['allowed_secrets'] = [r for r in value['allowed_secrets'] if r not in LDAP_SECRET_TARGETS]
            value['environment']={k:v for k,v in value['environment'].items()
                if not (
                    (role in {'api','p2-003e-readiness','p2-003e-readiness-gate'}
                     and k in {'APP_REGISTRATION_SOURCE_JSON','APP_REGISTRATION_ENABLED'})
                    or (role == 'api' and k == _COMPANY_CERTIFICATE_POLICY_KEY)
                    or (role == 'api' and k in _ONBOARDING_ENV)
                    or k == COLLABORATION_ROLE_KEYS.get(role)
                )}
            if role == 'api' and binding:
                value['volumes'] = [v for v in value['volumes'] if v['target'] != _ONBOARDING_TARGET]
                value['bind_refs'] = [v for v in value['bind_refs'] if ':' + _ONBOARDING_TARGET + ':' not in v]
                groups = [g for g in value.get('group_add', []) if g != binding[1]]
                if groups:
                    value['group_add'] = groups
                else:
                    value.pop('group_add', None)
            result[role]=value
        return result
    if (
        base.role_values.keys() != target.role_values.keys()
        or stable_roles(base.role_values, base.values) != stable_roles(target.role_values, target.values)
        or base.capability_rules != target.capability_rules
    ):
        raise _error("CONFIG_ROLE_IDENTITY_MISMATCH")
    observed_values = _normalize_observed_values(
        base.values if current_values is None else current_values,
        schema=schema,
    )
    observed = ConfigRevision.from_values(
        base.revision,
        base.environment,
        base.source,
        observed_values,
        role_values=base.role_values,
        capability_rules=base.capability_rules,
        schema=schema,
        pve_host_mapping=base.pve_host_mapping,
    )
    changed_fields = {
        key
        for left, right in (
            (base.values, target.values),
            (observed.values, target.values),
        )
        for key in set(left) | set(right)
        if str(left.get(key)) != str(right.get(key))
    }
    validate_ldap_configuration(target.values)
    if ldap_revoke_policy_transition(base.values, target.values, source=base.source,
                                     approved_fields=fields) and observed.values != base.values:
        raise _error("CONFIG_LDAP_REVOKE_COMPAT_SCOPE_INVALID")
    browser_template = browser_mode_template_transition(
        base.values, target.values, source=base.source, approved_fields=fields)
    if browser_template is not None:
        validate_browser_target(target.values)
    # Ordinary observed drift must satisfy the same bounded transition, rather
    # than using a legal base/target pair to admit an unrelated template.
    if browser_template is not None:
        def browser_pair(values):
            return tuple(values.get(key) for key in ("BROWSER_TRANSPORT_MODE", "BROWSER_NGINX_TEMPLATE"))
        if browser_pair(observed.values) not in {browser_pair(base.values), browser_pair(target.values)}:
            raise _error("CONFIG_PLAN_FIELD_UNSUPPORTED")
    if base.pve_host_mapping != target.pve_host_mapping:
        if PVE_HOST_MAPPING_FIELD not in fields:
            raise _error("CONFIG_PLAN_FIELD_UNAUTHORIZED")
    unsupported = {
        key
        for key in changed_fields
        if schema.field(key) is None
        or (schema.field(key).ownership in {"generated", "controlled_capability"}
            and not (key == "BROWSER_NGINX_TEMPLATE" and browser_template is not None))
    }
    if unsupported:
        raise _error("CONFIG_PLAN_FIELD_UNSUPPORTED")
    unauthorized = changed_fields - set(fields)
    if unauthorized:
        raise _error("CONFIG_PLAN_FIELD_UNAUTHORIZED")
    body = {
        "environment": base.environment,
        "base_revision": base.revision,
        "target_revision": target.revision,
        "source": base.source.to_mapping(),
        "allowed_fields": fields,
        "current_fingerprint": observed.content_fingerprint,
        "target_fingerprint": target.content_fingerprint,
    }
    return ConfigPlan(
        plan_id=plan_id or uuid.uuid4().hex,
        environment=base.environment,
        base_revision=base.revision,
        target_revision=target.revision,
        source=base.source,
        allowed_fields=fields,
        current_fingerprint=observed.content_fingerprint,
        target_fingerprint=target.content_fingerprint,
        plan_fingerprint=sha256(canonical_bytes(body)),
    )


def validate_plan(
    plan: ConfigPlan,
    *,
    current_revision: str,
    current_values: Mapping[str, Any],
    source: SourceIdentity,
    role_values: Mapping[str, RoleSnapshot],
    capability_rules: Mapping[str, CapabilityRule],
    schema: ConfigSchema = DEFAULT_SCHEMA,
    pve_host_mapping: Mapping[str,str] | None = None,
) -> None:
    if current_revision != plan.base_revision:
        raise _error("CONFIG_PLAN_STALE")
    if source != plan.source:
        raise _error("CONFIG_INPUT_IDENTITY_MISMATCH")
    if (
        not role_values
        or set(capability_rules) != {CONTROLLED_CAPABILITY_KEY}
        or capability_rules.get(CONTROLLED_CAPABILITY_KEY)
        != CapabilityRule(CONTROLLED_CAPABILITY_KEY)
    ):
        raise _error("CONFIG_ROLE_SNAPSHOT_MISSING")
    normalized = _normalize_observed_values(current_values, schema=schema)
    clients = map_database_clients(normalized)
    by_role = {item.client: item for item in clients}
    snapshots = {
        role: snapshot.with_database_client(by_role[role])
        if role in by_role
        else snapshot
        for role, snapshot in role_values.items()
    }
    validate_role_database_snapshot(normalized, snapshots, schema=schema)
    body = {
        "schema_version": CONFIG_SCHEMA_VERSION,
        "environment": plan.environment,
        "source": source.to_mapping(),
        "values": dict(sorted(normalized.items())),
        **({"pve_host_mapping":normalize_pve_host_mapping(pve_host_mapping,normalized)} if pve_host_mapping is not None else {}),
        "role_values": {
            key: value.to_mapping() for key, value in sorted(snapshots.items())
        },
        "capability_rules": {
            key: value.to_mapping() for key, value in sorted(capability_rules.items())
        },
    }
    if sha256(canonical_bytes(body)) != plan.current_fingerprint:
        raise _error("CONFIG_PLAN_STALE")


@dataclass(frozen=True)
class RenderedConfiguration:
    compose_text: str
    env_text: str
    compose_json: Mapping[str, Any]
    env_fingerprint: str
    compose_fingerprint: str
    role_values: Mapping[str, RoleSnapshot] = field(default_factory=dict)

    def to_mapping(self) -> dict[str, Any]:
        return {
            "schema_version": CONFIG_SCHEMA_VERSION,
            "compose_text": self.compose_text,
            "env_fingerprint": self.env_fingerprint,
            "compose_fingerprint": self.compose_fingerprint,
            "compose": self.compose_json,
            "role_values": {
                key: value.to_mapping()
                for key, value in sorted(self.role_values.items())
            },
        }


class ComposeRenderer(Protocol):
    def render_json(
        self,
        compose_text: str,
        env: dict[str, str],
        *,
        project_directory: str | None = None,
    ) -> dict[str, Any]: ...


class SubprocessComposeRenderer:
    """Real Compose seam; tests should use a fake renderer instead."""

    def __init__(
        self,
        executable: str = "docker",
        *,
        timeout: int = 30,
        profiles: Sequence[str] = (),
        command_path: Sequence[str] = ("/usr/local/bin", "/usr/bin", "/bin"),
    ) -> None:
        self.executable = executable
        self.timeout = timeout
        self.profiles = tuple(profiles)
        self.command_path = tuple(command_path)

    def render_json(
        self,
        compose_text: str,
        env: dict[str, str],
        *,
        project_directory: str | None = None,
    ) -> dict[str, Any]:
        with tempfile.TemporaryDirectory(prefix="remoteops-compose-") as directory:
            root = Path(directory)
            if project_directory is None:
                project_root = root
            else:
                project_root = Path(project_directory)
                if not project_root.is_absolute() or not project_root.is_dir():
                    raise _error("COMPOSE_PROJECT_DIRECTORY_INVALID")
            compose_path = root / "docker-compose.yml"
            env_path = root / ".env"
            home_path = root / "home"
            docker_config_path = root / "docker-config"
            home_path.mkdir()
            docker_config_path.mkdir()
            compose_path.write_text(compose_text, encoding="utf-8", newline="\n")
            env_path.write_text(_render_env_text(env), encoding="utf-8", newline="\n")
            command = [
                self.executable,
                "compose",
                "--project-directory",
                str(project_root),
                "--env-file",
                str(env_path),
                "-f",
                str(compose_path),
            ]
            for profile in self.profiles:
                command.extend(("--profile", profile))
            command.extend(
                [
                    "config",
                    "--format",
                    "json",
                ]
            )
            process_env = {
                "PATH": os.pathsep.join(self.command_path),
                "HOME": str(home_path),
                "DOCKER_CONFIG": str(docker_config_path),
                "DOCKER_HOST": "unix:///tmp/nonexistent-test-daemon.sock",
            }
            completed = subprocess.run(
                command,
                cwd=root,
                check=False,
                capture_output=True,
                text=True,
                timeout=self.timeout,
                env=process_env,
            )
            if completed.returncode != 0:
                raise _error("COMPOSE_RENDER_FAILED")
            try:
                rendered = json.loads(completed.stdout)
            except (TypeError, ValueError) as exc:
                raise _error("COMPOSE_READBACK_INVALID") from exc
            if not isinstance(rendered, dict):
                raise _error("COMPOSE_READBACK_INVALID")
            return rendered


def _require_complete_runtime_role_facts(
    role_values: Mapping[str, RoleSnapshot] | None,
) -> None:
    """Require fixed runtime role coverage before a production render."""
    declared = set(role_values or {})
    unknown = declared - KNOWN_ROLE_NAMES
    if unknown:
        raise _error("CONFIG_ROLE_UNKNOWN")
    missing = set(RUNTIME_ROLE_NAMES) - declared
    if missing:
        raise _error("CONFIG_ROLE_SNAPSHOT_MISSING")


def _service_preflight_compose(compose_text: str, roles: Mapping[str, RoleSnapshot]) -> str:
    """Preserve the fixed SERVICE consumer key in generated target YAML.

    Only the known template's service/environment mapping shape is accepted;
    this is not a general YAML rewrite or a caller-defined override facility.
    """
    requested = {role for role, snapshot in roles.items()
                 if 'FE012_21_PREFLIGHT_MODE' in snapshot.environment}
    for role in requested:
        if role not in SERVICE_PREFLIGHT_ROLES or roles[role].environment['FE012_21_PREFLIGHT_MODE'] != 'SERVICE':
            raise _error('CONFIG_PREFLIGHT_MODE_INVALID')
    if not requested:
        return compose_text
    lines = compose_text.splitlines(keepends=True)
    result = []
    current = None
    in_services = False
    inserted = set()
    for index, line in enumerate(lines):
        if line and not line[0].isspace() and not line.startswith('#'):
            in_services = line.strip() == 'services:'
            current = None
        match = re.fullmatch(r'  ([a-z0-9-]+):\s*\n?', line) if in_services else None
        if match:
            current = match[1]
        result.append(line)
        if current in requested and re.fullmatch(r'    environment:\s*\n?', line):
            if current in inserted:
                raise _error('CONFIG_PREFLIGHT_RENDER_INVALID')
            end = index + 1
            while end < len(lines) and (lines[end].startswith('      ') or not lines[end].strip()):
                end += 1
            existing = [item for item in lines[index+1:end] if re.match(r'      FE012_21_PREFLIGHT_MODE:', item)]
            if existing:
                if len(existing) != 1 or existing[0].strip() != 'FE012_21_PREFLIGHT_MODE: SERVICE':
                    raise _error('CONFIG_PREFLIGHT_RENDER_INVALID')
            else:
                result.append('      FE012_21_PREFLIGHT_MODE: SERVICE\n')
            inserted.add(current)
    if inserted != requested:
        raise _error('CONFIG_PREFLIGHT_RENDER_INVALID')
    return ''.join(result)


_ONBOARDING_ENV = ("APP_RESOURCE_ONBOARDING_ENABLED", "APP_RESOURCE_ONBOARDING_SOCKET_PATH")
_ONBOARDING_TARGET = "/run/remote-ops-onboarding"
_COMPANY_CERTIFICATE_POLICY_KEY = "APP_COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_ENABLED"


def _onboarding_socket(values):
    enabled = str(values.get(_ONBOARDING_ENV[0], "false")).lower()
    if enabled not in {"true", "false"}:
        raise _error("CONFIG_ONBOARDING_INVALID")
    if enabled == "false":
        return None
    host = values.get("RESOURCE_ONBOARDING_SOCKET_HOST_DIRECTORY", "")
    gid = str(values.get("RESOURCE_ONBOARDING_SOCKET_GID", ""))
    # This projection only supports one dedicated directory and one fixed
    # in-container endpoint. No file mount or caller-defined Docker options.
    if (not isinstance(host, str) or not re.fullmatch(r"/[A-Za-z0-9_./-]+", host)
            or host == "/" or any(part in {".", "..", ""} for part in host[1:].split("/"))
            or values.get(_ONBOARDING_ENV[1]) != _ONBOARDING_TARGET + "/control.sock"
            or not re.fullmatch(r"[0-9]+", gid) or not 0 < int(gid) <= 4294967294):
        raise _error("CONFIG_ONBOARDING_INVALID")
    return host, gid


def _onboarding_compose(text, values):
    if _ONBOARDING_ENV[0] not in values:
        return text
    binding = _onboarding_socket(values)
    if binding is None:
        return text
    lines = text.splitlines(keepends=True)
    result, role, in_services, inserted = [], None, False, set()
    for line in lines:
        if line and not line[0].isspace() and not line.startswith("#"):
            in_services = line.strip() == "services:"
            role = None
        match = re.fullmatch(r"  ([a-z0-9-]+):\s*\n?", line) if in_services else None
        if match:
            role = match[1]
        result.append(line)
        if role == "api" and re.fullmatch(r"    environment:\s*\n?", line):
            if "env" in inserted:
                raise _error("CONFIG_ONBOARDING_INVALID")
            result.append("      APP_RESOURCE_ONBOARDING_ENABLED: ${APP_RESOURCE_ONBOARDING_ENABLED:-false}\n")
            if binding:
                result.append("      APP_RESOURCE_ONBOARDING_SOCKET_PATH: /run/remote-ops-onboarding/control.sock\n")
            inserted.add("env")
        if binding and role == "api" and re.fullmatch(r"    volumes:\s*\n?", line):
            result.extend([
                "      - type: bind\n",
                "        source: ${RESOURCE_ONBOARDING_SOCKET_HOST_DIRECTORY}\n",
                "        target: /run/remote-ops-onboarding\n",
                "        read_only: true\n",
                "        bind: {create_host_path: false}\n",
            ])
            inserted.add("volume")
        if binding and match and role == "api":
            result.append('    group_add: ["${RESOURCE_ONBOARDING_SOCKET_GID}"]\n')
            inserted.add("group")
    if inserted != ({"env", "volume", "group"} if binding else {"env"}):
        raise _error("CONFIG_ONBOARDING_INVALID")
    return "".join(result)


def _certificate_policy_compose(text, values):
    """Project the typed site certificate policy into the API only.

    The field is deliberately rendered from the normal `.env` projection and
    is never accepted from a role override or a client payload.  Historical
    revisions omit the optional key and therefore retain their exact Compose
    text.
    """

    if _COMPANY_CERTIFICATE_POLICY_KEY not in values:
        return text
    if not re.search(r"^  api:\s*$", text, re.MULTILINE):
        return text
    expected = str(values[_COMPANY_CERTIFICATE_POLICY_KEY]).strip()
    if expected not in {"true", "false"}:
        raise _error("CONFIG_CERTIFICATE_POLICY_INVALID")
    marker = f"      {_COMPANY_CERTIFICATE_POLICY_KEY}: ${{{_COMPANY_CERTIFICATE_POLICY_KEY}:-false}}"
    lines = text.splitlines(keepends=True)
    existing = [
        line.rstrip("\r\n")
        for line in lines
        if line.startswith("      " + _COMPANY_CERTIFICATE_POLICY_KEY + ":")
    ]
    if existing:
        if len(existing) != 1 or existing[0] != marker:
            raise _error("CONFIG_CERTIFICATE_POLICY_INVALID")
        return text
    result: list[str] = []
    role = None
    in_services = False
    inserted = False
    for line in lines:
        if line and not line[0].isspace() and not line.startswith("#"):
            in_services = line.strip() == "services:"
            role = None
        match = re.fullmatch(r"  ([a-z0-9-]+):\s*\n?", line) if in_services else None
        if match:
            role = match[1]
        result.append(line)
        if role == "api" and re.fullmatch(r"    environment:\s*\n?", line):
            result.append(marker + "\n")
            inserted = True
    if not inserted:
        raise _error("CONFIG_CERTIFICATE_POLICY_INVALID")
    return "".join(result)


def _onboarding_roles(roles, base, target):
    if _ONBOARDING_ENV[0] not in target:
        return dict(roles)
    binding = _onboarding_socket(target)
    previous = _onboarding_socket(base)
    result = dict(roles)
    snapshot = result.get("api")
    if snapshot is None:
        raise _error("CONFIG_ONBOARDING_INVALID")
    env = dict(snapshot.environment)
    env.pop(_ONBOARDING_ENV[0], None)
    env.pop(_ONBOARDING_ENV[1], None)
    volumes = tuple(v for v in snapshot.volumes if v.target != _ONBOARDING_TARGET)
    groups = snapshot.group_add
    if previous:
        groups = tuple(g for g in groups if g != previous[1])
    if binding:
        host, gid = binding
        env[_ONBOARDING_ENV[0]] = "true"
        env[_ONBOARDING_ENV[1]] = _ONBOARDING_TARGET + "/control.sock"
        volumes += (VolumeReference.from_value({"type": "bind", "source": host,
                    "target": _ONBOARDING_TARGET, "read_only": True}),)
        if gid not in groups:
            groups += (gid,)
    result["api"] = replace(snapshot, environment=env, volumes=volumes,
                           group_add=groups, bind_refs=tuple(
                               f"{v.source}:{v.target}:{'ro' if v.read_only else 'rw'}" for v in volumes))
    return result


def _certificate_policy_roles(roles, target, *, force: bool = False):
    if _COMPANY_CERTIFICATE_POLICY_KEY not in target:
        return dict(roles)
    result = dict(roles)
    snapshot = result.get("api")
    if snapshot is None:
        raise _error("CONFIG_CERTIFICATE_POLICY_INVALID")
    value = str(target[_COMPANY_CERTIFICATE_POLICY_KEY]).strip()
    if value not in {"true", "false"}:
        raise _error("CONFIG_CERTIFICATE_POLICY_INVALID")
    environment = dict(snapshot.environment)
    if value == "false" and _COMPANY_CERTIFICATE_POLICY_KEY not in environment and not force:
        return result
    environment[_COMPANY_CERTIFICATE_POLICY_KEY] = value
    result["api"] = replace(snapshot, environment=environment)
    return result


def _validate_certificate_policy_render(rendered, values):
    expected = values.get(_COMPANY_CERTIFICATE_POLICY_KEY)
    services = rendered.get("services", {})
    for role, service in services.items():
        env = service.get("environment") or {}
        if role != "api":
            if _COMPANY_CERTIFICATE_POLICY_KEY in env:
                raise _error("CONFIG_CERTIFICATE_POLICY_ROLE_VIOLATION")
            continue
        if expected is None:
            if _COMPANY_CERTIFICATE_POLICY_KEY in env:
                raise _error("CONFIG_CERTIFICATE_POLICY_INVALID")
            continue
        actual = decode_compose_serialized_value(str(env.get(_COMPANY_CERTIFICATE_POLICY_KEY, "")))
        if actual != str(expected).strip():
            raise _error("CONFIG_CERTIFICATE_POLICY_INVALID")


def _validate_onboarding_render(rendered, values):
    binding = _onboarding_socket(values)
    services = rendered.get("services", {})
    for role, service in services.items():
        env = service.get("environment") or {}
        mounts = service.get("volumes") or []
        socket_mounts = [v for v in mounts if isinstance(v, Mapping) and v.get("target") == _ONBOARDING_TARGET]
        if role != "api":
            if any(k in env for k in _ONBOARDING_ENV) or socket_mounts:
                raise _error("CONFIG_ONBOARDING_ROLE_VIOLATION")
            continue
        if _ONBOARDING_ENV[0] in values and str(env.get(_ONBOARDING_ENV[0], "false")).lower() != str(values[_ONBOARDING_ENV[0]]).lower():
            raise _error("CONFIG_ONBOARDING_INVALID")
        if binding:
            host, gid = binding
            if (len(socket_mounts) != 1 or socket_mounts[0].get("type") != "bind"
                    or socket_mounts[0].get("source") != host
                    or socket_mounts[0].get("read_only") is not True
                    # Compose omits the false boolean in its canonical JSON;
                    # short-syntax auto-create is emitted explicitly as true.
                    or not isinstance(socket_mounts[0].get("bind"), Mapping)
                    or socket_mounts[0]["bind"].get("create_host_path", False) is not False
                    or env.get(_ONBOARDING_ENV[1]) != _ONBOARDING_TARGET + "/control.sock"
                    or gid not in _numeric_groups(service.get("group_add", ()))):
                raise _error("CONFIG_ONBOARDING_INVALID")
        elif socket_mounts or _ONBOARDING_ENV[1] in env:
            raise _error("CONFIG_ONBOARDING_INVALID")


def _active_ldap_secrets(values):
    """Select exactly the file secrets required by the enabled transport."""
    enabled = values.get("APP_LDAP_ENABLED", "false")
    if type(enabled) is not bool and enabled not in ("true", "false"):
        raise _error("CONFIG_LDAP_INVALID")
    self_service = values.get(LDAP_SELF_SERVICE_KEY, "false")
    if type(self_service) is not bool and self_service not in ("true", "false"):
        raise _error("CONFIG_LDAP_ADMISSION_INVALID")
    if str(self_service).lower() == "true" and (
        str(enabled).lower() != "true"
        or str(values.get(HOSPITAL_ACCESS_KEY, "false")).lower() != "true"
    ):
        raise _error("CONFIG_LDAP_ADMISSION_INVALID")
    transport = values.get("APP_LDAP_TRANSPORT", LDAP_DEFAULTS["APP_LDAP_TRANSPORT"])
    if transport not in ("starttls", "plain"):
        raise _error("CONFIG_LDAP_INVALID")
    if str(enabled).lower() != "true":
        return {}
    direct = values.get("APP_LDAP_NETBIOS_DOMAIN", "")
    if direct and (
        not re.fullmatch("[a-zA-Z0-9_-]{1,15}", str(direct))
        or str(values.get("APP_LDAP_RECHECK_SECONDS")) != "0"
        or any(values.get(key) for key in (
            "APP_LDAP_QUERY_USERNAME", "APP_LDAP_QUERY_PASSWORD_FILE",
            "APP_LDAP_QUERY_PASSWORD_SOURCE_SHA256", LDAP_LEGACY_SUFFIX,
        ))
    ):
        raise _error("CONFIG_LDAP_INVALID")
    if transport == "plain":
        if values.get("APP_LDAP_CA_FILE", "") or values.get(LDAP_SOURCE_HASHES["ldap_ca"], ""):
            raise _error("CONFIG_LDAP_INVALID")
        return {} if direct else {"ldap_query_password": LDAP_SECRET_TARGETS["ldap_query_password"]}
    if direct:
        return {"ldap_ca": LDAP_SECRET_TARGETS["ldap_ca"]}
    return LDAP_SECRET_TARGETS


def project_ldap_login_config(version_record, values, roles):
    """Translate an imported snapshot to the login contract of the verified target."""
    if version_record.get("ldap_login_lookup") != LDAP_DIRECTORY_LOOKUP:
        return values, roles
    values = {key: value for key, value in values.items() if key != LDAP_LEGACY_SUFFIX}
    api = roles.get("api")
    if api and LDAP_LEGACY_SUFFIX in api.environment:
        environment = {key: value for key, value in api.environment.items() if key != LDAP_LEGACY_SUFFIX}
        roles = {**roles, "api": replace(api, environment=environment)}
    return values, roles


def validate_ldap_lookup_contract(values, *, directory_attributes):
    if directory_attributes:
        if LDAP_LEGACY_SUFFIX in values:
            raise _error("CONFIG_LDAP_SUFFIX_OBSOLETE")
    elif str(values.get("APP_LDAP_ENABLED", "false")).lower() == "true" and not values.get(LDAP_LEGACY_SUFFIX):
        raise _error("CONFIG_LDAP_INVALID")


def validate_ldap_configuration(values, *, check_files=False):
    """Optional, default-OFF extension; no directory/network calls."""
    required_secrets = _active_ldap_secrets(values)
    if str(values.get("APP_LDAP_ENABLED", "false")).lower() != "true":
        return
    selected = {
        **LDAP_DEFAULTS,
        **{k: str(v) for k, v in values.items() if k in LDAP_DEFAULTS},
    }
    dns = r"(?=.{1,253}\Z)[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?"
    try:
        if not re.fullmatch(dns, selected["APP_LDAP_HOST"]) or (
            LDAP_LEGACY_SUFFIX in values and not re.fullmatch(dns, selected[LDAP_LEGACY_SUFFIX])
        ):
            raise ValueError()
        if (
            str(uuid.UUID(selected["APP_LDAP_DIRECTORY_ID"]))
            != selected["APP_LDAP_DIRECTORY_ID"]
        ):
            raise ValueError()
        direct = bool(selected["APP_LDAP_NETBIOS_DOMAIN"])
        for key in ("APP_LDAP_BASE_DN",) if direct else ("APP_LDAP_BASE_DN", "APP_LDAP_QUERY_USERNAME"):
            if not selected[key].strip() or any(c in selected[key] for c in "\x00\r\n"):
                raise ValueError()
        for key, lower, upper in [
            ("APP_LDAP_PORT", 1, 65535),
            ("APP_LDAP_CONNECT_TIMEOUT_SECONDS", 1, 30),
            ("APP_LDAP_RECEIVE_TIMEOUT_SECONDS", 1, 30),
            ("APP_LDAP_REQUEST_TIMEOUT_SECONDS", 1, 20),
            ("APP_LDAP_RECHECK_SECONDS", 0, 0) if direct else ("APP_LDAP_RECHECK_SECONDS", 30, 900),
            ("APP_LDAP_LOGIN_MAX_ATTEMPTS", 1, 20),
            ("APP_LDAP_LOGIN_LOCK_SECONDS", 60, 3600),
        ]:
            if not lower <= int(selected[key]) <= upper:
                raise ValueError()
        if values.get("APP_LOCAL_PASSWORD_ENABLED", "true") != "true":
            raise ValueError()
        for name, (key, target) in required_secrets.items():
            if not re.fullmatch("[0-9a-f]{64}", selected[LDAP_SOURCE_HASHES[name]]):
                raise ValueError()
            path = Path(selected[key])
            if not path.is_absolute() or any(c in selected[key] for c in "\x00\r\n"):
                raise ValueError()
            if check_files:
                raw = read_runtime_secret(
                    path, logical_name=name, role="api", target=target
                )
                if sha256(raw) != selected[LDAP_SOURCE_HASHES[name]]:
                    raise ValueError()
                if name == "ldap_ca":
                    validate_runtime_ca_bundle(raw)
                elif not raw or len(raw) > 4096:
                    raise ValueError()
                else:
                    raw.decode(
                        "utf-8"
                    )  # No trimming, substitution, or newline insertion.
    except (OSError, ValueError, UnicodeError, ReleaseError):
        raise _error("CONFIG_LDAP_INVALID") from None


def _ldap_environment(values):
    required_secrets = _active_ldap_secrets(values)
    if str(values.get("APP_LDAP_ENABLED", "false")).lower() != "true":
        return {"APP_LDAP_ENABLED": "false"} if "APP_LDAP_ENABLED" in values else {}
    result = {
        **LDAP_DEFAULTS,
        **{k: str(v) for k, v in values.items() if k in LDAP_DEFAULTS},
    }
    for key in LDAP_SOURCE_HASHES.values():
        result.pop(
            key, None
        )  # Private host-side provenance, never a container environment value.
    # Preserve the environment projection of revisions predating the setting.
    if "APP_LDAP_TRANSPORT" not in values:
        result.pop("APP_LDAP_TRANSPORT")
    if LDAP_SELF_SERVICE_KEY not in values:
        result.pop(LDAP_SELF_SERVICE_KEY)
    if LDAP_LEGACY_SUFFIX not in values:
        result.pop(LDAP_LEGACY_SUFFIX)
    if values.get("APP_LDAP_NETBIOS_DOMAIN"):
        result.pop("APP_LDAP_QUERY_USERNAME")
    else:
        result.pop("APP_LDAP_NETBIOS_DOMAIN")
    for name, (key, target) in LDAP_SECRET_TARGETS.items():
        if name in required_secrets:
            result[key] = target
        else:
            result.pop(key, None)
    result["APP_LDAP_ENABLED"] = "true"
    return result


def bind_ldap_source_fingerprints(values):
    """Bind only a newly imported private snapshot; never mutate stored revisions."""
    result = dict(values)
    try:
        for name, (key, target) in _active_ldap_secrets(values).items():
            raw = read_runtime_secret(
                Path(values[key]), logical_name=name, role="api", target=target
            )
            fingerprint = sha256(raw)
            field = LDAP_SOURCE_HASHES[name]
            if values.get(field) not in (None, "", fingerprint):
                raise ValueError()
            result[field] = fingerprint
    except (OSError, ValueError, KeyError, ReleaseError):
        raise _error("CONFIG_LDAP_INVALID") from None
    return result


def _ldap_worker_environment(values):
    # The copied directory identity and interval remain dormant when LDAP is off.
    policy = {}
    for key in sorted(LDAP_WORKER_POLICY_KEYS):
        value = values.get(key)
        policy[key] = LDAP_DEFAULTS[key] if value is None or value == "" else str(value)
    policy["APP_LDAP_ENABLED"] = policy["APP_LDAP_ENABLED"].lower()
    return policy


def _ldap_worker_policy_expression(key):
    return "${" + key + ":-" + LDAP_DEFAULTS[key] + "}"


def _inject_historical_ldap_worker_projection(text):
    role_start = "  revoke-worker:\n"
    before, marker, worker = text.partition(role_start)
    environment = "    environment:\n"
    body, env, rest = worker.partition(environment)
    if not marker or not env or re.search(r"(?m)^  [a-z0-9-]+:", body):
        raise _error("CONFIG_LDAP_REVOKE_COMPAT_MATERIAL_INVALID")
    policy = "".join(
        "      " + key + ": " + _ldap_worker_policy_expression(key) + "\n"
        for key in sorted(LDAP_WORKER_POLICY_KEYS)
    )
    return before + marker + body + env + policy + rest


def _ldap_worker_template_policy(text):
    """Historical templates may omit the full worker-only admission policy."""
    role = re.search(r"(?ms)^  revoke-worker:[ \t]*\n(.*?)(?=^\S|^  [a-z0-9-]+:|\Z)", text)
    if role is None:
        return False
    declarations = re.findall(r"(?m)^      (APP_LDAP_[A-Z0-9_]+):[^\S\n]*(.*)$", role.group(1))
    if not declarations:
        return False
    expected = {key: _ldap_worker_policy_expression(key) for key in LDAP_WORKER_POLICY_KEYS}
    if len(declarations) != len(expected) or dict(declarations) != expected:
        raise _error("CONFIG_LDAP_INVALID")
    return True


def _ldap_roles(roles, values, *, worker_policy=None):
    result = dict(roles)
    required_secrets = _active_ldap_secrets(values)
    for role, snapshot in roles.items():
        if role != "api":
            ldap_keys = {key for key in snapshot.environment if key.startswith("APP_LDAP_")}
            if set(snapshot.allowed_secrets) & set(LDAP_SECRET_TARGETS) or any(
                ref.compose_name in LDAP_SECRET_TARGETS for ref in snapshot.secret_refs
            ):
                raise _error("SECRET_ROLE_VIOLATION")
            if role == "revoke-worker":
                if ldap_keys and ldap_keys != LDAP_WORKER_POLICY_KEYS:
                    raise _error("SECRET_ROLE_VIOLATION")
                enabled = bool(ldap_keys) if worker_policy is None else worker_policy
                environment = {key: value for key, value in snapshot.environment.items()
                               if key not in LDAP_WORKER_POLICY_KEYS}
                if enabled:
                    environment.update(_ldap_worker_environment(values))
                result[role] = replace(snapshot, environment=environment)
            elif ldap_keys:
                raise _error("SECRET_ROLE_VIOLATION")
            continue
        environment = {
            k: v for k, v in snapshot.environment.items() if k not in LDAP_DEFAULTS
        }
        environment.update(_ldap_environment(values))
        refs = tuple(
            r for r in snapshot.secret_refs if r.compose_name not in LDAP_SECRET_TARGETS
        )
        allowed = tuple(
            r for r in snapshot.allowed_secrets if r not in LDAP_SECRET_TARGETS
        )
        refs += tuple(SecretReference.from_value("api", name) for name in required_secrets)
        allowed += tuple(required_secrets)
        result[role] = replace(
            snapshot, environment=environment, secret_refs=refs, allowed_secrets=allowed
        )
    return result


def _ldap_compose(text, values, *, worker_policy=None):
    if values.get("APP_LDAP_NETBIOS_DOMAIN") and LDAP_DIRECT_BIND_MARKER not in text.splitlines():
        raise _error("CONFIG_LDAP_DIRECT_BIND_UNSUPPORTED")
    validate_ldap_lookup_contract(
        values, directory_attributes=LDAP_DIRECTORY_LOOKUP_MARKER in text.splitlines()
    )
    if worker_policy is None:
        worker_policy = _ldap_worker_template_policy(text)
    required_secrets = _active_ldap_secrets(values)
    result = []
    in_services = False
    role = None
    added = set()
    self_service_declared = False
    for line in text.splitlines(keepends=True):
        if line and not line[0].isspace() and not line.startswith("#"):
            in_services = line.strip() == "services:"
            role = None
        match = re.fullmatch(r"  ([a-z0-9-]+):\s*\n?", line) if in_services else None
        if match:
            role = match[1]
        ldap_env = re.match(r"      (APP_LDAP_[A-Z0-9_]+):", line)
        if ldap_env:
            if role == "revoke-worker" and worker_policy and ldap_env[1] in LDAP_WORKER_POLICY_KEYS:
                result.append(line)
                continue
            if role != "api" or ldap_env[1] not in LDAP_DEFAULTS:
                raise _error("CONFIG_LDAP_INVALID")
            key = ldap_env[1]
            if key == LDAP_SELF_SERVICE_KEY:
                self_service_declared = line.strip() == (
                    key + ": ${" + key + ":-" + LDAP_DEFAULTS[key] + "}"
                )
            continue
        if re.match(r"  ldap_(?:ca|query_password):", line):
            continue
        if role == "api" and re.fullmatch(
            r"      - ldap_(?:ca|query_password)\s*\n?", line
        ):
            continue
        result.append(line)
        if role == "api" and line.strip() == "environment:":
            if "env" in added:
                raise _error("CONFIG_LDAP_INVALID")
            for key, value in _ldap_environment(values).items():
                expression = (
                    json.dumps(value)
                    if key in {x[0] for x in LDAP_SECRET_TARGETS.values()}
                    else "${" + key + ":-" + LDAP_DEFAULTS[key] + "}"
                )
                result.append("      " + key + ": " + expression + "\n")
            added.add("env")
        if role == "api" and line.strip() == "secrets:" and required_secrets:
            result.extend("      - " + name + "\n" for name in required_secrets)
            added.add("refs")
        if not in_services and line.strip() == "secrets:" and required_secrets:
            for name, (key, _target) in required_secrets.items():
                result.append(
                    "  " + name + ': {file: "${' + key + ":?set " + key + '}"}\n'
                )
            added.add("defs")
    if re.search(r"^  api:\s*$", text, re.MULTILINE) and added != (
        {"env", "refs", "defs"} if required_secrets else {"env"}
    ):
        raise _error("CONFIG_LDAP_INVALID")
    if (
        str(values.get(LDAP_SELF_SERVICE_KEY, "false")).lower() == "true"
        and not self_service_declared
    ):
        raise _error("CONFIG_LDAP_ADMISSION_MATERIAL_UNSUPPORTED")
    return "".join(result)


def _validate_ldap_render(rendered, values, *, worker_policy=False):
    required_secrets = _active_ldap_secrets(values)
    services = rendered.get("services", {})
    if worker_policy and "revoke-worker" not in services:
        raise _error("CONFIG_LDAP_INVALID")
    definitions = rendered.get("secrets", {})
    if set(definitions) & set(LDAP_SECRET_TARGETS) != set(required_secrets):
        raise _error("CONFIG_LDAP_INVALID")
    for role, service in services.items():
        actual = {
            k: str(v)
            for k, v in service.get("environment", {}).items()
            if k.startswith("APP_LDAP_")
        }
        refs = {
            name: target
            for name, target in _iter_secret_specs(service.get("secrets", []))
            if name in LDAP_SECRET_TARGETS
        }
        if role != "api":
            expected = (
                _ldap_worker_environment(values) if role == "revoke-worker" and worker_policy else {}
            )
            if refs or set(actual) - set(expected):
                raise _error("SECRET_ROLE_VIOLATION")
            if actual != expected:
                raise _error("CONFIG_LDAP_INVALID")
            continue
        if actual != _ldap_environment(values) or set(refs) != set(required_secrets):
            raise _error("CONFIG_LDAP_INVALID")
        for name, target in refs.items():
            actual_target = target or name
            if not actual_target.startswith("/"):
                actual_target = "/run/secrets/" + actual_target
            key, wanted = LDAP_SECRET_TARGETS[name]
            if (
                actual_target != wanted
                or definitions[name]["file"] != values[key]
            ):
                raise _error("CONFIG_LDAP_INVALID")


def _shared_https_flag_roles(roles, rendered, compose_text, values, *, flag, role_keys, error):
    value = values.get(flag, "false")
    if value not in {"false", "true"}:
        raise _error(error)
    declared = "${" + flag + ":-false}" in compose_text
    if value == "true" and (not declared or values.get("BROWSER_TRANSPORT_MODE") != "https"):
        raise _error(error)
    services = rendered.get("services", {})
    if declared and not role_keys.keys() <= services.keys():
        raise _error(error)
    result = dict(roles)
    all_role_keys = set(role_keys.values())
    for role, service in services.items():
        key = role_keys.get(role)
        expected = {key: value} if declared and key else {}
        actual = {name: val for name, val in (service.get("environment") or {}).items()
                  if name in all_role_keys}
        if actual != expected:
            raise _error(error)
        if role in result:
            snapshot = result[role]
            environment = {name: val for name, val in snapshot.environment.items()
                           if name not in all_role_keys}
            result[role] = replace(snapshot, environment={**environment, **expected})
    return result


def _collaboration_roles(roles, rendered, compose_text, values):
    return _shared_https_flag_roles(
        roles, rendered, compose_text, values, flag=COLLABORATION_ENABLED_KEY,
        role_keys=COLLABORATION_ROLE_KEYS, error="CONFIG_COLLABORATION_INVALID",
    )


def _hospital_access_roles(roles, rendered, compose_text, values):
    return _shared_https_flag_roles(
        roles, rendered, compose_text, values, flag=HOSPITAL_ACCESS_KEY,
        role_keys=HOSPITAL_ACCESS_ROLE_KEYS, error="CONFIG_HOSPITAL_ACCESS_INVALID",
    )


def _collaboration_file_roles(roles, rendered, compose_text, values):
    declared = "${" + COLLABORATION_FILES_KEY + ":-false}" in compose_text
    image = values.get(GUACD_IMAGE_KEY, STOCK_GUACD_IMAGE)
    enabled = values.get(COLLABORATION_FILES_KEY, "false")
    api_image = values.get("API_IMAGE", "")
    tag = api_image.removeprefix("remote-ops/api:")
    if enabled not in {"true", "false"} or (
        enabled == "true" and (
            not declared or tag == api_image or not tag
            or image != f"remote-ops/guacd:{tag}"
        )
    ) or (enabled == "false" and image != STOCK_GUACD_IMAGE):
        raise _error("CONFIG_COLLABORATION_FILES_INVALID")
    services = rendered.get("services", {})
    if declared:
        if not COLLABORATION_FILES_ROLES <= services.keys():
            raise _error("CONFIG_COLLABORATION_FILES_INVALID")
        if services.get("guacd", {}).get("image") != image:
            raise _error("CONFIG_COLLABORATION_FILES_INVALID")
    result = dict(roles)
    for role, service in services.items():
        expected = enabled if declared and role in COLLABORATION_FILES_ROLES else None
        actual = (service.get("environment") or {}).get(COLLABORATION_FILES_ROLE_KEY)
        if actual != expected:
            raise _error("CONFIG_COLLABORATION_FILES_INVALID")
        if role in result and role in COLLABORATION_FILES_ROLES:
            snapshot = result[role]
            environment = dict(snapshot.environment)
            environment.pop(COLLABORATION_FILES_ROLE_KEY, None)
            if expected is not None:
                environment[COLLABORATION_FILES_ROLE_KEY] = expected
            result[role] = replace(snapshot, environment=environment)
    return result


def build_compose_render(
    compose_text: str,
    values: Mapping[str, Any],
    *,
    renderer: ComposeRenderer,
    schema: ConfigSchema = DEFAULT_SCHEMA,
    source: SourceIdentity | None = None,
    environment: str = "",
    config_revision: str | None = None,
    capability_resolver: CapabilityResolver | None = None,
    role_values: Mapping[str, RoleSnapshot] | None = None,
    role_expectations: Mapping[str, RoleSnapshot] | None = None,
) -> RenderedConfiguration:
    mapping_values = values.values if isinstance(values,(ConfigRevision,ConfigDraft)) else values
    validate_ldap_configuration(mapping_values, check_files=True)
    render_source = source
    if render_source is None and isinstance(values, (ConfigRevision, ConfigDraft)):
        render_source = values.source
    if _ldap_revoke_compat_source(render_source) and LDAP_REVOKE_POLICY_FIELD in mapping_values:
        if mapping_values[LDAP_REVOKE_POLICY_FIELD] != LDAP_DEFAULTS[LDAP_REVOKE_POLICY_FIELD]:
            raise _error("CONFIG_LDAP_REVOKE_COMPAT_SCOPE_INVALID")
        _verify_ldap_revoke_compat_material(render_source, compose_text)
        compose_text = _inject_historical_ldap_worker_projection(compose_text)
    mapping = normalize_pve_host_mapping(getattr(values,"pve_host_mapping",None),mapping_values)
    render_role_values = role_expectations or role_values
    if render_role_values is None and isinstance(values, (ConfigRevision, ConfigDraft)):
        render_role_values = values.role_values
    if schema is not None:
        _require_complete_runtime_role_facts(render_role_values)
    compose_text = _pve_mapping_compose(compose_text,mapping)
    from .c2_config import project_compose, role_environment, validate_render
    compose_text = project_compose(compose_text, mapping_values)
    compose_text = _onboarding_compose(compose_text, mapping_values)
    compose_text = _certificate_policy_compose(compose_text, mapping_values)
    ldap_worker_policy = _ldap_worker_template_policy(compose_text)
    compose_text = _ldap_compose(compose_text, mapping_values, worker_policy=ldap_worker_policy)
    policy_rendered = _COMPANY_CERTIFICATE_POLICY_KEY in mapping_values and re.search(
        r"^  api:\s*$", compose_text, re.MULTILINE
    ) is not None
    compose_text = _service_preflight_compose(compose_text, render_role_values or {})
    env_text = render_env(
        values,
        schema=schema,
        source=render_source,
        environment=environment,
        config_revision=config_revision,
        capability_resolver=capability_resolver,
        role_values=render_role_values,
    )
    rendered = renderer.render_json(
        compose_text,
        parse_env(env_text, schema=schema),
        project_directory=render_source.version_root if render_source is not None else None,
    )
    validate_pve_host_projection(rendered,mapping)
    validate_render(rendered, mapping_values)
    _validate_onboarding_render(rendered, mapping_values)
    _validate_ldap_render(rendered, mapping_values, worker_policy=ldap_worker_policy)
    if policy_rendered:
        _validate_certificate_policy_render(rendered, mapping_values)
    render_role_values = {role: replace(snapshot,environment=role_environment(role,snapshot.environment,mapping_values))
                         for role,snapshot in (render_role_values or {}).items()}
    if policy_rendered:
        render_role_values = _certificate_policy_roles(render_role_values, mapping_values, force=True)
    render_role_values = _ldap_roles(render_role_values, mapping_values, worker_policy=ldap_worker_policy)
    env_values = parse_env(env_text, schema=schema)
    render_role_values = _collaboration_roles(render_role_values, rendered, compose_text, env_values)
    render_role_values = _hospital_access_roles(render_role_values, rendered, compose_text, env_values)
    render_role_values = _collaboration_file_roles(
        render_role_values, rendered, compose_text, env_values
    )
    validate_secret_role_isolation(rendered)
    _validate_role_render_projection(
        rendered,
        render_role_values or {},
        project_directory=render_source.version_root if render_source is not None else None,
        env_values=env_values,
    )
    return RenderedConfiguration(
        compose_text=compose_text,
        env_text=env_text,
        compose_json=rendered,
        env_fingerprint=sha256(env_text.encode("utf-8")),
        compose_fingerprint=sha256(canonical_bytes(rendered)),
        role_values=dict(render_role_values or {}),
    )


def _parse_env_value(raw: str) -> str:
    value = raw.strip()
    if not value:
        return ""
    if value.startswith("'"):
        if len(value) < 2 or not value.endswith("'"):
            raise _error("ENV_INVALID_SYNTAX")
        return value[1:-1].replace("\\'", "'").replace("\\\\", "\\")
    if value.startswith('"'):
        if len(value) < 2 or not value.endswith('"'):
            raise _error("ENV_INVALID_SYNTAX")
        body = value[1:-1]
        result: list[str] = []
        escaped = False
        for char in body:
            if escaped:
                result.append({"n": "\n", "r": "\r", "t": "\t"}.get(char, char))
                escaped = False
            elif char == "\\":
                escaped = True
            else:
                result.append(char)
        if escaped:
            raise _error("ENV_INVALID_SYNTAX")
        return "".join(result)
    comment = re.search(r"\s+#", value)
    return value[: comment.start()].rstrip() if comment else value


def parse_env(
    text_or_path: str | Path,
    *,
    schema: ConfigSchema | None = DEFAULT_SCHEMA,
    allow_unknown: bool = False,
) -> dict[str, str]:
    if isinstance(text_or_path, Path):
        text = text_or_path.read_text(encoding="utf-8")
    else:
        text = text_or_path
    values: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=\s?(.*)$", line)
        if not match:
            raise _error("ENV_INVALID_SYNTAX")
        name, raw = match.groups()
        if name in values:
            raise _error("ENV_DUPLICATE_KEY")
        if schema is not None and schema.field(name) is None and not allow_unknown:
            raise _error("CONFIG_UNKNOWN_KEY")
        values[name] = _parse_env_value(raw)
    if schema is not None:
        values = schema.normalize(values, allow_unknown=allow_unknown)
    return values


def _quote_env(value: Any) -> str:
    text = str(value)
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def validate_runtime_ca_bundle(data: bytes) -> None:
    """Validate only CERTIFICATE blocks; no file access or network probe."""
    blocks = re.findall(
        rb'-----BEGIN CERTIFICATE-----\s+[A-Za-z0-9+/=\r\n]+-----END CERTIFICATE-----', data
    )
    if not blocks or re.sub(
        rb'-----BEGIN CERTIFICATE-----\s+[A-Za-z0-9+/=\r\n]+-----END CERTIFICATE-----', b'', data
    ).strip():
        raise _error('RUNTIME_CA_BUNDLE_INVALID')
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=data.decode('ascii'))
    except (ssl.SSLError, UnicodeError, ValueError):
        raise _error('RUNTIME_CA_BUNDLE_INVALID') from None


def read_runtime_secret(path: Path, *, logical_name: str, role: str, target: str,
                        expected_identity: dict[str, int] | None = None) -> bytes:
    """One fixed CA use may be public; every other reference stays private."""
    from .application import _trusted_file
    is_ca = logical_name == 'proxmox_ca_bundle.crt'
    if is_ca and (role not in {'api', 'proxmox-refresh-worker', 'revoke-worker'}
                  or target != '/run/secrets/proxmox_ca_bundle.crt'):
        raise _error('RUNTIME_CA_CONTEXT_INVALID')
    path = _trusted_file(Path(path), code='RUNTIME_SECRET_FILE_INVALID')
    if not is_ca:
        return read_ordinary(path, private=True, expected_identity=expected_identity)
    metadata = path.lstat()
    if os.name == 'posix' and (
        metadata.st_uid != 0 or metadata.st_nlink != 1
        or metadata.st_mode & (0o022 | 0o111) or not metadata.st_mode & 0o400
    ):
        raise _error('RUNTIME_CA_PERMISSIONS_INVALID')
    data = read_ordinary(path, expected_identity=expected_identity)
    validate_runtime_ca_bundle(data)
    return data


def validate_rendered_runtime_secrets(rendered: Mapping[str, Any]) -> None:
    """Supply real logical role/target context at every rendered consumer."""
    definitions = rendered.get('secrets', {})
    used = set()
    for role, service in rendered.get('services', {}).items():
        for name, target in _iter_secret_specs(service.get('secrets', [])):
            if name not in definitions or not isinstance(definitions[name], Mapping):
                raise _error('RUNTIME_SECRET_REFERENCE_INVALID')
            location = target or name
            if not location.startswith('/'):
                location = '/run/secrets/' + location
            read_runtime_secret(Path(definitions[name]['file']), logical_name=name,
                                role=role, target=location)
            used.add(name)
    for name, definition in definitions.items():
        if name in used:
            continue
        if name == 'proxmox_ca_bundle.crt':
            raise _error('RUNTIME_CA_CONTEXT_INVALID')
        read_runtime_secret(Path(definition['file']), logical_name=name, role='', target='')


def effective_container_commands(
    service: Mapping[str, Any], image_config: Mapping[str, Any]
) -> tuple[list[str] | None, list[str] | None]:
    """Joint command contract for Compose 2.40.3 / daemon 29.1.3.

    Consume normalized arrays only. Keep null and empty values distinct;
    declaring an entrypoint suppresses image CMD only when it is nonempty.
    """
    if not isinstance(service, Mapping) or not isinstance(image_config, Mapping):
        raise _error("ROLE_COMMAND_TYPE_INVALID")

    def vector(value: Any) -> list[str] | None:
        if value is None:
            return None
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            raise _error("ROLE_COMMAND_TYPE_INVALID")
        return list(value)

    image_entrypoint = vector(image_config.get("Entrypoint"))
    image_command = vector(image_config.get("Cmd"))
    declared_entrypoint = vector(service.get("entrypoint"))
    declared_command = vector(service.get("command"))
    entrypoint = image_entrypoint if declared_entrypoint is None else declared_entrypoint
    command = (
        declared_command
        if declared_entrypoint
        else declared_command if declared_command else image_command
    )
    program = entrypoint if entrypoint else command
    if not program or not program[0]:
        raise _error("ROLE_COMMAND_EMPTY")
    return entrypoint, command


def decode_compose_serialized_value(value: str) -> str:
    """Decode Compose config's ``$$`` literal-dollar serialization."""
    return value.replace("$$", "$")


def render_env(
    values: Mapping[str, Any] | ConfigRevision | ConfigDraft,
    *,
    schema: ConfigSchema | None = DEFAULT_SCHEMA,
    source: SourceIdentity | None = None,
    environment: str = "",
    config_revision: str | None = None,
    capability_resolver: CapabilityResolver | None = None,
    capability_rules: Mapping[str, CapabilityRule] | None = None,
    role_values: Mapping[str, RoleSnapshot] | None = None,
) -> str:
    if isinstance(values, (ConfigRevision, ConfigDraft)):
        if capability_rules is None:
            capability_rules = values.capability_rules
        if role_values is None:
            role_values = values.role_values
        if source is None:
            source = values.source
        if not environment:
            environment = values.environment
        if config_revision is None and isinstance(values, ConfigRevision):
            config_revision = values.revision
        values = values.values
    if CONTROLLED_CAPABILITY_KEY in values:
        raise _error("CONTROL_FIELD_STATIC_VALUE_FORBIDDEN")
    normalized = (
        schema.normalize(values)
        if schema is not None
        else {str(k): str(v) for k, v in values.items()}
    )
    if schema is not None and CONTROLLED_CAPABILITY_KEY in schema.fields:
        rule = (capability_rules or {}).get(CONTROLLED_CAPABILITY_KEY)
        if rule != CapabilityRule(CONTROLLED_CAPABILITY_KEY):
            raise _error("CAPABILITY_RULE_REQUIRED")
        if role_values:
            validate_role_database_snapshot(normalized, role_values, schema=schema)
        if source is None or not environment:
            raise _error("CAPABILITY_RESOLVER_REQUIRED")
        if capability_resolver is None or not isinstance(
            capability_resolver, CapabilityResolver
        ):
            raise _error("CAPABILITY_RESOLVER_REQUIRED")
        observation = capability_resolver.resolve(
            environment=environment,
            version_root=source.version_root,
            source_commit=source.source_commit,
            config_revision=config_revision,
        )
        if (
            not isinstance(observation, CapabilityObservation)
            or observation.key != CONTROLLED_CAPABILITY_KEY
            or observation.resolver != "inherit_active"
            or not observation.validated
            or observation.source_commit != source.source_commit
        ):
            raise _error("CAPABILITY_OBSERVATION_UNVALIDATED")
        if (
            config_revision is not None
            and observation.config_revision != config_revision
        ):
            raise _error("CAPABILITY_OBSERVATION_STALE")
        normalized[CONTROLLED_CAPABILITY_KEY] = "true" if observation.value else "false"
    return _render_env_text(normalized)


def _render_env_text(values: Mapping[str, Any]) -> str:
    lines: list[str] = []
    for name in sorted(values):
        value = values[name]
        bare_control = name == CONTROLLED_CAPABILITY_KEY and str(value) in {
            "true",
            "false",
        }
        encoded = str(value) if bare_control else _quote_env(value)
        lines.append(f"{name}={encoded}\n")
    return "".join(lines)


@dataclass(frozen=True)
class CurrentConfigState:
    environment: str
    revision: str
    config_digest: str
    pointer_digest: str

    def as_mapping(self) -> dict[str, str]:
        return {
            "environment": self.environment,
            "revision": self.revision,
            "config_digest": self.config_digest,
            "pointer_digest": self.pointer_digest,
        }


class RevisionStore(Protocol):
    """Small seam consumed by operation finalization and status."""

    def current(self) -> CurrentConfigState | None: ...

    def read_current(self) -> CurrentConfigState | None: ...

    def publish(
        self, *, base_revision: str, revision: ConfigRevision
    ) -> CurrentConfigState: ...

    def read_revision(self, revision: str) -> ConfigRevision: ...


class CurrentConfigStore:
    """Immutable revisions plus one CAS current pointer.

    ``active-deployment.json`` is read and written only by its own explicit
    method.  Publishing current-config never changes the historical active
    selection field, so operations can observe base/target/third revisions
    during finalization without rewriting deployment history.
    """

    def __init__(
        self,
        root: Path,
        *,
        environment: str,
        reader: Any | None = None,
        writer: Any | None = None,
        expected_uid: int | None = 0,
    ) -> None:
        self.root = Path(root)
        self.environment = environment
        self.expected_uid = expected_uid
        # Production defaults are the shared secure primitives.  Tests may
        # inject a reader/writer to model Windows where directory durability
        # is unavailable; that seam never changes the production default.
        self._reader = reader or read_ordinary
        self._writer = writer or atomic_write
        self.revisions = self.root / REVISION_DIRECTORY
        self.pointer_path = self.root / CURRENT_CONFIG_FILE
        self.active_selection_path = self.root / ACTIVE_SELECTION_FILE

    def _revision_path(self, revision: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,96}", revision):
            raise _error("CONFIG_REVISION_INVALID")
        return self.revisions / f"{revision}.json"

    def read_current(self) -> CurrentConfigState | None:
        from .legacy import assert_registration_ready
        assert_registration_ready(self.root)
        if not self.pointer_path.exists():
            return None
        raw = self._reader(
            self.pointer_path, expected_uid=self.expected_uid, private=True
        )
        try:
            pointer = json.loads(raw)
        except (UnicodeError, ValueError) as exc:
            raise _error("CURRENT_CONFIG_INVALID") from exc
        if not isinstance(pointer, Mapping):
            raise _error("CURRENT_CONFIG_INVALID")
        if pointer.get("schema_version") != CONFIG_SCHEMA_VERSION:
            raise _error("CURRENT_CONFIG_INVALID")
        if pointer.get("environment") != self.environment:
            raise _error("CURRENT_CONFIG_IDENTITY_MISMATCH")
        revision = pointer.get("revision")
        digest = pointer.get("config_digest")
        if not isinstance(revision, str) or not isinstance(digest, str):
            raise _error("CURRENT_CONFIG_INVALID")
        return CurrentConfigState(
            environment=self.environment,
            revision=revision,
            config_digest=digest,
            pointer_digest=sha256(raw),
        )

    def current(self) -> CurrentConfigState | None:
        """Compatibility name used by the operation status seam."""
        return self.read_current()

    def read_revision(self, revision: str) -> ConfigRevision:
        from .legacy import assert_registration_ready
        assert_registration_ready(self.root)
        path = self._revision_path(revision)
        raw = self._reader(path, expected_uid=self.expected_uid, private=True)
        try:
            data = json.loads(raw)
            result = ConfigRevision.from_mapping(data)
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise _error("CONFIG_REVISION_INVALID") from exc
        if (
            data.get("schema_version") != CONFIG_SCHEMA_VERSION
            or result.config_digest != data.get("config_digest")
            or result.environment != self.environment
        ):
            raise _error("CONFIG_REVISION_INVALID")
        return result

    def read_active_selection(self) -> dict[str, Any] | None:
        from .legacy import assert_registration_ready
        assert_registration_ready(self.root)
        if not self.active_selection_path.exists():
            return None
        raw = self._reader(
            self.active_selection_path, expected_uid=self.expected_uid, private=True
        )
        try:
            value = json.loads(raw)
        except (UnicodeError, ValueError) as exc:
            raise _error("ACTIVE_SELECTION_INVALID") from exc
        if not isinstance(value, dict):
            raise _error("ACTIVE_SELECTION_INVALID")
        return value

    def readback(
        self,
        *,
        base_revision: str,
        target_revision: str,
        third_revision: str | None = None,
    ) -> dict[str, Any]:
        """Read the CAS pointer and named immutable revisions without writes."""
        names = [base_revision, target_revision]
        if third_revision is not None:
            names.append(third_revision)
        revisions: dict[str, ConfigRevision] = {}
        for name in dict.fromkeys(names):
            revisions[name] = self.read_revision(name)
        return {
            "current": self.read_current(),
            "active_selection": self.read_active_selection(),
            "revisions": revisions,
        }

    def write_active_selection(self, value: Mapping[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        payload = canonical_bytes(dict(value))
        self._writer(self.active_selection_path, payload, mode=0o600)

    def active_selection_proof(self) -> dict[str, Any]:
        path = self.active_selection_path
        if not os.path.lexists(path):
            return {'raw_hex': None, 'sha256': None, 'identity': None}
        identity = file_identity(path.lstat())
        raw = self._reader(path, expected_uid=self.expected_uid, private=True,
                           expected_identity=identity)
        if not isinstance(json.loads(raw), dict):
            raise _error('ACTIVE_SELECTION_INVALID')
        return {'raw_hex': raw.hex(), 'sha256': sha256(raw), 'identity': identity}

    def compare_and_write_active_selection(self, value, expected) -> None:
        if self.active_selection_proof() != expected:
            raise _error('ACTIVE_SELECTION_CHANGED')
        raw = bytes.fromhex(expected['raw_hex']) if expected['raw_hex'] is not None else None
        self._writer(self.active_selection_path, canonical_bytes(dict(value)), mode=0o600,
                     expected=raw, replace=raw is not None)

    def bootstrap(self, revision: ConfigRevision) -> CurrentConfigState:
        if revision.environment != self.environment:
            raise _error("CURRENT_CONFIG_IDENTITY_MISMATCH")
        self.root.mkdir(parents=True, exist_ok=True)
        self.revisions.mkdir(parents=True, exist_ok=True)
        self._write_immutable_revision(revision)
        pointer = {
            "schema_version": CONFIG_SCHEMA_VERSION,
            "environment": self.environment,
            "revision": revision.revision,
            "config_digest": revision.config_digest,
        }
        self._writer(self.pointer_path, canonical_bytes(pointer), mode=0o600)
        current = self.read_current()
        if current is None or current.revision != revision.revision:
            raise _error("CURRENT_CONFIG_PUBLISH_UNKNOWN")
        return current

    def _write_immutable_revision(self, revision: ConfigRevision) -> None:
        path = self._revision_path(revision.revision)
        payload = canonical_bytes(revision.to_mapping())
        if path.exists():
            existing = self._reader(path, expected_uid=self.expected_uid, private=True)
            if existing != payload:
                raise _error("CONFIG_REVISION_IMMUTABLE")
            return
        self._writer(path, payload, mode=0o600, replace=False)

    def publish(
        self, *, base_revision: str, revision: ConfigRevision
    ) -> CurrentConfigState:
        if revision.environment != self.environment:
            raise _error("CURRENT_CONFIG_IDENTITY_MISMATCH")
        current = self.read_current()
        if current is None:
            if base_revision:
                raise _error("CURRENT_CONFIG_BASE_MISMATCH")
        elif current.revision == revision.revision:
            if current.config_digest != revision.config_digest:
                raise _error("CONFIG_REVISION_IMMUTABLE")
            stored = self.read_revision(revision.revision)
            if stored.config_digest != revision.config_digest:
                raise _error("CONFIG_REVISION_IMMUTABLE")
            return current
        elif current.revision != base_revision:
            raise _error("CURRENT_CONFIG_EXTERNAL_DRIFT")
        self.revisions.mkdir(parents=True, exist_ok=True)
        self._write_immutable_revision(revision)
        pointer = {
            "schema_version": CONFIG_SCHEMA_VERSION,
            "environment": self.environment,
            "revision": revision.revision,
            "config_digest": revision.config_digest,
        }
        expected = None
        if current is not None:
            expected = canonical_bytes(
                {
                    "schema_version": CONFIG_SCHEMA_VERSION,
                    "environment": self.environment,
                    "revision": current.revision,
                    "config_digest": current.config_digest,
                }
            )
        self._writer(
            self.pointer_path, canonical_bytes(pointer), mode=0o600, expected=expected
        )
        readback = self.read_current()
        if (
            readback is None
            or readback.revision != revision.revision
            or readback.config_digest != revision.config_digest
        ):
            raise _error("CURRENT_CONFIG_PUBLISH_UNKNOWN")
        return readback

    def force_pointer_for_test(self, revision: ConfigRevision) -> None:
        """Synthetic-only hook used to model a third revision in unit tests."""
        self.root.mkdir(parents=True, exist_ok=True)
        self.revisions.mkdir(parents=True, exist_ok=True)
        self._write_immutable_revision(revision)
        pointer = {
            "schema_version": CONFIG_SCHEMA_VERSION,
            "environment": self.environment,
            "revision": revision.revision,
            "config_digest": revision.config_digest,
        }
        self._writer(self.pointer_path, canonical_bytes(pointer), mode=0o600)


def _error(code: str) -> ReleaseError:
    return ReleaseError(code)


__all__ = [
    "ACTIVE_SELECTION_FILE",
    "APP_DATABASE_CLIENTS",
    "APP_DATABASE_INIT_CLIENTS",
    "ActualConfigSnapshot",
    "AUTHORITATIVE_KEY_NAMES",
    "AUTHORITATIVE_KEY_SOURCE_ID",
    "AUTHORITATIVE_KEY_SOURCE_SHA256",
    "CapabilityObservation",
    "CapabilityRule",
    "CapabilityResolver",
    "ConfigDraft",
    "ConfigPlan",
    "ConfigRevision",
    "ConfigSchema",
    "ComposeRenderer",
    "CONSUMER_ONLY_KEYS",
    "CONTROLLED_CAPABILITY_KEY",
    "CURRENT_CONFIG_FILE",
    "CurrentConfigState",
    "CurrentConfigStore",
    "DEFAULT_SCHEMA",
    "DatabaseClient",
    "DriftEntry",
    "DriftReport",
    "FieldSpec",
    "ReleaseError",
    "ReconcileResult",
    "RevisionStore",
    "NetworkReference",
    "PortReference",
    "SECRET_BINDINGS",
    "SecretBinding",
    "SourceIdentity",
    "RenderedConfiguration",
    "RoleSnapshot",
    "RUNTIME_ROLE_NAMES",
    "SecretReference",
    "SubprocessComposeRenderer",
    "TEMPLATE_KEYS",
    "VolumeReference",
    "build_compose_render",
    "browser_mode_template_transition",
    "validate_browser_target",
    "create_plan",
    "decode_compose_serialized_value",
    "import_actual",
    "map_database_clients",
    "map_all_database_clients",
    "parse_env",
    "reconcile_config",
    "render_env",
    "render_role_expectations",
    "project_generated_material_role_expectations",
    "synthetic_role_snapshots_from_compose",
    "three_way_drift",
    "validate_plan",
    "validate_role_database_snapshot",
    "validate_secret_role_isolation",
]
