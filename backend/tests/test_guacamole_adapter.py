from __future__ import annotations

import uuid
from collections.abc import Generator
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.api.auth import get_current_user, require_admin
from app.api.dependencies import get_db
from app.api.workspaces import get_guacamole_provider, require_guacamole_event
from app.db.base import Base
from app.db.models import (
    AuditLog,
    EnvironmentType,
    Hospital,
    ProxmoxStatus,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    RemoteSession,
    User,
    UserRole,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
    utcnow,
)
from app.guacamole import (
    FakeGuacamoleProvider,
    GuacamoleFailureReason,
    GuacamoleLaunch,
)
from app.main import create_app


@pytest.fixture
def guacamole_db(tmp_path) -> Generator[sessionmaker[Session], None, None]:
    engine = create_engine(f"sqlite:///{(tmp_path / 'guacamole.db').as_posix()}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def _seed(
    factory: sessionmaker[Session],
) -> tuple[User, User, User, RemoteEnvironment, WorkspaceInstance]:
    with factory() as session:
        operator = User(feishu_user_id=f"operator-{uuid.uuid4().hex}", name="脱敏操作员")
        other = User(feishu_user_id=f"other-{uuid.uuid4().hex}", name="脱敏同事")
        admin = User(
            feishu_user_id=f"admin-{uuid.uuid4().hex}", name="脱敏管理员", role=UserRole.ADMIN
        )
        hospital = Hospital(
            external_hospital_id=f"hospital-{uuid.uuid4().hex}",
            feishu_record_id=f"record-{uuid.uuid4().hex}",
            name="脱敏医院",
        )
        session.add_all([operator, other, admin, hospital])
        session.flush()
        environment = RemoteEnvironment(
            hospital_id=hospital.id,
            name="脱敏生产环境",
            environment_type=EnvironmentType.PRODUCTION,
            workspace_policy=WorkspacePolicy.DEDICATED,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        session.add(environment)
        session.flush()
        instance = WorkspaceInstance(
            dedicated_environment_id=environment.id,
            proxmox_node="redacted-node",
            proxmox_vm_id=100,
            vm_name="redacted-workspace",
            guacamole_connection_id="redacted-guac-connection",
            status=WorkspaceInstanceStatus.AVAILABLE,
            proxmox_status=ProxmoxStatus.RUNNING,
            proxmox_last_synced_at=utcnow(),
        )
        session.add(instance)
        session.commit()
        return operator, other, admin, environment, instance


def _app(
    factory: sessionmaker[Session],
    *,
    user: User,
    provider: FakeGuacamoleProvider | None = None,
    event_authorized: bool = False,
) -> TestClient:
    application = create_app()

    def override_db() -> Generator[Session, None, None]:
        with factory() as session:
            yield session

    application.dependency_overrides[get_db] = override_db
    application.dependency_overrides[get_current_user] = lambda: user
    application.dependency_overrides[require_admin] = lambda: user
    if provider is not None:
        application.dependency_overrides[get_guacamole_provider] = lambda: provider
    if event_authorized:
        application.dependency_overrides[require_guacamole_event] = lambda: None
    return TestClient(application)


def _acquire(client: TestClient, environment_id: uuid.UUID) -> dict[str, object]:
    response = client.post(
        f"/api/v1/remote-environments/{environment_id}/leases",
        json={"idempotency_key": uuid.uuid4().hex, "reason": "脱敏测试", "duration_minutes": 60},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_launch_creates_in_use_session_and_replays_without_duplicate_call(guacamole_db) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    provider = FakeGuacamoleProvider()
    with _app(guacamole_db, user=operator, provider=provider) as client:
        lease = _acquire(client, environment.id)
        first = client.post(f"/api/v1/leases/{lease['id']}/launch")
        assert first.status_code == 200, first.text
        body = first.json()
        assert body["status"] == "IN_USE"
        assert body["workspace_instance_id"] == str(instance.id)
        assert body["launch_reference"].startswith("remote-session:")
        assert "synthetic-guac-session" not in first.text
        second = client.post(f"/api/v1/leases/{lease['id']}/launch")
        assert second.status_code == 200
        assert second.json()["remote_session_id"] == body["remote_session_id"]
        assert len(provider.calls) == 1

    with guacamole_db() as session:
        sessions = session.scalars(select(RemoteSession)).all()
        assert len(sessions) == 1
        loaded_lease = session.scalar(
            select(WorkspaceLease).where(WorkspaceLease.id == lease["id"])
        )
        assert loaded_lease is not None
        assert loaded_lease.status == WorkspaceLeaseStatus.IN_USE


def test_launch_requires_owner_and_fail_closed_when_provider_unavailable(guacamole_db) -> None:
    operator, other, _admin, environment, instance = _seed(guacamole_db)
    provider = FakeGuacamoleProvider(
        failures={instance.guacamole_connection_id: GuacamoleFailureReason.TIMEOUT}
    )
    with _app(guacamole_db, user=operator, provider=provider) as client:
        lease = _acquire(client, environment.id)
        unavailable = client.post(f"/api/v1/leases/{lease['id']}/launch")
        assert unavailable.status_code == 503
        assert unavailable.json()["error"]["code"] == "GUACAMOLE_UNAVAILABLE"

    with guacamole_db() as session:
        loaded = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
        assert loaded is not None
        assert loaded.status == WorkspaceLeaseStatus.LEASED
        assert loaded.lease_slot is not None
        assert session.scalar(select(RemoteSession)) is None

    with _app(guacamole_db, user=other, provider=FakeGuacamoleProvider()) as client:
        forbidden = client.post(f"/api/v1/leases/{lease['id']}/launch")
        assert forbidden.status_code == 403
        assert forbidden.json()["error"]["code"] == "LEASE_FORBIDDEN"


def test_launch_rejects_missing_mapping_without_calling_provider(guacamole_db) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    with guacamole_db() as session:
        item = session.get(WorkspaceInstance, instance.id)
        assert item is not None
        item.guacamole_connection_id = None
        session.commit()
    provider = FakeGuacamoleProvider()
    with _app(guacamole_db, user=operator, provider=provider) as client:
        lease = _acquire(client, environment.id)
        rejected = client.post(f"/api/v1/leases/{lease['id']}/launch")
        assert rejected.status_code == 503
        assert rejected.json()["error"]["code"] == "GUACAMOLE_NOT_CONFIGURED"
        assert not provider.calls


def test_launch_rejects_unexpected_provider_response_fail_closed(guacamole_db) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    provider = FakeGuacamoleProvider(
        launches={instance.guacamole_connection_id: GuacamoleLaunch(guacamole_session_id=" ")}
    )
    with _app(guacamole_db, user=operator, provider=provider) as client:
        lease = _acquire(client, environment.id)
        rejected = client.post(f"/api/v1/leases/{lease['id']}/launch")
        assert rejected.status_code == 503
        assert rejected.json()["error"]["code"] == "GUACAMOLE_UNAVAILABLE"
    with guacamole_db() as session:
        loaded = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
        assert loaded is not None
        assert loaded.status == WorkspaceLeaseStatus.LEASED
        assert session.scalar(select(RemoteSession)) is None


def test_launch_rejects_stale_external_status_without_mutating_lease(guacamole_db) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    with _app(guacamole_db, user=operator) as client:
        lease = _acquire(client, environment.id)
    with guacamole_db() as session:
        item = session.get(WorkspaceInstance, instance.id)
        assert item is not None
        item.proxmox_last_synced_at = utcnow() - timedelta(hours=1)
        session.commit()
    provider = FakeGuacamoleProvider()
    with _app(guacamole_db, user=operator, provider=provider) as client:
        rejected = client.post(f"/api/v1/leases/{lease['id']}/launch")
        assert rejected.status_code == 409
        assert rejected.json()["error"]["code"] == "VM_EXTERNAL_STATUS_UNSAFE"
        assert not provider.calls
    with guacamole_db() as session:
        loaded = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
        assert loaded is not None
        assert loaded.status == WorkspaceLeaseStatus.LEASED


def test_connect_event_requires_internal_key_and_is_idempotent(guacamole_db) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    provider = FakeGuacamoleProvider()
    with _app(guacamole_db, user=operator, provider=provider) as client:
        lease = _acquire(client, environment.id)
        payload = {
            "lease_id": lease["id"],
            "connection_id": instance.guacamole_connection_id,
            "guacamole_session_id": "synthetic-event-session",
        }
        unauthorized = client.post("/api/v1/guacamole/events/connect", json=payload)
        assert unauthorized.status_code == 401
        assert unauthorized.json()["error"]["code"] == "REMOTE_EVENT_UNAUTHORIZED"

    with _app(guacamole_db, user=operator, provider=provider, event_authorized=True) as client:
        connected = client.post("/api/v1/guacamole/events/connect", json=payload)
        assert connected.status_code == 200, connected.text
        replay = client.post("/api/v1/guacamole/events/connect", json=payload)
        assert replay.status_code == 200
        assert replay.json()["remote_session_id"] == connected.json()["remote_session_id"]
    with guacamole_db() as session:
        assert len(session.scalars(select(RemoteSession)).all()) == 1


def test_disconnect_then_release_completes_releasing_lease(guacamole_db) -> None:
    operator, _other, _admin, environment, instance = _seed(guacamole_db)
    provider = FakeGuacamoleProvider(
        launches={
            instance.guacamole_connection_id: GuacamoleLaunch(
                guacamole_session_id="synthetic-session-to-disconnect"
            )
        }
    )
    with _app(guacamole_db, user=operator, provider=provider) as client:
        lease = _acquire(client, environment.id)
        launched = client.post(f"/api/v1/leases/{lease['id']}/launch")
        assert launched.status_code == 200
        releasing = client.post(f"/api/v1/leases/{lease['id']}/release")
        assert releasing.status_code == 200
        assert releasing.json()["status"] == "RELEASING"
        disconnected = client.post(
            "/api/v1/guacamole/events/disconnect",
            json={
                "lease_id": lease["id"],
                "guacamole_session_id": "synthetic-session-to-disconnect",
                "disconnect_reason": "network",
            },
        )
        assert disconnected.status_code == 401

    with _app(guacamole_db, user=operator, provider=provider, event_authorized=True) as client:
        disconnected = client.post(
            "/api/v1/guacamole/events/disconnect",
            json={
                "lease_id": lease["id"],
                "guacamole_session_id": "synthetic-session-to-disconnect",
                "disconnect_reason": "network",
            },
        )
        assert disconnected.status_code == 200, disconnected.text
        assert disconnected.json()["status"] == "RELEASED"
        replay = client.post(
            "/api/v1/guacamole/events/disconnect",
            json={
                "lease_id": lease["id"],
                "guacamole_session_id": "synthetic-session-to-disconnect",
            },
        )
        assert replay.status_code == 200
    with guacamole_db() as session:
        remote_session = session.scalar(select(RemoteSession))
        assert remote_session is not None
        assert remote_session.disconnect_reason == "network"
        loaded_lease = session.scalar(
            select(WorkspaceLease).where(WorkspaceLease.id == lease["id"])
        )
        assert loaded_lease is not None
        assert loaded_lease.status == WorkspaceLeaseStatus.RELEASED
        actions = session.scalars(select(AuditLog.action)).all()
        assert "GUACAMOLE_SESSION_DISCONNECTED" in actions


def test_disconnect_unknown_session_does_not_mutate_lease(guacamole_db) -> None:
    operator, _other, _admin, environment, _instance = _seed(guacamole_db)
    with _app(guacamole_db, user=operator, event_authorized=True) as client:
        lease = _acquire(client, environment.id)
        response = client.post(
            "/api/v1/guacamole/events/disconnect",
            json={
                "lease_id": lease["id"],
                "guacamole_session_id": "unknown-session",
            },
        )
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "REMOTE_SESSION_NOT_FOUND"
    with guacamole_db() as session:
        loaded = session.get(WorkspaceLease, uuid.UUID(str(lease["id"])))
        assert loaded is not None
        assert loaded.status == WorkspaceLeaseStatus.LEASED
