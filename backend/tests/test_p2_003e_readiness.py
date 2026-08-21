from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app import p2_003e_readiness as readiness_module
from app.auth.local import hash_password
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
    utcnow,
)
from app.p2_003e_readiness import (
    P2_003E_GATE_PURPOSE,
    FixtureError,
    current_readiness_gate,
    evaluate_readiness,
    record_readiness_gate,
    run_readiness,
    validate_catalog,
)


def _settings(**kwargs: object) -> Settings:
    values: dict[str, object] = {
        "database_url": SecretStr("sqlite://"),
        "feishu_base_field_mapping": {
            "record_id": "record_id",
            "external_hospital_id": "external_hospital_id",
            "name": "name",
            "source_status": "source_status",
            "source_updated_at": "source_updated_at",
        },
    }
    values.update(kwargs)
    return Settings(**values)


def test_readiness_uses_current_alembic_heads_not_legacy_revision() -> None:
    heads = readiness_module.current_migration_heads()

    assert len(heads) == 1
    assert "20260807_0014" not in heads


@pytest.mark.parametrize("graph_heads", [(), ("head-a", "head-b")])
def test_readiness_rejects_missing_or_multiple_heads(monkeypatch, graph_heads) -> None:
    class _ScriptDirectory:
        @classmethod
        def from_config(cls, _config):
            return cls()

        def get_heads(self):
            return graph_heads

    monkeypatch.setattr(readiness_module, "ScriptDirectory", _ScriptDirectory)
    with pytest.raises(RuntimeError, match="exactly one"):
        readiness_module.current_migration_heads()


class _ProbeScalarResult:
    def __init__(self, value: object) -> None:
        self.value = value

    def scalars(self) -> _ProbeScalarResult:
        return self

    def all(self) -> list[object]:
        return list(self.value) if isinstance(self.value, (tuple, list)) else []


class _ProbeDialect:
    name = "mysql"


class _ProbeBind:
    dialect = _ProbeDialect()


class _ProbeSession:
    """Small MySQL-shaped seam for the head-binding branch of the CLI probe."""

    def __init__(self, *, version: str, revisions: tuple[str, ...]) -> None:
        self.version = version
        self.revisions = revisions

    def get_bind(self) -> _ProbeBind:
        return _ProbeBind()

    def scalar(self, statement) -> object:
        sql = str(statement)
        if "SELECT VERSION()" in sql:
            return self.version
        return 0

    def execute(self, statement) -> _ProbeScalarResult:
        assert "alembic_version" in str(statement)
        return _ProbeScalarResult(self.revisions)

    def get(self, _model, _key) -> None:
        return None


@pytest.mark.parametrize(
    ("revisions", "expected_code", "expected_output"),
    [
        (("current-head",), 0, "MYSQL84_DISPOSABLE_DATABASE: PASS"),
        (("legacy-head",), 1, "unique migration head"),
    ],
)
def test_empty_mysql_probe_binds_current_head_and_rejects_legacy_head(
    monkeypatch, capsys, revisions, expected_code, expected_output
) -> None:
    """The probe must gate on the graph head before running any fixture writes."""

    monkeypatch.setattr(
        readiness_module, "current_migration_heads", lambda: frozenset({"current-head"})
    )
    monkeypatch.setattr(
        readiness_module,
        "record_readiness_gate",
        lambda **_kwargs: [SimpleNamespace(passed=False)],
    )

    result = readiness_module.run_empty_mysql84_probe(
        settings=_settings(),
        session=_ProbeSession(version="8.4.4", revisions=revisions),
    )

    assert result == expected_code
    assert expected_output in capsys.readouterr().out


