from __future__ import annotations

import hashlib
import uuid
from collections.abc import Generator
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

import app.workspaces.service as workspace_service
from app.api.auth import get_current_user, require_admin
from app.api.dependencies import get_db
from app.api.errors import AppError
from app.db.base import Base
from app.db.models import (
    AuditLog,
    EnvironmentType,
    GuacamoleLaunchClaim,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    GuacamoleRevokeOutbox,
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
    WorkspaceLeaseAcquisition,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
    WorkspacePool,
    utcnow,
)
from app.main import create_app
from app.workspaces.service import (
    complete_release,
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
            name=f"pool-{uuid.uuid4().hex}",
            compatibility_key="synthetic-compatible",
            enabled=True,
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
            compatibility_key="synthetic-compatible" if pooled else None,
            status=WorkspaceInstanceStatus.AVAILABLE,
            proxmox_status=ProxmoxStatus.RUNNING,
            proxmox_last_synced_at=utcnow(),
        )
        second = None
        if pooled:
            second = WorkspaceInstance(
                pool_id=pool.id,
                proxmox_node="redacted-node",
                proxmox_vm_id=2000 + int(uuid.uuid4().hex[:4], 16),
                vm_name="redacted-workspace-2",
                compatibility_key="synthetic-compatible",
                status=WorkspaceInstanceStatus.AVAILABLE,
                proxmox_status=ProxmoxStatus.RUNNING,
                proxmox_last_synced_at=utcnow(),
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
        missing_reason = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={"idempotency_key": "missing-reason"},
        )
        assert missing_reason.status_code == 422
        missing_key = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={"reason": "synthetic missing key"},
        )
        assert missing_key.status_code == 422
        response = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={
                "idempotency_key": "fixed-acquire-1",
                "reason": "synthetic test",
                "duration_minutes": 60,
            },
        )
        assert response.status_code == 201
        lease = response.json()
        assert lease["status"] == "LEASED"
        assert lease["workspace_instance_id"] == str(instance.id)
        assert lease["hospital_name"] == "脱敏医院"
        assert lease["environment_name"] == "脱敏生产环境"
        assert lease["workspace_name"] == "redacted-workspace"

        mine = client.get("/api/v1/leases/mine")
        assert mine.status_code == 200
        assert mine.json()["offset"] == 0
        assert mine.json()["limit"] == 50
        assert mine.json()["total"] == 1
        assert mine.json()["items"][0]["hospital_name"] == "脱敏医院"
        assert mine.json()["items"][0]["environment_name"] == "脱敏生产环境"
        assert mine.json()["items"][0]["workspace_name"] == "redacted-workspace"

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


def test_acquire_is_idempotent_and_replays_first_lease(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    payload = {
        "idempotency_key": "acquire-replay-1",
        "reason": "synthetic acquisition retry",
        "duration_minutes": 60,
    }
    with _client(workspace_db, user=operator, admin=admin) as client:
        first = client.post(f"/api/v1/remote-environments/{environment.id}/leases", json=payload)
        assert first.status_code == 201
        second = client.post(f"/api/v1/remote-environments/{environment.id}/leases", json=payload)
        assert second.status_code == 201
        assert second.json()["id"] == first.json()["id"]
        reused = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={**payload, "duration_minutes": 120},
        )
        assert reused.status_code == 409
        assert reused.json()["error"]["code"] == "LEASE_ACQUISITION_IDEMPOTENCY_KEY_REUSED"
        first_lease_id = uuid.UUID(first.json()["id"])
    with workspace_db() as session:
        assert (
            session.scalar(
                select(WorkspaceLeaseAcquisition).where(
                    WorkspaceLeaseAcquisition.user_id == operator.id,
                    WorkspaceLeaseAcquisition.lease_id == first_lease_id,
                )
            )
            is not None
        )
        acquisition = session.scalar(
            select(WorkspaceLeaseAcquisition).where(
                WorkspaceLeaseAcquisition.user_id == operator.id
            )
        )
        assert acquisition is not None
        assert acquisition.lease_id == first_lease_id
        leases = list(
            session.scalars(
                select(WorkspaceLease).where(WorkspaceLease.workspace_instance_id == instance.id)
            )
        )
        assert len(leases) == 1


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


