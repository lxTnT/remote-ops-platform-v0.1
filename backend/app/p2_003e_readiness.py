"""Read-only readiness contract for the company P2-003E browser acceptance.

This module owns the P2-003E multi-table and catalog contract.  Deployment
Shell never queries or writes the business database directly; it only starts
the profile-only CLI container.  Diagnostics intentionally contain check names
and stable error classes, never fixture identifiers or connection values.
"""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Final
from uuid import UUID, uuid4

from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.catalog_inventory import CatalogError
from app.core.config import Settings
from app.db.models import (
    AuditLog,
    EnvironmentType,
    Hospital,
    LocalCredential,
    P2_003EReadinessGate,
    ProxmoxStatus,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    User,
    UserRole,
    UserStatus,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspacePolicy,
)

_FIXTURE_KEYS: Final[tuple[str, ...]] = (
    "P2_003E_TEST_HOSPITAL_ID",
    "P2_003E_TEST_REMOTE_ENVIRONMENT_ID",
    "P2_003E_TEST_WORKSPACE_INSTANCE_ID",
    "P2_003E_TEST_PROXMOX_NODE",
    "P2_003E_TEST_PROXMOX_VM_ID",
    "P2_003E_TEST_GUACAMOLE_CONNECTION_ID",
    "P2_003E_OPERATOR_USERNAME",
)
_MAPPING_KEYS: Final[set[str]] = {
    "record_id",
    "external_hospital_id",
    "name",
    "source_status",
    "source_updated_at",
}
_SAFE_IDENTIFIER = re.compile(r"^[A-Za-z0-9._-]{1,255}$")
P2_003E_GATE_PURPOSE: Final[str] = "P2-003E"


@dataclass(frozen=True)
class ReadinessCheck:
    name: str
    passed: bool
    reason: str | None = None


@dataclass(frozen=True)
class Fixture:
    hospital_id: UUID
    environment_id: UUID
    instance_id: UUID
    proxmox_node: str
    proxmox_vm_id: int
    connection_id: str
    operator_username: str


class FixtureError(ValueError):
    """Raised without rendering fixture values."""


def _parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise FixtureError("FIXTURE_FORMAT_INVALID")
        key, value = line.split("=", 1)
        if key in values:
            raise FixtureError("FIXTURE_DUPLICATE_KEY")
        values[key] = value.strip()
    missing = [key for key in _FIXTURE_KEYS if not values.get(key)]
    if missing:
        raise FixtureError("FIXTURE_REQUIRED_VALUE_MISSING")
    unknown = set(values).difference(_FIXTURE_KEYS)
    if unknown:
        raise FixtureError("FIXTURE_UNKNOWN_KEY")
    return values


def load_fixture(path: Path) -> Fixture:
    values = _parse_env_file(path)
    try:
        hospital_id = UUID(values["P2_003E_TEST_HOSPITAL_ID"])
        environment_id = UUID(values["P2_003E_TEST_REMOTE_ENVIRONMENT_ID"])
        instance_id = UUID(values["P2_003E_TEST_WORKSPACE_INSTANCE_ID"])
        vm_id = int(values["P2_003E_TEST_PROXMOX_VM_ID"])
    except (ValueError, AttributeError) as exc:
        raise FixtureError("FIXTURE_IDENTIFIER_INVALID") from exc
    if vm_id < 1 or not _SAFE_IDENTIFIER.fullmatch(values["P2_003E_TEST_PROXMOX_NODE"]):
        raise FixtureError("FIXTURE_IDENTIFIER_INVALID")
    if not _SAFE_IDENTIFIER.fullmatch(values["P2_003E_TEST_GUACAMOLE_CONNECTION_ID"]):
        raise FixtureError("FIXTURE_IDENTIFIER_INVALID")
    if not _SAFE_IDENTIFIER.fullmatch(values["P2_003E_OPERATOR_USERNAME"]):
        raise FixtureError("FIXTURE_IDENTIFIER_INVALID")
    return Fixture(
        hospital_id=hospital_id,
        environment_id=environment_id,
        instance_id=instance_id,
        proxmox_node=values["P2_003E_TEST_PROXMOX_NODE"],
        proxmox_vm_id=vm_id,
        connection_id=values["P2_003E_TEST_GUACAMOLE_CONNECTION_ID"],
        operator_username=values["P2_003E_OPERATOR_USERNAME"],
    )