def _write_fixture(tmp_path, *, hospital, environment, instance) -> tuple[object, object]:
    fixture = tmp_path / "fixture.env"
    fixture.write_text(
        "\n".join(
            [
                f"P2_003E_TEST_HOSPITAL_ID={hospital.id}",
                f"P2_003E_TEST_REMOTE_ENVIRONMENT_ID={environment.id}",
                f"P2_003E_TEST_WORKSPACE_INSTANCE_ID={instance.id}",
                "P2_003E_TEST_PROXMOX_NODE=node-test",
                "P2_003E_TEST_PROXMOX_VM_ID=101",
                "P2_003E_TEST_GUACAMOLE_CONNECTION_ID=conn-test-01",
                "P2_003E_OPERATOR_USERNAME=operator-test",
                "",
            ]
        ),
        encoding="utf-8",
    )
    catalog = tmp_path / "catalog.properties"
    catalog.write_text(
        "connection.conn-test-01.protocol=rdp\n"
        "connection.conn-test-01.parameter.hostname=redacted\n"
        "connection.conn-test-01.parameter.port=3389\n"
        "connection.conn-test-01.parameter.username=controlled-operator\n"
        "connection.conn-test-01.parameter.password=not-a-real-secret\n"
        "connection.conn-test-01.parameter.security=nla\n",
        encoding="utf-8",
    )
    return fixture, catalog


def _ready_graph(session):
    hospital = Hospital(
        external_hospital_id="hospital-test-01",
        feishu_record_id="record-test-01",
        name="脱敏医院",
        enabled=True,
    )
    session.add(hospital)
    session.flush()
    environment = RemoteEnvironment(
        hospital_id=hospital.id,
        name="受控测试",
        environment_type=EnvironmentType.TEST,
        workspace_policy=WorkspacePolicy.DEDICATED,
        status=RemoteEnvironmentStatus.ENABLED,
    )
    session.add(environment)
    session.flush()
    instance = WorkspaceInstance(
        dedicated_environment_id=environment.id,
        proxmox_node="node-test",
        proxmox_vm_id=101,
        vm_name="vm-test",
        vm_ip="192.0.2.10",
        guacamole_connection_id="conn-test-01",
        status=WorkspaceInstanceStatus.AVAILABLE,
        proxmox_status=ProxmoxStatus.RUNNING,
        proxmox_last_synced_at=utcnow(),
    )
    operator = User(name="脱敏操作员", role=UserRole.OPERATOR, status=UserStatus.ACTIVE)
    session.add_all([instance, operator])
    session.flush()
    session.add(
        LocalCredential(
            user_id=operator.id,
            username="operator-test",
            password_hash=hash_password("Operator-Password-123!"),
            password_must_change=False,
            last_password_changed_at=utcnow(),
        )
    )
    session.commit()
    return hospital, environment, instance


def test_readiness_fails_closed_for_empty_database(local_context, tmp_path) -> None:
    _client, session, _admin = local_context
    fixture = tmp_path / "fixture.env"
    fixture.write_text(
        "\n".join(
            [
                "P2_003E_TEST_HOSPITAL_ID=11111111-1111-1111-1111-111111111111",
                "P2_003E_TEST_REMOTE_ENVIRONMENT_ID=22222222-2222-2222-2222-222222222222",
                "P2_003E_TEST_WORKSPACE_INSTANCE_ID=33333333-3333-3333-3333-333333333333",
                "P2_003E_TEST_PROXMOX_NODE=node-test",
                "P2_003E_TEST_PROXMOX_VM_ID=101",
                "P2_003E_TEST_GUACAMOLE_CONNECTION_ID=conn-test-01",
                "P2_003E_OPERATOR_USERNAME=operator-test",
                "",
            ]
        ),
        encoding="utf-8",
    )
    catalog = tmp_path / "catalog.properties"
    catalog.write_text(
        "connection.conn-test-01.protocol=rdp\n"
        "connection.conn-test-01.parameter.hostname=redacted\n"
        "connection.conn-test-01.parameter.port=3389\n"
        "connection.conn-test-01.parameter.username=controlled-operator\n"
        "connection.conn-test-01.parameter.password=not-a-real-secret\n"
        "connection.conn-test-01.parameter.security=nla\n",
        encoding="utf-8",
    )
    checks = evaluate_readiness(
        session, settings=_settings(), fixture_path=fixture, catalog_path=catalog
    )
    assert [(item.name, item.passed) for item in checks] == [
        ("FEISHU_FIELD_MAPPING", True),
        ("FIXTURE_DESCRIPTOR", True),
        ("FIXTURE_CATALOG", False),
        ("FIXTURE_HOSPITAL_SYNCED", False),
        ("FIXTURE_ENVIRONMENT_ENABLED", False),
        ("FIXTURE_INSTANCE_READY", False),
        ("FIXTURE_OPERATOR_READY", False),
        ("PROXMOX_SAFE_RUNNING_SNAPSHOT", False),
    ]