def test_admin_cannot_create_or_update_runtime_lease_states(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    runtime_payload = {
        "dedicated_environment_id": str(environment.id),
        "proxmox_node": "redacted-node-2",
        "proxmox_vm_id": 4242,
        "vm_name": "redacted-runtime-state",
        "status": "LEASED",
    }
    with _client(workspace_db, user=operator, admin=admin) as client:
        created = client.post("/api/v1/workspace-instances", json=runtime_payload)
        assert created.status_code == 422
        patched = client.patch(
            f"/api/v1/workspace-instances/{instance.id}", json={"status": "IN_USE"}
        )
        assert patched.status_code == 409
        assert patched.json()["error"]["code"] == "WORKSPACE_INSTANCE_STATUS_CONFLICT"


def test_shared_pool_rejects_incompatible_instances(workspace_db) -> None:
    operator, admin, environment, first, second = _seed(workspace_db, pooled=True)
    assert second is not None
    with workspace_db() as session:
        for pooled_instance in session.scalars(
            select(WorkspaceInstance).where(WorkspaceInstance.pool_id == first.pool_id)
        ):
            pooled_instance.compatibility_key = "different-compatibility"
        session.commit()
    with _client(workspace_db, user=operator, admin=admin) as client:
        response = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={
                "idempotency_key": "incompatible-acquire-1",
                "reason": "synthetic compatibility check",
            },
        )
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "WORKSPACE_INCOMPATIBLE"
    with workspace_db() as session:
        audit = session.scalar(select(AuditLog).where(AuditLog.action == "LEASE_ACQUIRE_FAILED"))
        assert audit is not None
        assert audit.object_type == "REMOTE_ENVIRONMENT"
        assert audit.object_id == environment.id


def test_acquire_rejects_orphan_active_session_and_marks_instance_error(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    with workspace_db() as session:
        started_at = utcnow() - timedelta(hours=2)
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASED,
            started_at=started_at,
            expected_end_at=started_at + timedelta(hours=1),
            released_at=started_at + timedelta(minutes=30),
        )
        session.add(lease)
        session.flush()
        session.add(
            RemoteSession(lease_id=lease.id, guacamole_session_id="synthetic-orphan-session")
        )
        instance.status = WorkspaceInstanceStatus.AVAILABLE
        session.commit()
        orphan_lease_id = lease.id
    with _client(workspace_db, user=operator, admin=admin) as client:
        payload = {
            "idempotency_key": "orphan-session-acquire-1",
            "reason": "synthetic orphan session check",
        }
        first = client.post(f"/api/v1/remote-environments/{environment.id}/leases", json=payload)
        assert first.status_code == 409
        assert first.json()["error"]["code"] == "WORKSPACE_SESSION_INCONSISTENT"
        repeated = client.post(f"/api/v1/remote-environments/{environment.id}/leases", json=payload)
        assert repeated.status_code == 409
        assert repeated.json()["error"]["code"] == "WORKSPACE_SESSION_INCONSISTENT"
    with workspace_db() as session:
        loaded_instance = session.get(WorkspaceInstance, instance.id)
        assert loaded_instance is not None
        assert loaded_instance.status == WorkspaceInstanceStatus.ERROR
        assert session.scalar(select(WorkspaceLease).where(WorkspaceLease.id == orphan_lease_id))
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "WORKSPACE_SESSION_INCONSISTENT",
                AuditLog.object_id == instance.id,
            )
        )
        assert audit is not None
        assert audit.object_type == "WORKSPACE_INSTANCE"
        assert audit.result == "FAILURE"
        assert "synthetic-orphan-session" not in str(audit.change_summary)
        acquisition = session.scalar(
            select(WorkspaceLeaseAcquisition).where(
                WorkspaceLeaseAcquisition.user_id == operator.id
            )
        )
        assert acquisition is not None
        assert acquisition.result_error_code == "WORKSPACE_SESSION_INCONSISTENT"