def validate_catalog(
    path: Path,
    *,
    connection_id: str,
    environment_type: EnvironmentType | None = None,
    workspace_policy: WorkspacePolicy | None = None,
    environment_status: RemoteEnvironmentStatus | None = None,
    allow_multiple: bool = False,
    certificate_policy: str | None = None,
    company_test_policy_enabled: bool = False,
) -> None:
    """Require one exact RDP mapping without ever returning property values.

    Certificate exceptions are not caller-controlled Booleans. The legacy
    policy remains TEST/DEDICATED-only. The company policy additionally allows
    valid DEDICATED/POOL assignments when the typed site switch is enabled.
    Missing assignment classification therefore fails closed.
    """

    entries: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise CatalogError("CATALOG_FORMAT_INVALID")
        key, value = line.split("=", 1)
        if not key or key != key.strip() or key in entries:
            raise CatalogError("CATALOG_DUPLICATE_OR_INVALID_KEY")
        entries[key] = value.strip()

    prefix = f"connection.{connection_id}."
    if allow_multiple:
        from app.catalog_inventory import load_catalog_inventory

        inventory = load_catalog_inventory(path)
        if connection_id not in inventory.records:
            raise CatalogError("CATALOG_MAPPING_MISSING")
        entries = {key: value for key, value in entries.items() if key.startswith(prefix)}
    protocol_key = f"{prefix}protocol"
    hostname_key = f"{prefix}parameter.hostname"
    port_key = f"{prefix}parameter.port"
    username_key = f"{prefix}parameter.username"
    password_key = f"{prefix}parameter.password"
    security_key = f"{prefix}parameter.security"
    ignore_cert_key = f"{prefix}parameter.ignore-cert"
    required_keys = {
        protocol_key,
        hostname_key,
        port_key,
        username_key,
        password_key,
        security_key,
    }
    domain_key = f"{prefix}parameter.domain"
    allowed_keys = {*required_keys, domain_key, ignore_cert_key}
    if not entries:
        raise CatalogError("CATALOG_MAPPING_MISSING")
    if not set(entries).issubset(allowed_keys):
        raise CatalogError("CATALOG_MAPPING_NOT_EXACT")
    if not required_keys.issubset(entries):
        raise CatalogError("CATALOG_RDP_PARAMETER_MISSING")
    if entries.get(protocol_key) != "rdp":
        raise CatalogError("CATALOG_PROTOCOL_INVALID")
    if not all(
        entries.get(key)
        for key in (hostname_key, port_key, username_key, password_key, security_key)
    ):
        raise CatalogError("CATALOG_RDP_PARAMETER_MISSING")
    if domain_key in entries and not entries[domain_key]:
        raise CatalogError("CATALOG_RDP_PARAMETER_MISSING")
    if entries[security_key] != "nla":
        raise CatalogError("CATALOG_RDP_NLA_REQUIRED")
    if ignore_cert_key in entries:
        if entries[ignore_cert_key] != "true":
            raise CatalogError("CATALOG_IGNORE_CERT_VALUE_INVALID")
        legacy_scope = (
            environment_type == EnvironmentType.TEST
            and workspace_policy == WorkspacePolicy.DEDICATED
            and environment_status == RemoteEnvironmentStatus.ENABLED
        )
        company_scope = (
            certificate_policy == "COMPANY_TEST_VM_EXCEPTION"
            and company_test_policy_enabled
            and workspace_policy in {WorkspacePolicy.DEDICATED, WorkspacePolicy.POOL}
            and environment_status == RemoteEnvironmentStatus.ENABLED
        )
        if not (legacy_scope if certificate_policy in {None, "TEST_DEDICATED_EXCEPTION"} else company_scope):
            raise CatalogError("CATALOG_IGNORE_CERT_SCOPE_INVALID")
    try:
        port = int(entries[port_key])
    except ValueError as exc:
        raise CatalogError("CATALOG_RDP_PORT_INVALID") from exc
    if port < 1 or port > 65535:
        raise CatalogError("CATALOG_RDP_PORT_INVALID")


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _mapping_check(settings: Settings) -> ReadinessCheck:
    mapping = settings.feishu_base_field_mapping
    valid = _MAPPING_KEYS.issubset(mapping) and all(
        isinstance(mapping[key], str) and mapping[key].strip() for key in _MAPPING_KEYS
    )
    return ReadinessCheck(
        "FEISHU_FIELD_MAPPING", valid, None if valid else "FIELD_MAPPING_REQUIRED_KEY_MISSING"
    )