def test_readiness_rejects_missing_field_mapping_and_stale_snapshot(
    local_context, tmp_path
) -> None:
    _client, session, _admin = local_context
    hospital, environment, instance = _ready_graph(session)
    fixture, catalog = _write_fixture(
        tmp_path, hospital=hospital, environment=environment, instance=instance
    )
    instance.proxmox_last_synced_at = utcnow() - timedelta(seconds=901)
    session.commit()
    settings = _settings(
        feishu_base_field_mapping={"record_id": "record_id"},
        proxmox_snapshot_max_age_seconds=900,
    )
    checks = {
        item.name: item
        for item in evaluate_readiness(
            session, settings=settings, fixture_path=fixture, catalog_path=catalog
        )
    }
    assert checks["FEISHU_FIELD_MAPPING"].passed is False
    assert checks["PROXMOX_SAFE_RUNNING_SNAPSHOT"].passed is False


def test_readiness_rejects_newer_proxmox_error_snapshot(local_context, tmp_path) -> None:
    _client, session, _admin = local_context
    hospital, environment, instance = _ready_graph(session)
    fixture, catalog = _write_fixture(
        tmp_path, hospital=hospital, environment=environment, instance=instance
    )
    instance.proxmox_last_error_at = utcnow() + timedelta(seconds=1)
    session.commit()

    checks = {
        item.name: item
        for item in evaluate_readiness(
            session, settings=_settings(), fixture_path=fixture, catalog_path=catalog
        )
    }
    assert checks["PROXMOX_SAFE_RUNNING_SNAPSHOT"].passed is False


def test_catalog_rejects_duplicate_key_and_missing_required_rdp_parameter(tmp_path) -> None:
    catalog = tmp_path / "catalog.properties"
    catalog.write_text(
        "connection.conn.protocol=rdp\n"
        "connection.conn.protocol=rdp\n"
        "connection.conn.parameter.hostname=redacted\n",
        encoding="utf-8",
    )
    try:
        validate_catalog(catalog, connection_id="conn")
    except ValueError as exc:
        assert str(exc) == "CATALOG_DUPLICATE_OR_INVALID_KEY"
    else:
        raise AssertionError("duplicate catalog key must be rejected")


@pytest.mark.parametrize("security", ["any", "NLA", "tls"])
def test_catalog_requires_exact_nla_without_exposing_values(tmp_path, security) -> None:
    catalog = tmp_path / "catalog.properties"
    catalog.write_text(
        "connection.conn.protocol=rdp\n"
        "connection.conn.parameter.hostname=redacted\n"
        "connection.conn.parameter.port=3389\n"
        "connection.conn.parameter.username=controlled-operator\n"
        "connection.conn.parameter.password=not-a-real-secret\n"
        f"connection.conn.parameter.security={security}\n",
        encoding="utf-8",
    )
    try:
        validate_catalog(catalog, connection_id="conn")
    except ValueError as exc:
        assert str(exc) == "CATALOG_RDP_NLA_REQUIRED"
        assert "not-a-real-secret" not in str(exc)
    else:
        raise AssertionError("non-NLA catalog mapping must be rejected")