def test_acquire_integrity_error_classification_is_slot_specific() -> None:
    slot_error = IntegrityError(
        "INSERT INTO workspace_lease_slots ...", {}, ValueError("Duplicate entry")
    )
    other_error = IntegrityError(
        "INSERT INTO workspace_leases ...", {}, ValueError("Duplicate entry")
    )
    assert workspace_service._is_lease_slot_conflict(slot_error) is True
    assert workspace_service._is_lease_slot_conflict(other_error) is False


def test_renew_returns_stable_lease_shape_and_offline_is_not_allocated(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    with _client(workspace_db, user=operator, admin=admin) as client:
        acquired = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={"idempotency_key": "renew-acquire-1", "reason": "synthetic renewal"},
        )
        assert acquired.status_code == 201
        lease = acquired.json()
        assert lease["started_at"].endswith("Z")
        assert lease["expected_end_at"].endswith("Z")
        requested_end = (
            datetime.fromisoformat(lease["expected_end_at"].replace("Z", "+00:00"))
            + timedelta(hours=1)
        ).isoformat()
        renewed = client.post(
            f"/api/v1/leases/{lease['id']}/renew",
            json={"expected_end_at": requested_end, "idempotency_key": "renew-1"},
        )
        assert renewed.status_code == 200
        assert renewed.json()["expected_end_at"] > lease["expected_end_at"]
        repeated = client.post(
            f"/api/v1/leases/{lease['id']}/renew",
            json={"expected_end_at": requested_end, "idempotency_key": "renew-1"},
        )
        assert repeated.status_code == 200
        assert repeated.json()["expected_end_at"] == renewed.json()["expected_end_at"]
        reused = client.post(
            f"/api/v1/leases/{lease['id']}/renew",
            json={
                "duration_minutes": 30,
                "expected_end_at": requested_end,
                "idempotency_key": "renew-1",
            },
        )
        assert reused.status_code == 409
        assert reused.json()["error"]["code"] == "LEASE_IDEMPOTENCY_KEY_REUSED"
        relative = client.post(
            f"/api/v1/leases/{lease['id']}/renew",
            json={"duration_minutes": 30, "idempotency_key": "renew-relative-1"},
        )
        assert relative.status_code == 200
        relative_retry = client.post(
            f"/api/v1/leases/{lease['id']}/renew",
            json={"duration_minutes": 30, "idempotency_key": "renew-relative-1"},
        )
        assert relative_retry.status_code == 200
        assert relative_retry.json()["expected_end_at"] == relative.json()["expected_end_at"]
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
        unavailable = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={"idempotency_key": "offline-acquire-1", "reason": "synthetic offline check"},
        )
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
                compatibility_key="synthetic-compatible",
                status=WorkspaceInstanceStatus.MAINTENANCE,
                proxmox_status=ProxmoxStatus.RUNNING,
                proxmox_last_synced_at=utcnow(),
            )
        )
        session.commit()
    with _client(workspace_db, user=operator, admin=admin) as client:
        first_response = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={"idempotency_key": "pool-acquire-1", "reason": "synthetic pool check"},
        )
        assert first_response.status_code == 201
        second_response = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={"idempotency_key": "pool-acquire-2", "reason": "synthetic pool check"},
        )
        assert second_response.status_code == 201
        busy = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={"idempotency_key": "pool-acquire-3", "reason": "synthetic pool check"},
        )
        assert busy.status_code == 409
        assert busy.json()["error"]["code"] == "WORKSPACE_BUSY"
        busy_retry = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={"idempotency_key": "pool-acquire-3", "reason": "synthetic pool check"},
        )
        assert busy_retry.status_code == 409
        assert busy_retry.json()["error"]["code"] == "WORKSPACE_BUSY"


