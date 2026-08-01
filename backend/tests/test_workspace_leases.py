from __future__ import annotations

import uuid
from collections.abc import Generator
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.api.auth import get_current_user, require_admin
from app.api.dependencies import get_db
from app.db.base import Base
from app.db.models import (
    AuditLog,
    EnvironmentType,
    Hospital,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    RemoteSession,
    User,
    UserRole,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
    WorkspacePool,
    utcnow,
)
from app.main import create_app
from app.workspaces.service import (
    expire_due_leases,
    mark_disconnected,
    mark_in_use,
)


@pytest.fixture
def workspace_db(tmp_path) -> Generator[sessionmaker[Session], None, None]:
    engine = create_engine(f"sqlite:///{(tmp_path / 'workspace.db').as_posix()}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def _seed(
    factory: sessionmaker[Session], *, pooled: bool = False
) -> tuple[User, User, RemoteEnvironment, WorkspaceInstance, WorkspaceInstance | None]:
    with factory() as session:
        operator = User(feishu_user_id=f"operator-{uuid.uuid4().hex}", name="脱敏操作员")
        admin = User(
            feishu_user_id=f"admin-{uuid.uuid4().hex}", name="脱敏管理员", role=UserRole.ADMIN
        )
        hospital = Hospital(
            external_hospital_id=f"hospital-{uuid.uuid4().hex}",
            feishu_record_id=f"record-{uuid.uuid4().hex}",
            name="脱敏医院",
        )
        pool = WorkspacePool(
            name=f"pool-{uuid.uuid4().hex}", compatibility_key="synthetic-compatible"
        )
        session.add_all([operator, admin, hospital, pool])
        session.flush()
        environment = RemoteEnvironment(
            hospital_id=hospital.id,
            name="脱敏生产环境",
            environment_type=EnvironmentType.PRODUCTION,
            workspace_policy=WorkspacePolicy.POOL if pooled else WorkspacePolicy.DEDICATED,
            workspace_pool_id=pool.id if pooled else None,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        session.add(environment)
        session.flush()
        instance = WorkspaceInstance(
            pool_id=pool.id if pooled else None,
            dedicated_environment_id=None if pooled else environment.id,
            proxmox_node="redacted-node",
            proxmox_vm_id=1000 + int(uuid.uuid4().hex[:4], 16),
            vm_name="redacted-workspace",
            vm_ip="192.0.2.10",
            guacamole_connection_id="redacted-guacamole-id",
            status=WorkspaceInstanceStatus.AVAILABLE,
        )
        second = None
        if pooled:
            second = WorkspaceInstance(
                pool_id=pool.id,
                proxmox_node="redacted-node",
                proxmox_vm_id=2000 + int(uuid.uuid4().hex[:4], 16),
                vm_name="redacted-workspace-2",
                status=WorkspaceInstanceStatus.AVAILABLE,
            )
        session.add_all([instance] + ([second] if second else []))
        session.commit()
        return operator, admin, environment, instance, second


def _client(factory: sessionmaker[Session], *, user: User, admin: User | None = None) -> TestClient:
    application = create_app()

    def override_db() -> Generator[Session, None, None]:
        with factory() as session:
            yield session

    application.dependency_overrides[get_db] = override_db
    application.dependency_overrides[get_current_user] = lambda: user
    if admin is None:

        def forbidden_admin() -> User:
            from app.api.errors import AppError

            raise AppError("FORBIDDEN", "Administrator permission required", 403)

        application.dependency_overrides[require_admin] = forbidden_admin
    else:
        application.dependency_overrides[require_admin] = lambda: admin
    return TestClient(application)


def test_fixed_acquire_and_safe_instance_response(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    with _client(workspace_db, user=operator, admin=admin) as client:
        response = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={"reason": "synthetic test", "duration_minutes": 60},
        )
        assert response.status_code == 201
        lease = response.json()
        assert lease["status"] == "LEASED"
        assert lease["workspace_instance_id"] == str(instance.id)

        detail = client.get(f"/api/v1/workspace-instances/{instance.id}")
        assert detail.status_code == 200
        body = detail.json()
        assert body["vm_name"] == "redacted-workspace"
        assert body["vm_ip_configured"] is True
        assert "vm_ip" not in body
        assert "proxmox_node" not in body
        assert "proxmox_vm_id" not in body
        assert "guacamole_connection_id" not in body

    with workspace_db() as session:
        loaded = session.get(WorkspaceInstance, instance.id)
        assert loaded is not None
        assert loaded.status == WorkspaceInstanceStatus.LEASED


def test_instance_maintenance_is_admin_only_and_write_only(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    payload = {
        "status": "OFFLINE",
        "vm_ip": "198.51.100.23",
        "guacamole_connection_id": "synthetic-secret-mapping",
    }
    with _client(workspace_db, user=operator) as client:
        forbidden = client.patch(f"/api/v1/workspace-instances/{instance.id}", json=payload)
        assert forbidden.status_code == 403
    with _client(workspace_db, user=operator, admin=admin) as client:
        response = client.patch(f"/api/v1/workspace-instances/{instance.id}", json=payload)
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "OFFLINE"
        assert "198.51.100.23" not in response.text
        assert "synthetic-secret-mapping" not in response.text
    with workspace_db() as session:
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.object_id == instance.id,
                AuditLog.action == "WORKSPACE_INSTANCE_UPDATED",
            )
        )
        assert audit is not None
        assert audit.change_summary == {"fields": ["guacamole_connection_id", "status", "vm_ip"]}