@pytest.mark.parametrize(
    "extra_line",
    [
        "connection.other.protocol=rdp",
        "connection.other.parameter.password=do-not-expose-other",
        "connection.conn.parameter.drive-path=do-not-expose-path",
        "connection.conn.parameter.color-depth=32",
    ],
)
def test_catalog_rejects_other_connections_and_unknown_keys_without_values(
    tmp_path, extra_line
) -> None:
    secret_marker = "do-not-expose"
    catalog = tmp_path / "catalog.properties"
    catalog.write_text(
        "connection.conn.protocol=rdp\n"
        "connection.conn.parameter.hostname=redacted\n"
        "connection.conn.parameter.port=3389\n"
        "connection.conn.parameter.username=controlled-operator\n"
        f"connection.conn.parameter.password={secret_marker}\n"
        "connection.conn.parameter.security=nla\n"
        f"{extra_line}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError) as exc_info:
        validate_catalog(catalog, connection_id="conn")
    assert str(exc_info.value) == "CATALOG_MAPPING_NOT_EXACT"
    assert secret_marker not in str(exc_info.value)
    assert "do-not-expose-other" not in str(exc_info.value)
    assert "do-not-expose-path" not in str(exc_info.value)


def test_catalog_allows_only_optional_domain_beyond_required_mapping(tmp_path) -> None:
    catalog = tmp_path / "catalog.properties"
    catalog.write_text(
        "connection.conn.protocol=rdp\n"
        "connection.conn.parameter.hostname=redacted\n"
        "connection.conn.parameter.port=3389\n"
        "connection.conn.parameter.username=controlled-operator\n"
        "connection.conn.parameter.password=not-a-real-secret\n"
        "connection.conn.parameter.security=nla\n"
        "connection.conn.parameter.domain=CONTROLLED\n",
        encoding="utf-8",
    )
    validate_catalog(catalog, connection_id="conn")

    catalog.write_text(
        catalog.read_text(encoding="utf-8").replace(
            "connection.conn.parameter.domain=CONTROLLED",
            "connection.conn.parameter.domain=",
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="CATALOG_RDP_PARAMETER_MISSING"):
        validate_catalog(catalog, connection_id="conn")


def test_catalog_allows_ignore_cert_only_for_explicit_test_dedicated_scope(tmp_path) -> None:
    catalog = tmp_path / "catalog.properties"
    catalog.write_text(
        "connection.conn.protocol=rdp\n"
        "connection.conn.parameter.hostname=redacted\n"
        "connection.conn.parameter.port=3389\n"
        "connection.conn.parameter.username=controlled-operator\n"
        "connection.conn.parameter.password=not-a-real-secret\n"
        "connection.conn.parameter.security=nla\n"
        "connection.conn.parameter.ignore-cert=true\n",
        encoding="utf-8",
    )

    validate_catalog(
        catalog,
        connection_id="conn",
        environment_type=EnvironmentType.TEST,
        workspace_policy=WorkspacePolicy.DEDICATED,
        environment_status=RemoteEnvironmentStatus.ENABLED,
    )


@pytest.mark.parametrize(
    ("environment_type", "workspace_policy", "environment_status"),
    [
        (None, None, None),
        (
            EnvironmentType.PRODUCTION,
            WorkspacePolicy.DEDICATED,
            RemoteEnvironmentStatus.ENABLED,
        ),
        (EnvironmentType.TEST, WorkspacePolicy.POOL, RemoteEnvironmentStatus.ENABLED),
        (EnvironmentType.TEST, WorkspacePolicy.DEDICATED, RemoteEnvironmentStatus.DISABLED),
    ],
)
def test_catalog_rejects_ignore_cert_outside_test_dedicated_scope(
    tmp_path, environment_type, workspace_policy, environment_status
) -> None:
    secret_marker = "do-not-expose-secret"
    catalog = tmp_path / "catalog.properties"
    catalog.write_text(
        "connection.conn.protocol=rdp\n"
        "connection.conn.parameter.hostname=redacted\n"
        "connection.conn.parameter.port=3389\n"
        "connection.conn.parameter.username=controlled-operator\n"
        f"connection.conn.parameter.password={secret_marker}\n"
        "connection.conn.parameter.security=nla\n"
        "connection.conn.parameter.ignore-cert=true\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError) as exc_info:
        validate_catalog(
            catalog,
            connection_id="conn",
            environment_type=environment_type,
            workspace_policy=workspace_policy,
            environment_status=environment_status,
        )
    assert str(exc_info.value) == "CATALOG_IGNORE_CERT_SCOPE_INVALID"
    assert secret_marker not in str(exc_info.value)


@pytest.mark.parametrize("ignore_cert", ["false", "TRUE", "1", "yes", ""])
def test_catalog_rejects_non_exact_ignore_cert_value_even_in_test_scope(
    tmp_path, ignore_cert
) -> None:
    catalog = tmp_path / "catalog.properties"
    catalog.write_text(
        "connection.conn.protocol=rdp\n"
        "connection.conn.parameter.hostname=redacted\n"
        "connection.conn.parameter.port=3389\n"
        "connection.conn.parameter.username=controlled-operator\n"
        "connection.conn.parameter.password=not-a-real-secret\n"
        "connection.conn.parameter.security=nla\n"
        f"connection.conn.parameter.ignore-cert={ignore_cert}\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="^CATALOG_IGNORE_CERT_VALUE_INVALID$"):
        validate_catalog(
            catalog,
            connection_id="conn",
            environment_type=EnvironmentType.TEST,
            workspace_policy=WorkspacePolicy.DEDICATED,
            environment_status=RemoteEnvironmentStatus.ENABLED,
        )


def test_catalog_ignore_cert_does_not_relax_nla_requirement(tmp_path) -> None:
    catalog = tmp_path / "catalog.properties"
    catalog.write_text(
        "connection.conn.protocol=rdp\n"
        "connection.conn.parameter.hostname=redacted\n"
        "connection.conn.parameter.port=3389\n"
        "connection.conn.parameter.username=controlled-operator\n"
        "connection.conn.parameter.password=not-a-real-secret\n"
        "connection.conn.parameter.ignore-cert=true\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="^CATALOG_RDP_PARAMETER_MISSING$"):
        validate_catalog(
            catalog,
            connection_id="conn",
            environment_type=EnvironmentType.TEST,
            workspace_policy=WorkspacePolicy.DEDICATED,
            environment_status=RemoteEnvironmentStatus.ENABLED,
        )


def test_readiness_derives_ignore_cert_scope_from_bound_environment(
    local_context, tmp_path
) -> None:
    _client, session, _admin = local_context
    hospital, environment, instance = _ready_graph(session)
    fixture, catalog = _write_fixture(
        tmp_path, hospital=hospital, environment=environment, instance=instance
    )
    catalog.write_text(
        catalog.read_text(encoding="utf-8")
        + "connection.conn-test-01.parameter.ignore-cert=true\n",
        encoding="utf-8",
    )

    checks = {
        item.name: item
        for item in evaluate_readiness(
            session, settings=_settings(), fixture_path=fixture, catalog_path=catalog
        )
    }
    assert checks["FIXTURE_CATALOG"].passed is True

    environment.environment_type = EnvironmentType.PRODUCTION
    session.commit()
    checks = {
        item.name: item
        for item in evaluate_readiness(
            session, settings=_settings(), fixture_path=fixture, catalog_path=catalog
        )
    }
    assert checks["FIXTURE_CATALOG"].passed is False
    assert checks["FIXTURE_CATALOG"].reason == "CATALOG_IGNORE_CERT_SCOPE_INVALID"
    assert checks["FIXTURE_ENVIRONMENT_ENABLED"].passed is False


def test_recorded_gate_binds_exact_operator_and_is_invalidated_by_failed_recheck(
    local_context, tmp_path
) -> None:
    _client, session, _admin = local_context
    hospital, environment, instance = _ready_graph(session)
    fixture, catalog = _write_fixture(
        tmp_path, hospital=hospital, environment=environment, instance=instance
    )
    checks = record_readiness_gate(
        settings=_settings(), fixture_path=fixture, catalog_path=catalog, session=session
    )
    assert all(check.passed for check in checks)
    credential = session.scalar(
        select(LocalCredential).where(LocalCredential.username == "operator-test")
    )
    assert credential is not None
    operator = session.get(User, credential.user_id)
    assert operator is not None
    gate = current_readiness_gate(session, settings=_settings(), user=operator)
    assert gate.purpose == P2_003E_GATE_PURPOSE
    assert gate.remote_environment_id == environment.id
    assert gate.workspace_instance_id == instance.id
    assert gate.operator_user_id == operator.id
    assert gate.guacamole_connection_id == instance.guacamole_connection_id
    assert gate.proxmox_node == instance.proxmox_node
    assert gate.proxmox_vm_id == instance.proxmox_vm_id
    assert gate.vm_ip == instance.vm_ip
    assert gate.operator_username == credential.username

    instance.guacamole_connection_id = "conn-mutated"
    session.commit()
    with pytest.raises(FixtureError, match="P2_003E_READINESS_REQUIRED"):
        current_readiness_gate(session, settings=_settings(), user=operator)
    instance.guacamole_connection_id = "conn-test-01"
    session.commit()

    credential.password_must_change = True
    session.commit()
    with pytest.raises(FixtureError, match="P2_003E_READINESS_REQUIRED"):
        current_readiness_gate(session, settings=_settings(), user=operator)
    credential.password_must_change = False
    session.commit()

    instance.proxmox_status = ProxmoxStatus.STOPPED
    session.commit()
    failed = record_readiness_gate(
        settings=_settings(), fixture_path=fixture, catalog_path=catalog, session=session
    )
    assert any(not check.passed for check in failed)
    assert session.get(type(gate), P2_003E_GATE_PURPOSE) is None


def test_failed_read_only_precheck_revokes_existing_gate_and_records_audit(
    local_context, tmp_path, capsys
) -> None:
    _client, session, _admin = local_context
    hospital, environment, instance = _ready_graph(session)
    fixture, catalog = _write_fixture(
        tmp_path, hospital=hospital, environment=environment, instance=instance
    )
    assert all(
        check.passed
        for check in record_readiness_gate(
            settings=_settings(), fixture_path=fixture, catalog_path=catalog, session=session
        )
    )
    assert session.get(P2_003EReadinessGate, P2_003E_GATE_PURPOSE) is not None

    catalog.write_text("connection.other.protocol=rdp\n", encoding="utf-8")
    assert (
        run_readiness(
            settings=_settings(), fixture_path=fixture, catalog_path=catalog, session=session
        )
        == 1
    )
    assert "RESULT: FAIL" in capsys.readouterr().out
    assert session.get(P2_003EReadinessGate, P2_003E_GATE_PURPOSE) is None
    audit = session.scalar(
        select(AuditLog)
        .where(
            AuditLog.action == "P2_003E_READINESS_GATE",
            AuditLog.result == "FAILURE",
        )
        .order_by(AuditLog.occurred_at.desc())
    )
    assert audit is not None
    assert audit.object_id == environment.id
    assert audit.change_summary == {
        "purpose": P2_003E_GATE_PURPOSE,
        "reason": "PRECHECK_FAILED_GATE_REVOKED",
    }


def test_precheck_internal_error_still_revokes_existing_gate(
    local_context, tmp_path, monkeypatch
) -> None:
    _client, session, _admin = local_context
    hospital, environment, instance = _ready_graph(session)
    fixture, catalog = _write_fixture(
        tmp_path, hospital=hospital, environment=environment, instance=instance
    )
    assert all(
        check.passed
        for check in record_readiness_gate(
            settings=_settings(), fixture_path=fixture, catalog_path=catalog, session=session
        )
    )
    monkeypatch.setattr(
        readiness_module,
        "evaluate_readiness",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("synthetic failure")),
    )
    with pytest.raises(RuntimeError, match="synthetic failure"):
        run_readiness(
            settings=_settings(), fixture_path=fixture, catalog_path=catalog, session=session
        )
    assert session.get(P2_003EReadinessGate, P2_003E_GATE_PURPOSE) is None
    audit = session.scalar(
        select(AuditLog)
        .where(
            AuditLog.action == "P2_003E_READINESS_GATE",
            AuditLog.result == "FAILURE",
        )
        .order_by(AuditLog.occurred_at.desc())
    )
    assert audit is not None
    assert audit.change_summary["reason"] == "PRECHECK_ERROR_GATE_REVOKED"