def evaluate_readiness(
    session: Session,
    *,
    settings: Settings,
    fixture_path: Path,
    catalog_path: Path,
) -> list[ReadinessCheck]:
    checks = [_mapping_check(settings)]
    try:
        fixture = load_fixture(fixture_path)
    except (OSError, FixtureError) as exc:
        checks.append(ReadinessCheck("FIXTURE_DESCRIPTOR", False, str(exc)))
        return checks
    checks.append(ReadinessCheck("FIXTURE_DESCRIPTOR", True))
    environment = session.get(RemoteEnvironment, fixture.environment_id)
    try:
        from app.catalog_inventory import load_catalog_inventory, validate_catalog_bindings

        inventory = load_catalog_inventory(catalog_path)
        expected_connection_ids = {
            value
            for value in session.scalars(
                select(WorkspaceInstance.guacamole_connection_id).where(
                    WorkspaceInstance.guacamole_connection_id.is_not(None)
                )
            ).all()
            if value
        }
        declared_ids: set[str] = set()
        source = None
        if settings.registration_source_json:
            from app.registration_source import SourceError, parse_source

            try:
                source = parse_source(settings.registration_source_json)
            except SourceError:
                raise CatalogError("CATALOG_OPTION_SOURCE_UNAVAILABLE") from None
            declared_ids = source.connection_ids
            for declaration in source.declared:
                record = inventory.records.get(declaration["connection_id"])
                if (
                    record is None
                    or not record.nla
                    or (
                        record.ignore_certificate
                        and declaration["certificate_policy"]
                        not in {"TEST_DEDICATED_EXCEPTION", "COMPANY_TEST_VM_EXCEPTION"}
                    )
                    or (
                        declaration["certificate_policy"] == "COMPANY_TEST_VM_EXCEPTION"
                        and not settings.company_test_rdp_certificate_exception_enabled
                    )
                ):
                    raise CatalogError("CATALOG_DECLARED_POLICY_INVALID")
        validate_catalog_bindings(
            inventory,
            expected_connection_ids=expected_connection_ids,
            declared_connection_ids=declared_ids,
        )
        validate_catalog(
            catalog_path,
            connection_id=fixture.connection_id,
            environment_type=environment.environment_type if environment else None,
            workspace_policy=environment.workspace_policy if environment else None,
            environment_status=environment.status if environment else None,
            allow_multiple=True,
            certificate_policy=(
                next(
                    (
                        item["certificate_policy"]
                        for item in source.declared
                        if item["connection_id"] == fixture.connection_id
                    ),
                    None,
                )
                if source is not None
                else None
            ),
            company_test_policy_enabled=settings.company_test_rdp_certificate_exception_enabled,
        )
        checks.append(ReadinessCheck("FIXTURE_CATALOG", True))
    except (OSError, CatalogError) as exc:
        checks.append(ReadinessCheck("FIXTURE_CATALOG", False, str(exc)))

    hospital = session.get(Hospital, fixture.hospital_id)
    hospital_ok = bool(hospital and hospital.enabled and hospital.feishu_record_id)
    checks.append(
        ReadinessCheck(
            "FIXTURE_HOSPITAL_SYNCED",
            hospital_ok,
            None if hospital_ok else "HOSPITAL_SYNC_REQUIRED",
        )
    )

    environment_ok = bool(
        environment
        and environment.hospital_id == fixture.hospital_id
        and environment.environment_type == EnvironmentType.TEST
        and environment.workspace_policy == WorkspacePolicy.DEDICATED
        and environment.workspace_pool_id is None
        and environment.status == RemoteEnvironmentStatus.ENABLED
    )
    checks.append(
        ReadinessCheck(
            "FIXTURE_ENVIRONMENT_ENABLED",
            environment_ok,
            None if environment_ok else "TEST_DEDICATED_ENABLED_REQUIRED",
        )
    )

    instance = session.get(WorkspaceInstance, fixture.instance_id)
    instance_ok = bool(
        instance
        and instance.dedicated_environment_id == fixture.environment_id
        and instance.status == WorkspaceInstanceStatus.AVAILABLE
        and instance.proxmox_node == fixture.proxmox_node
        and instance.proxmox_vm_id == fixture.proxmox_vm_id
        and bool(instance.vm_ip)
        and instance.guacamole_connection_id == fixture.connection_id
    )
    checks.append(
        ReadinessCheck(
            "FIXTURE_INSTANCE_READY",
            instance_ok,
            None if instance_ok else "INSTANCE_CONFIGURATION_MISMATCH",
        )
    )

    credential = session.scalar(
        select(LocalCredential).where(LocalCredential.username == fixture.operator_username)
    )
    operator = session.get(User, credential.user_id) if credential else None
    operator_ok = bool(
        credential
        and operator
        and operator.status == UserStatus.ACTIVE
        and operator.role == UserRole.OPERATOR
        and not credential.password_must_change
        and (credential.locked_until is None or credential.locked_until <= _now())
        and credential.last_password_changed_at is not None
    )
    checks.append(
        ReadinessCheck(
            "FIXTURE_OPERATOR_READY",
            operator_ok,
            None if operator_ok else "ACTIVE_OPERATOR_REQUIRED",
        )
    )

    snapshot_ok = bool(
        instance
        and instance.proxmox_status == ProxmoxStatus.RUNNING
        and instance.proxmox_last_synced_at is not None
        and (_now() - instance.proxmox_last_synced_at).total_seconds()
        <= settings.proxmox_snapshot_max_age_seconds
        and (
            instance.proxmox_last_error_at is None
            or instance.proxmox_last_error_at <= instance.proxmox_last_synced_at
        )
    )
    checks.append(
        ReadinessCheck(
            "PROXMOX_SAFE_RUNNING_SNAPSHOT",
            snapshot_ok,
            None if snapshot_ok else "SAFE_RUNNING_SNAPSHOT_REQUIRED",
        )
    )
    return checks


