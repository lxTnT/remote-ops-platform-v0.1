from __future__ import annotations

from datetime import timedelta

from pydantic import SecretStr

from app.auth.local import hash_password
from app.core.config import Settings
from app.db.models import (
    EnvironmentType,
    Hospital,
    LocalCredential,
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
from app.p2_003e_readiness import evaluate_readiness, validate_catalog


def _settings(**kwargs: object) -> Settings:
    values: dict[str, object] = {
        "database_url": SecretStr("sqlite://"),
        "feishu_base_field_mapping": {
            "record_id": "record_id",
            "external_hospital_id": "external_hospital_id",
            "name": "name",
            "region": "region",
            "source_status": "source_status",
            "source_updated_at": "source_updated_at",
        },
    }
    values.update(kwargs)
    return Settings(**values)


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
        "connection.conn-test-01.parameter.port=3389\n",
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
        )
    )
    session.commit()
    return hospital, environment, instance


def test_readiness_fails_closed_for_empty_database(local_context, tmp_path) -> None:
    _client, session, _admin = local_context
    fixture = tmp_path / "fixture.env"
    fixture.write_text("P2_003E_TEST_HOSPITAL_ID=not-a-uuid\n", encoding="utf-8")
    catalog = tmp_path / "catalog.properties"
    catalog.write_text("", encoding="utf-8")
    checks = evaluate_readiness(
        session, settings=_settings(), fixture_path=fixture, catalog_path=catalog
    )
    assert [(item.name, item.passed) for item in checks] == [
        ("FEISHU_FIELD_MAPPING", True),
        ("FIXTURE_DESCRIPTOR", False),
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