def test_release_is_idempotent_and_other_user_cannot_release(workspace_db) -> None:
    operator, admin, environment, _, _ = _seed(workspace_db)
    other = User(feishu_user_id=f"other-{uuid.uuid4().hex}", name="脱敏其他用户")
    with workspace_db() as session:
        session.add(other)
        session.commit()
    with _client(workspace_db, user=operator, admin=admin) as client:
        lease_response = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={"idempotency_key": "release-acquire-1", "reason": "synthetic release check"},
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
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={
                "idempotency_key": "force-acquire-1",
                "reason": "synthetic force release check",
            },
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
        assert audit.object_type == "WORKSPACE_LEASE"
        assert audit.object_id == lease.id
        assert audit.actor_user_id == admin.id
        assert audit.occurred_at is not None
        assert audit.change_summary["from_status"] == "LEASED"
        assert audit.change_summary["workspace_instance_id"] == str(instance.id)
        assert audit.change_summary["remote_environment_id"] == str(environment.id)
        assert audit.change_summary["owner_user_id"] == str(operator.id)
        assert (
            audit.change_summary["reason_sha256"]
            == hashlib.sha256(b"synthetic incident").hexdigest()
        )
        assert audit.change_summary["reason_length"] == len("synthetic incident")
        assert "synthetic incident" not in str(audit.change_summary)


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


def test_expiry_finalizes_safe_due_releasing_lease(workspace_db, caplog) -> None:
    """A stale release with no remaining session facts must not strand capacity."""

    operator, _admin, environment, instance, _ = _seed(workspace_db)
    now = utcnow()
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASING,
            started_at=now - timedelta(hours=6),
            expected_end_at=now - timedelta(hours=1),
            last_activity_at=now - timedelta(minutes=5),
            release_reason="admin_force_release",
            force_release_requested=True,
        )
        session.add(lease)
        session.flush()
        session.add(
            GuacamoleRevokeOutbox(
                lease_id=lease.id,
                launch_reference=f"remote-launch:{uuid.uuid4()}",
                reason="FORCE_RELEASED",
                status="SUCCEEDED",
                attempts=1,
                next_attempt_at=now,
                delivered_at=now - timedelta(minutes=4),
            )
        )
        session.get(WorkspaceInstance, instance.id).status = WorkspaceInstanceStatus.RELEASING
        session.commit()
        lease_id = lease.id

    with workspace_db() as session:
        caplog.set_level("INFO", logger="app.workspaces.service")
        assert expire_due_leases(session, now=now) == 1

    with workspace_db() as session:
        lease = session.get(WorkspaceLease, lease_id)
        assert lease is not None and lease.status == WorkspaceLeaseStatus.FORCE_RELEASED
        assert (
            session.get(WorkspaceInstance, instance.id).status == WorkspaceInstanceStatus.AVAILABLE
        )
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.object_id == lease_id,
                AuditLog.action == "LEASE_NO_SESSION_RELEASED",
            )
        )
        assert audit is not None
    assert "LEASE_EXPIRY_SCAN" in caplog.text
    assert "finalized_releasing=1" in caplog.text


def test_expiry_scan_logs_zero_candidates(workspace_db, caplog) -> None:
    caplog.set_level("INFO", logger="app.workspaces.service")
    with workspace_db() as session:
        assert expire_due_leases(session, now=utcnow()) == 0
    assert "LEASE_EXPIRY_SCAN" in caplog.text
    assert "candidates=0" in caplog.text
    assert "expired=0" in caplog.text