def test_renew_returns_stable_lease_shape_and_offline_is_not_allocated(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    with _client(workspace_db, user=operator, admin=admin) as client:
        acquired = client.post(f"/api/v1/remote-environments/{environment.id}/leases", json={})
        assert acquired.status_code == 201
        lease = acquired.json()
        requested_end = (
            datetime.fromisoformat(lease["expected_end_at"]) + timedelta(hours=1)
        ).isoformat()
        renewed = client.post(
            f"/api/v1/leases/{lease['id']}/renew", json={"expected_end_at": requested_end}
        )
        assert renewed.status_code == 200
        assert renewed.json()["expected_end_at"] > lease["expected_end_at"]
        repeated = client.post(
            f"/api/v1/leases/{lease['id']}/renew", json={"expected_end_at": requested_end}
        )
        assert repeated.status_code == 200
        assert repeated.json()["expected_end_at"] == renewed.json()["expected_end_at"]
    with _client(workspace_db, user=operator, admin=admin) as client:
        # The active lease is released first; the administrator then marks the
        # VM offline, which must never be selected by a subsequent acquisition.
        assert client.post(f"/api/v1/leases/{lease['id']}/release", json={}).status_code == 200
        assert (
            client.patch(
                f"/api/v1/workspace-instances/{instance.id}", json={"status": "OFFLINE"}
            ).status_code
            == 200
        )
        unavailable = client.post(f"/api/v1/remote-environments/{environment.id}/leases", json={})
        assert unavailable.status_code == 409
        assert unavailable.json()["error"]["code"] == "VM_OFFLINE"


def test_shared_pool_uses_available_candidate_and_reports_busy(workspace_db) -> None:
    operator, admin, environment, first, second = _seed(workspace_db, pooled=True)
    assert second is not None
    with workspace_db() as session:
        session.add(
            WorkspaceInstance(
                pool_id=first.pool_id,
                proxmox_node="redacted-node",
                proxmox_vm_id=3000,
                vm_name="redacted-workspace-3",
                status=WorkspaceInstanceStatus.MAINTENANCE,
            )
        )
        session.commit()
    with _client(workspace_db, user=operator, admin=admin) as client:
        first_response = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases", json={}
        )
        assert first_response.status_code == 201
        second_response = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases", json={}
        )
        assert second_response.status_code == 201
        busy = client.post(f"/api/v1/remote-environments/{environment.id}/leases", json={})
        assert busy.status_code == 409
        assert busy.json()["error"]["code"] == "WORKSPACE_BUSY"


