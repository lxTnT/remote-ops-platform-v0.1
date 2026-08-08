from __future__ import annotations

from datetime import timedelta

import pytest

from app.api.workspaces import get_guacamole_provider
from app.auth.local import hash_password
from app.core.config import get_settings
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
from app.guacamole.provider import FakeGuacamoleProvider
from app.p2_003e_readiness import FixtureError, current_readiness_gate, record_readiness_gate


def _ready_fixture_graph(session, tmp_path):
    hospital = Hospital(
        external_hospital_id="hospital-acceptance-test",
        feishu_record_id="record-acceptance-test",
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
    return fixture, catalog, environment, instance, operator


def test_acceptance_page_is_disabled_by_default(local_context) -> None:
    client, _session, _admin = local_context
    response = client.get("/p2-003e/acceptance")
    assert response.status_code == 404


def test_acceptance_page_uses_same_origin_external_assets_and_csp(
    local_context, monkeypatch
) -> None:
    monkeypatch.setenv("APP_P2_003E_ACCEPTANCE_UI_ENABLED", "true")
    get_settings.cache_clear()
    client, _session, _admin = local_context
    response = client.get("/p2-003e/acceptance")
    assert response.status_code == 200
    assert 'href="/p2-003e/static/p2-003e-acceptance.css"' in response.text
    assert 'src="/p2-003e/static/p2-003e-acceptance.js"' in response.text
    assert "<style>" not in response.text
    assert "<script>" not in response.text
    csp = response.headers["content-security-policy"]
    assert "script-src 'self'" in csp
    assert "style-src 'self'" in csp
    assert "unsafe-inline" not in csp
    assert client.get("/p2-003e/static/p2-003e-acceptance.js").status_code == 200
    assert client.get("/p2-003e/static/p2-003e-acceptance.css").status_code == 200
    get_settings.cache_clear()


def test_acceptance_launch_is_server_bound_to_fresh_operator_fixture(
    local_context, monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("APP_P2_003E_ACCEPTANCE_UI_ENABLED", "true")
    get_settings.cache_clear()
    client, session, _admin = local_context
    fixture, catalog, environment, _instance, operator = _ready_fixture_graph(session, tmp_path)
    assert all(
        check.passed
        for check in record_readiness_gate(
            settings=get_settings(), fixture_path=fixture, catalog_path=catalog, session=session
        )
    )
    gate = current_readiness_gate(session, settings=get_settings(), user=operator)
    provider = FakeGuacamoleProvider()
    client.app.dependency_overrides[get_guacamole_provider] = lambda: provider

    # The default local administrator is not the OPERATOR recorded by readiness.
    assert (
        client.post(
            "/api/v1/auth/local/login",
            json={"username": "admin", "password": "Admin-Password-123!"},
        ).status_code
        == 200
    )
    assert client.post("/api/v1/p2-003e/acceptance/launch", json={}).status_code == 403

    assert (
        client.post(
            "/api/v1/auth/local/login",
            json={"username": "operator-test", "password": "Operator-Password-123!"},
        ).status_code
        == 200
    )
    response = client.post("/api/v1/p2-003e/acceptance/launch", json={})
    assert response.status_code == 200
    assert set(response.json()) == {"lease_id", "launch_reference"}
    assert response.json()["lease_id"]
    assert len(provider.calls) == 1
    assert provider.calls[0][0] == "conn-test-01"
    assert provider.calls[0][4] == gate.catalog_digest
    assert environment.environment_type == EnvironmentType.TEST
    assert "environment_id" not in response.request.content.decode("utf-8")
    get_settings.cache_clear()


def test_readiness_gate_rejects_missing_stale_and_changed_environment(
    local_context, tmp_path
) -> None:
    _client, session, admin = local_context
    fixture, catalog, environment, instance, operator = _ready_fixture_graph(session, tmp_path)
    with pytest.raises(FixtureError, match="P2_003E_READINESS_REQUIRED"):
        current_readiness_gate(session, settings=get_settings(), user=operator)

    assert all(
        check.passed
        for check in record_readiness_gate(
            settings=get_settings(), fixture_path=fixture, catalog_path=catalog, session=session
        )
    )
    with pytest.raises(FixtureError, match="P2_003E_READINESS_REQUIRED"):
        current_readiness_gate(session, settings=get_settings(), user=admin)

    environment.environment_type = EnvironmentType.PRODUCTION
    session.commit()
    with pytest.raises(FixtureError, match="P2_003E_READINESS_REQUIRED"):
        current_readiness_gate(session, settings=get_settings(), user=operator)

    environment.environment_type = EnvironmentType.TEST
    instance.proxmox_last_synced_at = utcnow() - timedelta(hours=1)
    session.commit()
    with pytest.raises(FixtureError, match="P2_003E_READINESS_REQUIRED"):
        current_readiness_gate(session, settings=get_settings(), user=operator)