def _fixture_operator(session: Session, fixture: Fixture) -> tuple[LocalCredential, User]:
    credential = session.scalar(
        select(LocalCredential).where(LocalCredential.username == fixture.operator_username)
    )
    operator = session.get(User, credential.user_id) if credential else None
    if credential is None or operator is None:
        raise FixtureError("ACTIVE_OPERATOR_REQUIRED")
    return credential, operator


def _digest_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def current_migration_heads() -> frozenset[str]:
    """Return the migration graph heads shipped with this backend image.

    The disposable readiness probe must validate the database against the
    exact migration graph in the image.  Keeping a revision literal here
    caused every later migration to make an otherwise healthy empty probe
    fail, so the source of truth is Alembic's own script directory.
    """

    backend_root = Path(__file__).resolve().parents[1]
    config_path = backend_root / "alembic.ini"
    config = AlembicConfig(str(config_path))
    config.set_main_option("script_location", str(backend_root / "alembic"))
    heads = frozenset(ScriptDirectory.from_config(config).get_heads())
    if len(heads) != 1:
        raise RuntimeError("expected exactly one Alembic migration head")
    return heads


def run_empty_mysql84_probe(*, settings: Settings, session: Session) -> int:
    """Prove the migrated, disposable MySQL 8.4 empty-data failure path.

    The caller owns the disposable database lifecycle and runs Alembic first.
    This command creates no business row and emits no generated identifier or
    catalog value.  Its sole write is the expected failed-gate audit row in the
    temporary database.
    """

    bind = session.get_bind()
    version = str(session.scalar(text("SELECT VERSION()")) or "")
    revisions = tuple(
        str(value)
        for value in session.execute(text("SELECT version_num FROM alembic_version"))
        .scalars()
        .all()
    )
    if bind.dialect.name != "mysql" or not version.startswith("8.4"):
        print("RESULT: FAIL")
        print("REASON: disposable validation database is not MySQL 8.4")
        return 1
    migration_heads = current_migration_heads()
    if len(migration_heads) != 1 or set(revisions) != set(migration_heads):
        print("RESULT: FAIL")
        print("REASON: disposable validation database is not at the unique migration head")
        return 1

    for model in (User, Hospital, RemoteEnvironment, WorkspaceInstance, LocalCredential):
        if session.scalar(select(func.count()).select_from(model)) != 0:
            print("RESULT: FAIL")
            print("REASON: disposable validation database contains business data")
            return 1

    with tempfile.TemporaryDirectory(prefix="p2-003e-empty-") as directory:
        root = Path(directory)
        fixture = root / "fixture.env"
        catalog = root / "catalog.properties"
        connection_id = "controlled-empty-probe"
        operator_username = "missing-empty-probe-operator"
        fixture.write_text(
            "\n".join(
                (
                    f"P2_003E_TEST_HOSPITAL_ID={uuid4()}",
                    f"P2_003E_TEST_REMOTE_ENVIRONMENT_ID={uuid4()}",
                    f"P2_003E_TEST_WORKSPACE_INSTANCE_ID={uuid4()}",
                    "P2_003E_TEST_PROXMOX_NODE=controlled-empty-node",
                    "P2_003E_TEST_PROXMOX_VM_ID=41001",
                    f"P2_003E_TEST_GUACAMOLE_CONNECTION_ID={connection_id}",
                    f"P2_003E_OPERATOR_USERNAME={operator_username}",
                    "",
                )
            ),
            encoding="utf-8",
        )
        catalog.write_text(
            f"connection.{connection_id}.protocol=rdp\n"
            f"connection.{connection_id}.parameter.hostname=synthetic.invalid\n"
            f"connection.{connection_id}.parameter.port=3389\n"
            f"connection.{connection_id}.parameter.username=synthetic-user\n"
            f"connection.{connection_id}.parameter.password=synthetic-password\n"
            f"connection.{connection_id}.parameter.security=nla\n",
            encoding="utf-8",
        )
        checks = record_readiness_gate(
            settings=settings,
            fixture_path=fixture,
            catalog_path=catalog,
            session=session,
        )

    if all(check.passed for check in checks):
        print("RESULT: FAIL")
        print("REASON: empty business data unexpectedly passed readiness")
        return 1
    if session.get(P2_003EReadinessGate, P2_003E_GATE_PURPOSE) is not None:
        print("RESULT: FAIL")
        print("REASON: failed empty-data readiness left an active gate")
        return 1

    print("MYSQL84_DISPOSABLE_DATABASE: PASS")
    print("MIGRATED_EMPTY_BUSINESS_DATA: PASS")
    print("EMPTY_FIXTURE_FAIL_CLOSED: PASS")
    print("RESULT: PASS")
    return 0