def test_release_is_idempotent_and_other_user_cannot_release(workspace_db) -> None:
    operator, admin, environment, _, _ = _seed(workspace_db)
    other = User(feishu_user_id=f"other-{uuid.uuid4().hex}", name="脱敏其他用户")
    with workspace_db() as session:
        session.add(other)
        session.commit()
    with _client(workspace_db, user=operator, admin=admin) as client:
        lease_response = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases", json={}
        )
        lease_id = lease_response.json()["id"]
    with _client(workspace_db, user=other, admin=admin) as client:
        forbidden = client.post(f"/api/v1/leases/{lease_id}/release", json={})
        assert forbidden.status_code == 403
        assert forbidden.json()["error"]["code"] == "LEASE_FORBIDDEN"
    with _client(workspace_db, user=operator, admin=admin) as client:
        assert client.post(f"/api/v1/leases/{lease_id}/release", json={}).status_code == 200
        assert client.post(f"/api/v1/leases/{lease_id}/release", json={}).status_code == 200
    with workspace_db() as session:
        lease = session.get(WorkspaceLease, uuid.UUID(lease_id))
        assert lease is not None
        assert lease.status == WorkspaceLeaseStatus.RELEASED
        assert session.scalar(select(AuditLog).where(AuditLog.object_id == lease.id)) is not None


def test_force_release_requires_reason_and_is_admin_only(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    with _client(workspace_db, user=operator, admin=admin) as client:
        lease_id = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases", json={}
        ).json()["id"]
    with _client(workspace_db, user=operator) as client:
        forbidden = client.post(f"/api/v1/leases/{lease_id}/force-release", json={"reason": "x"})
        assert forbidden.status_code == 403
    with _client(workspace_db, user=operator, admin=admin) as client:
        missing_reason = client.post(f"/api/v1/leases/{lease_id}/force-release", json={})
        assert missing_reason.status_code == 422
        released = client.post(
            f"/api/v1/leases/{lease_id}/force-release",
            json={"reason": "synthetic incident", "confirmed": True},
        )
        assert released.status_code == 200
    with workspace_db() as session:
        lease = session.get(WorkspaceLease, uuid.UUID(lease_id))
        assert lease is not None
        assert lease.status == WorkspaceLeaseStatus.FORCE_RELEASED
        assert lease.release_reason == "synthetic incident"
        assert (
            session.get(WorkspaceInstance, instance.id).status == WorkspaceInstanceStatus.AVAILABLE
        )
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.object_id == lease.id, AuditLog.action == "LEASE_FORCE_RELEASED"
            )
        )
        assert audit is not None
        assert audit.change_summary == {"from_status": "LEASED", "reason_present": True}


def test_active_session_is_not_expired_and_disconnect_grace_is_enforced(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.LEASED,
            started_at=utcnow() - timedelta(hours=5),
            expected_end_at=utcnow() - timedelta(hours=1),
        )
        session.add(lease)
        session.flush()
        session.add(
            RemoteSession(lease_id=lease.id, guacamole_session_id=f"session-{uuid.uuid4()}")
        )
        instance.status = WorkspaceInstanceStatus.IN_USE
        session.commit()
        lease_id = lease.id
    with workspace_db() as session:
        assert expire_due_leases(session) == 0
        session.commit()
    with workspace_db() as session:
        session.get(
            RemoteSession, session.scalar(select(RemoteSession.id))
        ).disconnected_at = utcnow()
        lease = session.get(WorkspaceLease, lease_id)
        assert lease is not None
        lease.status = WorkspaceLeaseStatus.DISCONNECTED
        lease.last_activity_at = utcnow() - timedelta(minutes=16)
        session.get(WorkspaceInstance, instance.id).status = WorkspaceInstanceStatus.DISCONNECTED
        session.commit()
    with workspace_db() as session:
        assert expire_due_leases(session) == 1
        session.commit()
        assert session.get(WorkspaceLease, lease_id).status == WorkspaceLeaseStatus.EXPIRED


def test_service_state_transitions_are_idempotent(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    del admin
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.LEASED,
            started_at=utcnow(),
            expected_end_at=utcnow() + timedelta(hours=1),
        )
        session.add(lease)
        session.flush()
        session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=lease.id))
        instance.status = WorkspaceInstanceStatus.LEASED
        session.commit()
        lease_id = lease.id
    with workspace_db() as session:
        assert (
            mark_in_use(session, lease_id, actor_user_id=operator.id).status
            == WorkspaceLeaseStatus.IN_USE
        )
        session.commit()
    with workspace_db() as session:
        assert (
            mark_disconnected(session, lease_id, actor_user_id=operator.id).status
            == WorkspaceLeaseStatus.DISCONNECTED
        )
        session.commit()
        assert (
            mark_disconnected(session, lease_id, actor_user_id=operator.id).status
            == WorkspaceLeaseStatus.DISCONNECTED
        )
        session.rollback()