def test_expiry_keeps_releasing_with_active_session_fail_closed(workspace_db) -> None:
    operator, _admin, environment, instance, _ = _seed(workspace_db)
    now = utcnow()
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASING,
            started_at=now - timedelta(hours=6),
            expected_end_at=now - timedelta(hours=1),
            last_activity_at=now - timedelta(minutes=5),
            release_reason="admin_force_release",
            force_release_requested=True,
        )
        session.add(lease)
        session.flush()
        session.add(
            GuacamoleRevokeOutbox(
                lease_id=lease.id,
                launch_reference=f"remote-launch:{uuid.uuid4()}",
                reason="FORCE_RELEASED",
                status="SUCCEEDED",
                attempts=1,
                next_attempt_at=now,
            )
        )
        session.add(
            RemoteSession(lease_id=lease.id, guacamole_session_id=f"session-{uuid.uuid4()}")
        )
        session.get(WorkspaceInstance, instance.id).status = WorkspaceInstanceStatus.RELEASING
        session.commit()
        lease_id = lease.id

    with workspace_db() as session:
        assert expire_due_leases(session, now=now) == 0
        lease = session.get(WorkspaceLease, lease_id)
        assert lease is not None and lease.status == WorkspaceLeaseStatus.RELEASING
        assert session.get(WorkspaceLeaseSlot, instance.id) is None


def test_expiry_keeps_releasing_when_revoke_is_not_succeeded(workspace_db) -> None:
    operator, _admin, environment, instance, _ = _seed(workspace_db)
    now = utcnow()
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASING,
            started_at=now - timedelta(hours=6),
            expected_end_at=now - timedelta(hours=1),
            last_activity_at=now - timedelta(minutes=5),
            release_reason="admin_force_release",
            force_release_requested=True,
        )
        session.add(lease)
        session.flush()
        session.add(
            GuacamoleRevokeOutbox(
                lease_id=lease.id,
                launch_reference=f"remote-launch:{uuid.uuid4()}",
                reason="FORCE_RELEASED",
                status="RETRYABLE",
                attempts=1,
                next_attempt_at=now,
            )
        )
        session.get(WorkspaceInstance, instance.id).status = WorkspaceInstanceStatus.RELEASING
        session.commit()
        lease_id = lease.id

    with workspace_db() as session:
        assert expire_due_leases(session, now=now) == 0
        lease = session.get(WorkspaceLease, lease_id)
        assert lease is not None and lease.status == WorkspaceLeaseStatus.RELEASING
        assert session.get(WorkspaceLeaseSlot, instance.id) is None


@pytest.mark.parametrize("fact_kind", ["committed_claim", "consumed_claim", "connected_intent"])
def test_expiry_blocks_when_handoff_fact_may_still_be_in_flight(
    workspace_db, fact_kind: str
) -> None:
    operator, _admin, environment, instance, _ = _seed(workspace_db)
    now = utcnow()
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.LEASED,
            started_at=now - timedelta(hours=2),
            expected_end_at=now - timedelta(minutes=1),
        )
        session.add(lease)
        session.flush()
        session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=lease.id))
        session.get(WorkspaceInstance, instance.id).status = WorkspaceInstanceStatus.LEASED
        if fact_kind in {"committed_claim", "consumed_claim"}:
            session.add(
                GuacamoleLaunchClaim(
                    lease_id=lease.id,
                    launch_reference=f"remote-launch:{uuid.uuid4()}",
                    redeem_attempt_id=uuid.uuid4(),
                    operation="INITIAL_REDEEM",
                    state="COMMITTED" if fact_kind == "committed_claim" else "CONSUMED",
                    claim_expires_at=now + timedelta(minutes=5),
                    browser_session_digest="redacted-browser-session-digest",
                )
            )
        else:
            session.add(
                GuacamoleLaunchIntent(
                    lease_id=lease.id,
                    idempotency_key_hash="redacted-idempotency-hash",
                    request_fingerprint="redacted-request-fingerprint",
                    connection_id="redacted-connection-id",
                    launch_reference=f"remote-launch:{uuid.uuid4()}",
                    status=GuacamoleLaunchIntentStatus.CONNECTED,
                    expires_at=now + timedelta(minutes=5),
                )
            )
        session.commit()
        lease_id = lease.id

    with workspace_db() as session:
        assert expire_due_leases(session, now=now) == 0
        lease = session.get(WorkspaceLease, lease_id)
        assert lease is not None and lease.status == WorkspaceLeaseStatus.LEASED
        instance = session.get(WorkspaceInstance, instance.id)
        assert instance is not None and instance.status == WorkspaceInstanceStatus.LEASED
        assert session.get(WorkspaceLeaseSlot, instance.id) is not None
        assert session.scalars(select(GuacamoleRevokeOutbox)).all() == []