def _datetime_text(value: datetime | None) -> str | None:
    return value.isoformat(timespec="microseconds") if value is not None else None


def _readiness_state_digest(
    *,
    hospital: Hospital,
    environment: RemoteEnvironment,
    instance: WorkspaceInstance,
    operator: User,
    credential: LocalCredential,
) -> str:
    """Hash every non-secret DB fact that makes the fixture launchable.

    Dynamic Proxmox observation timestamps are checked for freshness at every
    launch instead of being included here, because a legitimate refresh must
    not invalidate an otherwise unchanged gate.  Password hashes are never
    included; credential readiness is represented by its policy fields and
    password-change timestamp.
    """

    state = {
        "hospital": {
            "id": str(hospital.id),
            "feishu_record_id": hospital.feishu_record_id,
            "enabled": hospital.enabled,
        },
        "environment": {
            "id": str(environment.id),
            "hospital_id": str(environment.hospital_id),
            "environment_type": environment.environment_type.value,
            "workspace_policy": environment.workspace_policy.value,
            "workspace_pool_id": (
                str(environment.workspace_pool_id) if environment.workspace_pool_id else None
            ),
            "status": environment.status.value,
        },
        "instance": {
            "id": str(instance.id),
            "dedicated_environment_id": (
                str(instance.dedicated_environment_id)
                if instance.dedicated_environment_id
                else None
            ),
            "status": instance.status.value,
            "proxmox_node": instance.proxmox_node,
            "proxmox_vm_id": instance.proxmox_vm_id,
            "vm_ip": instance.vm_ip,
            "guacamole_connection_id": instance.guacamole_connection_id,
        },
        "operator": {
            "id": str(operator.id),
            "status": operator.status.value,
            "role": operator.role.value,
        },
        "credential": {
            "user_id": str(credential.user_id),
            "username": credential.username,
            "password_must_change": credential.password_must_change,
            "locked_until": _datetime_text(credential.locked_until),
            "last_password_changed_at": _datetime_text(credential.last_password_changed_at),
        },
    }
    encoded = json.dumps(state, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _write_gate_audit(
    session: Session,
    *,
    result: str,
    environment_id: UUID | None,
    operator_user_id: UUID | None,
    reason: str | None = None,
) -> None:
    summary: dict[str, str] = {"purpose": P2_003E_GATE_PURPOSE}
    if reason is not None:
        summary["reason"] = reason
    session.add(
        AuditLog(
            actor_user_id=operator_user_id,
            action="P2_003E_READINESS_GATE",
            object_type="REMOTE_ENVIRONMENT",
            object_id=environment_id,
            result=result,
            change_summary=summary,
        )
    )


def record_readiness_gate(
    *, settings: Settings, fixture_path: Path, catalog_path: Path, session: Session
) -> list[ReadinessCheck]:
    """Replace the sole controlled gate after a fresh P2-003E precheck.

    Clearing the existing row *before* evaluating means a failed subsequent
    precheck invalidates the former pass.  The API later rechecks the bound
    graph and short expiration before it can issue any acceptance lease.
    """

    existing = session.get(P2_003EReadinessGate, P2_003E_GATE_PURPOSE)
    if existing is not None:
        session.delete(existing)
        session.flush()

    checks = evaluate_readiness(
        session, settings=settings, fixture_path=fixture_path, catalog_path=catalog_path
    )
    if not all(check.passed for check in checks):
        _write_gate_audit(
            session,
            result="FAILURE",
            environment_id=None,
            operator_user_id=None,
            reason="PRECHECK_FAILED",
        )
        session.commit()
        return checks

    try:
        fixture = load_fixture(fixture_path)
        _credential, operator = _fixture_operator(session, fixture)
        catalog_digest = _digest_file(catalog_path)
        hospital = session.get(Hospital, fixture.hospital_id)
        environment = session.get(RemoteEnvironment, fixture.environment_id)
        instance = session.get(WorkspaceInstance, fixture.instance_id)
        if hospital is None or environment is None or instance is None:
            raise FixtureError("FIXTURE_GRAPH_REQUIRED")
        fixture_digest = _readiness_state_digest(
            hospital=hospital,
            environment=environment,
            instance=instance,
            operator=operator,
            credential=_credential,
        )
    except (OSError, FixtureError) as exc:
        _write_gate_audit(
            session,
            result="FAILURE",
            environment_id=None,
            operator_user_id=None,
            reason=str(exc),
        )
        session.commit()
        return [*checks, ReadinessCheck("READINESS_GATE", False, str(exc))]

    now = _now()
    session.add(
        P2_003EReadinessGate(
            purpose=P2_003E_GATE_PURPOSE,
            remote_environment_id=fixture.environment_id,
            workspace_instance_id=fixture.instance_id,
            operator_user_id=operator.id,
            guacamole_connection_id=fixture.connection_id,
            proxmox_node=fixture.proxmox_node,
            proxmox_vm_id=fixture.proxmox_vm_id,
            vm_ip=instance.vm_ip or "",
            operator_username=fixture.operator_username,
            fixture_digest=fixture_digest,
            catalog_digest=catalog_digest,
            validated_at=now,
            expires_at=now + timedelta(seconds=settings.p2_003e_acceptance_gate_ttl_seconds),
        )
    )
    _write_gate_audit(
        session,
        result="SUCCESS",
        environment_id=fixture.environment_id,
        operator_user_id=operator.id,
    )
    session.commit()
    return [*checks, ReadinessCheck("READINESS_GATE", True)]


def current_readiness_gate(
    session: Session, *, settings: Settings, user: User
) -> P2_003EReadinessGate:
    """Return the only current controlled gate, or fail closed.

    This deliberately avoids accepting a caller-supplied environment or
    operator.  The current authenticated user must be exactly the operator
    recorded by the fresh precheck, and the bound TEST/DEDICATED graph is
    checked again to detect changes made after readiness was recorded.
    """

    gate = session.get(P2_003EReadinessGate, P2_003E_GATE_PURPOSE)
    now = _now()
    if gate is None or gate.expires_at <= now or gate.operator_user_id != user.id:
        raise FixtureError("P2_003E_READINESS_REQUIRED")

    environment = session.get(RemoteEnvironment, gate.remote_environment_id)
    instance = session.get(WorkspaceInstance, gate.workspace_instance_id)
    hospital = session.get(Hospital, environment.hospital_id) if environment else None
    credential = session.scalar(
        select(LocalCredential).where(
            LocalCredential.user_id == gate.operator_user_id,
            LocalCredential.username == gate.operator_username,
        )
    )
    graph_ok = bool(
        user.status == UserStatus.ACTIVE
        and user.role == UserRole.OPERATOR
        and credential
        and not credential.password_must_change
        and (credential.locked_until is None or credential.locked_until <= now)
        and credential.last_password_changed_at is not None
        and hospital
        and hospital.enabled
        and hospital.feishu_record_id
        and environment
        and environment.hospital_id == hospital.id
        and environment.environment_type == EnvironmentType.TEST
        and environment.workspace_policy == WorkspacePolicy.DEDICATED
        and environment.workspace_pool_id is None
        and environment.status == RemoteEnvironmentStatus.ENABLED
        and instance
        and instance.dedicated_environment_id == environment.id
        and instance.status == WorkspaceInstanceStatus.AVAILABLE
        and instance.guacamole_connection_id == gate.guacamole_connection_id
        and instance.proxmox_node == gate.proxmox_node
        and instance.proxmox_vm_id == gate.proxmox_vm_id
        and bool(instance.vm_ip)
        and instance.vm_ip == gate.vm_ip
        and instance.proxmox_status == ProxmoxStatus.RUNNING
        and instance.proxmox_last_synced_at is not None
        and (now - instance.proxmox_last_synced_at).total_seconds()
        <= settings.proxmox_snapshot_max_age_seconds
        and (
            instance.proxmox_last_error_at is None
            or instance.proxmox_last_error_at <= instance.proxmox_last_synced_at
        )
    )
    if not graph_ok or not hospital or not environment or not instance or not credential:
        raise FixtureError("P2_003E_READINESS_REQUIRED")
    current_digest = _readiness_state_digest(
        hospital=hospital,
        environment=environment,
        instance=instance,
        operator=user,
        credential=credential,
    )
    if current_digest != gate.fixture_digest:
        raise FixtureError("P2_003E_READINESS_REQUIRED")
    return gate


def run_readiness(
    *, settings: Settings, fixture_path: Path, catalog_path: Path, session: Session
) -> int:
    """Run a business-read-only precheck and revoke stale safety witness on failure."""

    try:
        checks = evaluate_readiness(
            session, settings=settings, fixture_path=fixture_path, catalog_path=catalog_path
        )
    except Exception:
        existing = session.get(P2_003EReadinessGate, P2_003E_GATE_PURPOSE)
        environment_id = existing.remote_environment_id if existing is not None else None
        operator_user_id = existing.operator_user_id if existing is not None else None
        if existing is not None:
            session.delete(existing)
        _write_gate_audit(
            session,
            result="FAILURE",
            environment_id=environment_id,
            operator_user_id=operator_user_id,
            reason="PRECHECK_ERROR_GATE_REVOKED",
        )
        session.commit()
        raise
    for check in checks:
        print(f"CHECK: {check.name}={'PASS' if check.passed else 'FAIL'}")
        if check.reason:
            print(f"REASON: {check.name}={check.reason}")
    if not all(check.passed for check in checks):
        existing = session.get(P2_003EReadinessGate, P2_003E_GATE_PURPOSE)
        environment_id = existing.remote_environment_id if existing is not None else None
        operator_user_id = existing.operator_user_id if existing is not None else None
        if existing is not None:
            session.delete(existing)
        _write_gate_audit(
            session,
            result="FAILURE",
            environment_id=environment_id,
            operator_user_id=operator_user_id,
            reason="PRECHECK_FAILED_GATE_REVOKED",
        )
        session.commit()
        print("RESULT: FAIL")
        print("ACTION: p2-003e-precheck")
        return 1
    print("RESULT: PASS")
    print("ACTION: p2-003e-precheck")
    return 0


def run_readiness_gate(
    *, settings: Settings, fixture_path: Path, catalog_path: Path, session: Session
) -> int:
    checks = record_readiness_gate(
        settings=settings,
        fixture_path=fixture_path,
        catalog_path=catalog_path,
        session=session,
    )
    for check in checks:
        print(f"CHECK: {check.name}={'PASS' if check.passed else 'FAIL'}")
        if check.reason:
            print(f"REASON: {check.name}={check.reason}")
    if not all(check.passed for check in checks):
        print("RESULT: FAIL")
        print("ACTION: p2-003e-record-readiness")
        return 1
    print("RESULT: PASS")
    print("ACTION: p2-003e-record-readiness")
    return 0