def test_expire_rechecks_expected_end_after_lease_lock(workspace_db, monkeypatch) -> None:
    operator, _admin, environment, instance, _ = _seed(workspace_db)
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.LEASED,
            started_at=utcnow() - timedelta(hours=2),
            expected_end_at=utcnow() - timedelta(minutes=1),
        )
        session.add(lease)
        session.flush()
        session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=lease.id))
        instance.status = WorkspaceInstanceStatus.LEASED
        session.commit()
        lease_id = lease.id

    original_locked_lease = workspace_service._locked_lease

    def simulate_renewal_after_snapshot(
        session: Session, candidate_id: uuid.UUID
    ) -> WorkspaceLease:
        candidate = session.get(WorkspaceLease, candidate_id)
        assert candidate is not None
        candidate.expected_end_at = utcnow() + timedelta(hours=1)
        session.flush()
        return original_locked_lease(session, candidate_id)

    monkeypatch.setattr(workspace_service, "_locked_lease", simulate_renewal_after_snapshot)
    with workspace_db() as session:
        assert expire_due_leases(session) == 0
        session.commit()
        lease = session.get(WorkspaceLease, lease_id)
        assert lease is not None
        assert lease.status == WorkspaceLeaseStatus.LEASED
        assert session.get(WorkspaceLeaseSlot, instance.id) is not None


def test_release_with_active_session_waits_in_releasing(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    with _client(workspace_db, user=operator, admin=admin) as client:
        acquired = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={
                "idempotency_key": "active-release-acquire-1",
                "reason": "synthetic active session release",
            },
        )
        lease_id = acquired.json()["id"]
    with workspace_db() as session:
        lease = session.get(WorkspaceLease, uuid.UUID(lease_id))
        assert lease is not None
        lease.status = WorkspaceLeaseStatus.IN_USE
        instance = session.get(WorkspaceInstance, instance.id)
        assert instance is not None
        instance.status = WorkspaceInstanceStatus.IN_USE
        session.add(
            RemoteSession(lease_id=lease.id, guacamole_session_id="synthetic-active-session")
        )
        session.commit()
    with _client(workspace_db, user=operator, admin=admin) as client:
        cannot_maintain_active = client.patch(
            f"/api/v1/workspace-instances/{instance.id}", json={"status": "OFFLINE"}
        )
        assert cannot_maintain_active.status_code == 409
        assert cannot_maintain_active.json()["error"]["code"] == "WORKSPACE_IN_USE"
        releasing = client.post(
            f"/api/v1/leases/{lease_id}/force-release",
            json={"reason": "脱敏强制释放验证", "confirmed": True},
        )
        assert releasing.status_code == 200
        assert releasing.json()["status"] == "RELEASING"
    with workspace_db() as session:
        releasing_lease = session.get(WorkspaceLease, uuid.UUID(lease_id))
        assert releasing_lease is not None and releasing_lease.release_generation is not None
        session.add(
            GuacamoleRevokeOutbox(
                lease_id=releasing_lease.id,
                launch_reference="remote-launch:active-release-worker-witness",
                reason="FORCE_RELEASED",
                status="SUCCEEDED",
                required_for_release=True,
                release_generation=releasing_lease.release_generation,
                next_attempt_at=utcnow(),
                delivered_at=utcnow(),
            )
        )
        session.commit()
    with _client(workspace_db, user=operator, admin=admin) as client:
        blocked = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={
                "idempotency_key": "active-release-competing-1",
                "reason": "synthetic competing request",
            },
        )
        assert blocked.status_code == 409
        assert blocked.json()["error"]["code"] == "WORKSPACE_BUSY"
    with workspace_db() as session:
        active_session = session.scalar(select(RemoteSession))
        assert active_session is not None
        active_session.disconnected_at = utcnow()
        completed = complete_release(session, uuid.UUID(lease_id), actor_user_id=admin.id)
        assert completed.status == WorkspaceLeaseStatus.FORCE_RELEASED
        assert session.get(WorkspaceLeaseSlot, instance.id) is None
    with _client(workspace_db, user=operator, admin=admin) as client:
        acquired_again = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={
                "idempotency_key": "active-release-after-1",
                "reason": "synthetic after cleanup",
            },
        )
        assert acquired_again.status_code == 201


def test_complete_release_ignores_historical_dead_letter_outside_current_fence(
    workspace_db,
) -> None:
    """A previous reconnect cleanup failure must not strand a later release."""

    operator, admin, environment, instance, _ = _seed(workspace_db)
    now = utcnow()
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASING,
            started_at=now - timedelta(hours=1),
            expected_end_at=now + timedelta(hours=1),
            release_generation=3,
            force_release_requested=True,
        )
        session.add(lease)
        session.flush()
        session.add_all(
            [
                GuacamoleRevokeOutbox(
                    lease_id=lease.id,
                    launch_reference="historical-launch",
                    reason="NEW_SESSION_AFTER_DISCONNECT",
                    status="DEAD_LETTER",
                    next_attempt_at=now,
                    required_for_release=False,
                    release_generation=2,
                ),
                GuacamoleRevokeOutbox(
                    lease_id=lease.id,
                    launch_reference="current-release-launch",
                    reason="FORCE_RELEASED",
                    status="SUCCEEDED",
                    next_attempt_at=now,
                    required_for_release=True,
                    release_generation=3,
                    delivered_at=now,
                ),
            ]
        )
        instance.status = WorkspaceInstanceStatus.RELEASING
        session.commit()

    with workspace_db() as session:
        completed = complete_release(session, lease.id, actor_user_id=admin.id)

    assert completed.status == WorkspaceLeaseStatus.FORCE_RELEASED


def test_incomplete_current_release_fence_fails_closed(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    now = utcnow()
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASING,
            started_at=now - timedelta(minutes=20),
            expected_end_at=now + timedelta(hours=1),
            release_generation=12,
            force_release_requested=True,
        )
        instance.status = WorkspaceInstanceStatus.RELEASING
        session.add(lease)
        session.commit()
        lease_id = lease.id

    with workspace_db() as session:
        with pytest.raises(AppError) as error:
            complete_release(session, lease_id, actor_user_id=admin.id)
        assert error.value.code == "GUACAMOLE_REVOKE_PENDING"
        session.rollback()
        pending = session.get(WorkspaceLease, lease_id)
        assert pending is not None and pending.status == WorkspaceLeaseStatus.RELEASING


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


def test_releasing_lease_cannot_reenter_session_states(workspace_db) -> None:
    operator, _admin, environment, instance, _ = _seed(workspace_db)
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASING,
            started_at=utcnow(),
            expected_end_at=utcnow() + timedelta(hours=1),
        )
        session.add(lease)
        session.flush()
        session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=lease.id))
        instance.status = WorkspaceInstanceStatus.RELEASING
        session.commit()
        lease_id = lease.id
    with workspace_db() as session:
        with pytest.raises(AppError, match="Lease cannot enter use"):
            mark_in_use(session, lease_id, actor_user_id=operator.id)
        session.rollback()
        with pytest.raises(AppError, match="can only disconnect"):
            mark_disconnected(session, lease_id, actor_user_id=operator.id)
