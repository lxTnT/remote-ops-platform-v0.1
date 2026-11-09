from __future__ import annotations

import uuid
from collections.abc import Generator
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.auth import get_current_user, require_admin
from app.api.dependencies import get_db
from app.api.errors import AppError
from app.db.base import Base
from app.db.models import (
    AuditLog,
    EnvironmentType,
    Hospital,
    ProxmoxStatus,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    User,
    UserRole,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspacePolicy,
    WorkspacePool,
    utcnow,
)
from app.main import create_app
from app.workspaces.registration import pool_configuration_version


@pytest.fixture
def fe009_context() -> Generator[tuple[sessionmaker[Session], User, User, uuid.UUID], None, None]:
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    operator = User(
        id=uuid.uuid4(),
        feishu_user_id="fe009-operator-redacted",
        name="脱敏操作员",
        role=UserRole.OPERATOR,
    )
    admin = User(
        id=uuid.uuid4(),
        feishu_user_id="fe009-admin-redacted",
        name="脱敏管理员",
        role=UserRole.ADMIN,
    )
    hospital = Hospital(
        id=uuid.uuid4(),
        external_hospital_id="fe009-hospital-redacted",
        feishu_record_id="fe009-record-redacted",
        name="脱敏医院",
        source_status="ACTIVE",
        enabled=True,
    )
    with factory() as session:
        session.add_all([operator, admin, hospital])
        session.commit()
        hospital_id = hospital.id

    def client_for(user: User, admin_user: User | None = None) -> TestClient:
        application = create_app()

        def override_db() -> Generator[Session, None, None]:
            with factory() as session:
                yield session

        application.dependency_overrides[get_db] = override_db
        application.dependency_overrides[get_current_user] = lambda: user
        if admin_user is not None:
            application.dependency_overrides[require_admin] = lambda: admin_user
        else:

            def forbidden_admin() -> User:
                raise AppError("FORBIDDEN", "Administrator permission required", 403)

            application.dependency_overrides[require_admin] = forbidden_admin
        return TestClient(application)

    # The fixture exposes clients through the factory attribute to keep the
    # database and permission seams explicit without adding a test-only API.
    factory.client_for = client_for  # type: ignore[attr-defined]
    try:
        yield factory, operator, admin, hospital_id
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def _client(factory: sessionmaker[Session], user: User, admin: User | None = None) -> TestClient:
    return factory.client_for(user, admin)  # type: ignore[attr-defined]


def test_pool_api_is_admin_only_safe_and_defaults_disabled(fe009_context) -> None:
    factory, operator, admin, _hospital_id = fe009_context
    with _client(factory, operator) as client:
        denied = client.get("/api/v1/workspace-pools")
        assert denied.status_code == 403

    with _client(factory, admin, admin) as client:
        created = client.post(
            "/api/v1/workspace-pools",
            json={"name": "脱敏共享池", "compatibility_key": "secret-compatible"},
        )
        assert created.status_code == 201
        body = created.json()
        assert body["enabled"] is False
        assert body["pool_type"] == "SHARED"
        assert body["compatibility_configured"] is True
        assert body["member_count"] == 0
        assert body["ready_member_count"] == 0
        assert "compatibility_key" not in body


def test_legacy_empty_pool_can_be_filled_once_with_opaque_configuration_version(
    fe009_context,
) -> None:
    factory, _operator, admin, _hospital_id = fe009_context
    with _client(factory, admin, admin) as client:
        created = client.post("/api/v1/workspace-pools", json={"name": "脱敏旧空池"})
        assert created.status_code == 201
        before = created.json()
        assert before["compatibility_configured"] is False
        assert len(before["pool_config_version"]) == 64

        filled = client.patch(
            f"/api/v1/workspace-pools/{before['id']}",
            json={
                "fill_missing_compatibility": True,
                "compatibility_key": "pool-compatible",
            },
        )
        assert filled.status_code == 200
        after = filled.json()
        assert after["compatibility_configured"] is True
        assert after["pool_config_version"] != before["pool_config_version"]
        assert "compatibility_key" not in after

        repeated = client.patch(
            f"/api/v1/workspace-pools/{before['id']}",
            json={
                "fill_missing_compatibility": True,
                "compatibility_key": "other-compatible",
            },
        )
        assert repeated.status_code == 409
        assert repeated.json()["error"]["code"] == "WORKSPACE_POOL_CONFIGURATION_CHANGED"


def test_refresh_aware_resource_collections_return_freshness_for_empty_lists(
    fe009_context,
) -> None:
    factory, _operator, admin, _hospital_id = fe009_context
    with _client(factory, admin, admin) as client:
        for path in (
            "/api/v1/workspace-pools",
            "/api/v1/workspace-instances",
            "/api/v1/remote-environments",
        ):
            response = client.get(path, params={"include_freshness": "true"})
            assert response.status_code == 200
            body = response.json()
            assert body["items"] == []
            assert body["freshness"]["data_updated_at"] is None
            assert body["freshness"]["server_time"].endswith("Z")
            assert body["freshness"]["last_successful_refresh_at"].endswith("Z")

        # Existing clients that do not opt into the refresh contract retain
        # the historical array response shape.
        legacy = client.get("/api/v1/workspace-instances")
        assert legacy.status_code == 200
        assert legacy.json() == []


def test_disabled_pool_can_prepare_member_but_cannot_be_enabled_without_ready_member(
    fe009_context,
) -> None:
    factory, _operator, admin, _hospital_id = fe009_context
    with _client(factory, admin, admin) as client:
        pool = client.post(
            "/api/v1/workspace-pools", json={"name": "脱敏准备池", "compatibility_key": "compat"}
        ).json()
        instance = client.post(
            "/api/v1/workspace-instances",
            json={
                "pool_id": pool["id"],
                "proxmox_node": "redacted-node",
                "proxmox_vm_id": 9001,
                "vm_name": "redacted-vm",
                "compatibility_key": "compat",
            },
        )
        assert instance.status_code == 201
        assert instance.json()["reuse_status"] == "CLEANUP_REQUIRED"
        not_ready = client.patch(f"/api/v1/workspace-pools/{pool['id']}", json={"enabled": True})
        assert not_ready.status_code == 409
        assert not_ready.json()["error"]["code"] == "WORKSPACE_POOL_NOT_READY"


def test_instance_dedicated_binding_rejects_pool_environment(fe009_context) -> None:
    factory, _operator, admin, hospital_id = fe009_context
    with factory() as session:
        pool = WorkspacePool(
            id=uuid.uuid4(),
            name="脱敏策略池",
            pool_type="SHARED",
            compatibility_key="compat",
            enabled=True,
        )
        pool_environment = RemoteEnvironment(
            id=uuid.uuid4(),
            hospital_id=hospital_id,
            name="脱敏池环境",
            environment_type=EnvironmentType.PRODUCTION,
            workspace_policy=WorkspacePolicy.POOL,
            workspace_pool_id=pool.id,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        session.add_all([pool, pool_environment])
        session.commit()
        environment_id = pool_environment.id

    with _client(factory, admin, admin) as client:
        response = client.post(
            "/api/v1/workspace-instances",
            json={
                "dedicated_environment_id": str(environment_id),
                "proxmox_node": "redacted-node",
                "proxmox_vm_id": 9005,
                "vm_name": "redacted-vm-5",
            },
        )
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "WORKSPACE_ASSIGNMENT_INVALID"


def test_reuse_verification_is_idempotent_and_unlocks_pool_member(fe009_context) -> None:
    factory, _operator, admin, _hospital_id = fe009_context
    with factory() as session:
        pool = WorkspacePool(
            id=uuid.uuid4(),
            name="脱敏验证池",
            pool_type="SHARED",
            compatibility_key="compat",
            enabled=False,
        )
        instance = WorkspaceInstance(
            id=uuid.uuid4(),
            pool_id=pool.id,
            proxmox_node="redacted-node",
            proxmox_vm_id=9002,
            vm_name="redacted-vm-2",
            compatibility_key="compat",
            status=WorkspaceInstanceStatus.MAINTENANCE,
            proxmox_status=ProxmoxStatus.RUNNING,
            proxmox_last_synced_at=utcnow(),
        )
        session.add_all([pool, instance])
        session.commit()
        pool_id, instance_id = pool.id, instance.id

    with _client(factory, admin, admin) as client:
        verified = client.post(
            f"/api/v1/workspace-instances/{instance_id}/reuse-verifications",
            json={"idempotency_key": "reuse-redacted-1", "confirmed": True},
        )
        assert verified.status_code == 200
        assert verified.json()["reuse_status"] == "READY"
        assert verified.json()["reuse_verified_at"]
        repeated = client.post(
            f"/api/v1/workspace-instances/{instance_id}/reuse-verifications",
            json={"idempotency_key": "reuse-redacted-1", "confirmed": True},
        )
        assert repeated.status_code == 200
        assert repeated.json()["reuse_verified_at"] == verified.json()["reuse_verified_at"]
        enabled = client.patch(f"/api/v1/workspace-pools/{pool_id}", json={"enabled": True})
        assert enabled.status_code == 200
        assert enabled.json()["ready_member_count"] == 1


def test_instance_rebind_rejects_active_lease_facts(fe009_context) -> None:
    factory, operator, admin, hospital_id = fe009_context
    with factory() as session:
        dedicated = RemoteEnvironment(
            id=uuid.uuid4(),
            hospital_id=hospital_id,
            name="脱敏专用环境",
            environment_type=EnvironmentType.PRODUCTION,
            workspace_policy=WorkspacePolicy.DEDICATED,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        pool = WorkspacePool(
            id=uuid.uuid4(), name="脱敏重绑定池", pool_type="SHARED", compatibility_key="compat"
        )
        instance = WorkspaceInstance(
            id=uuid.uuid4(),
            dedicated_environment_id=dedicated.id,
            proxmox_node="redacted-node",
            proxmox_vm_id=9003,
            vm_name="redacted-vm-3",
            status=WorkspaceInstanceStatus.AVAILABLE,
        )
        session.add_all([dedicated, pool, instance])
        session.commit()
        instance_id, pool_id = instance.id, pool.id
        from app.db.models import WorkspaceLease, WorkspaceLeaseSlot, WorkspaceLeaseStatus

        lease = WorkspaceLease(
            workspace_instance_id=instance_id,
            remote_environment_id=dedicated.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.LEASED,
            started_at=utcnow(),
            expected_end_at=utcnow() + timedelta(hours=1),
        )
        session.add(lease)
        session.flush()
        session.add(WorkspaceLeaseSlot(workspace_instance_id=instance_id, lease_id=lease.id))
        session.commit()

    with _client(factory, admin, admin) as client:
        for payload in (
            {"pool_id": str(pool_id), "compatibility_key": "compat"},
            {"proxmox_node": "redacted-node-rebind"},
            {"proxmox_vm_id": 9004},
            {"guacamole_connection_id": "connection-rebind"},
            {"compatibility_key": "compat-rebind"},
        ):
            response = client.patch(
                f"/api/v1/workspace-instances/{instance_id}",
                json=payload,
            )
            assert response.status_code == 409
            assert response.json()["error"]["code"] == "WORKSPACE_IN_USE"


def test_instance_patch_preserves_protected_nulls_and_audits_only_replacements(
    fe009_context,
) -> None:
    factory, _operator, admin, hospital_id = fe009_context
    with factory() as session:
        environment = RemoteEnvironment(
            id=uuid.uuid4(),
            hospital_id=hospital_id,
            name="脱敏三态环境",
            environment_type=EnvironmentType.PRODUCTION,
            workspace_policy=WorkspacePolicy.DEDICATED,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        instance = WorkspaceInstance(
            id=uuid.uuid4(),
            dedicated_environment_id=environment.id,
            proxmox_node="redacted-node-before",
            proxmox_vm_id=9010,
            vm_name="redacted-vm-before",
            compatibility_key="compat-before",
            vm_ip="192.0.2.10",
            guacamole_connection_id="connection-before",
            status=WorkspaceInstanceStatus.AVAILABLE,
        )
        session.add_all([environment, instance])
        session.commit()
        instance_id = instance.id

    with _client(factory, admin, admin) as client:
        omitted = client.patch(
            f"/api/v1/workspace-instances/{instance_id}",
            json={"vm_name": "redacted-vm-omitted-fields"},
        )
        assert omitted.status_code == 200

        explicit_null = client.patch(
            f"/api/v1/workspace-instances/{instance_id}",
            json={
                "compatibility_key": None,
                "vm_ip": None,
                "guacamole_connection_id": None,
            },
        )
        assert explicit_null.status_code == 200

        replacement = client.patch(
            f"/api/v1/workspace-instances/{instance_id}",
            json={
                "compatibility_key": "compat-after",
                "vm_ip": "192.0.2.11",
                "guacamole_connection_id": "connection-after",
            },
        )
        assert replacement.status_code == 200

    with factory() as session:
        stored = session.get(WorkspaceInstance, instance_id)
        assert stored is not None
        assert stored.vm_name == "redacted-vm-omitted-fields"
        assert stored.compatibility_key == "compat-after"
        assert stored.vm_ip == "192.0.2.11"
        assert stored.guacamole_connection_id == "connection-after"

        audit_rows = session.scalars(
            select(AuditLog)
            .where(
                AuditLog.object_type == "WORKSPACE_INSTANCE",
                AuditLog.object_id == instance_id,
                AuditLog.action == "WORKSPACE_INSTANCE_UPDATED",
            )
            .order_by(AuditLog.occurred_at)
        ).all()
        assert len(audit_rows) == 2
        assert audit_rows[0].change_summary == {"fields": ["vm_name"]}
        assert audit_rows[1].change_summary == {
            "fields": ["compatibility_key", "guacamole_connection_id", "vm_ip"]
        }


@pytest.mark.parametrize("field", ["proxmox_node", "proxmox_vm_id", "vm_name"])
def test_instance_patch_rejects_explicit_null_for_required_fields(
    fe009_context, field: str
) -> None:
    factory, _operator, admin, hospital_id = fe009_context
    with factory() as session:
        environment = RemoteEnvironment(
            id=uuid.uuid4(),
            hospital_id=hospital_id,
            name="脱敏必填环境",
            environment_type=EnvironmentType.PRODUCTION,
            workspace_policy=WorkspacePolicy.DEDICATED,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        instance = WorkspaceInstance(
            id=uuid.uuid4(),
            dedicated_environment_id=environment.id,
            proxmox_node="redacted-node-required",
            proxmox_vm_id=9011,
            vm_name="redacted-vm-required",
            status=WorkspaceInstanceStatus.AVAILABLE,
        )
        session.add_all([environment, instance])
        session.commit()
        instance_id = instance.id

    with _client(factory, admin, admin) as client:
        response = client.patch(
            f"/api/v1/workspace-instances/{instance_id}",
            json={field: None},
        )
        assert response.status_code == 422

    with factory() as session:
        stored = session.get(WorkspaceInstance, instance_id)
        assert stored is not None
        assert stored.proxmox_node == "redacted-node-required"
        assert stored.proxmox_vm_id == 9011
        assert stored.vm_name == "redacted-vm-required"


@pytest.mark.parametrize("field", ["compatibility_key", "vm_ip", "guacamole_connection_id"])
@pytest.mark.parametrize("blank_value", ["", "   "])
def test_instance_patch_preserves_blank_protected_fields_without_audit(
    fe009_context, field: str, blank_value: str
) -> None:
    factory, _operator, admin, hospital_id = fe009_context
    original_values = {
        "compatibility_key": "compat-before-blank",
        "vm_ip": "192.0.2.20",
        "guacamole_connection_id": "connection-before-blank",
    }
    with factory() as session:
        environment = RemoteEnvironment(
            id=uuid.uuid4(),
            hospital_id=hospital_id,
            name="脱敏空白保护环境",
            environment_type=EnvironmentType.PRODUCTION,
            workspace_policy=WorkspacePolicy.DEDICATED,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        instance = WorkspaceInstance(
            id=uuid.uuid4(),
            dedicated_environment_id=environment.id,
            proxmox_node="redacted-node-blank",
            proxmox_vm_id=9012,
            vm_name="redacted-vm-blank",
            compatibility_key=original_values["compatibility_key"],
            vm_ip=original_values["vm_ip"],
            guacamole_connection_id=original_values["guacamole_connection_id"],
            status=WorkspaceInstanceStatus.AVAILABLE,
        )
        session.add_all([environment, instance])
        session.commit()
        instance_id = instance.id

    with _client(factory, admin, admin) as client:
        response = client.patch(
            f"/api/v1/workspace-instances/{instance_id}",
            json={field: blank_value},
        )
        assert response.status_code == 200

    with factory() as session:
        stored = session.get(WorkspaceInstance, instance_id)
        assert stored is not None
        assert getattr(stored, field) == original_values[field]
        audit_rows = session.scalars(
            select(AuditLog).where(
                AuditLog.object_type == "WORKSPACE_INSTANCE",
                AuditLog.object_id == instance_id,
                AuditLog.action == "WORKSPACE_INSTANCE_UPDATED",
            )
        ).all()
        assert audit_rows == []


@pytest.mark.parametrize("field", ["compatibility_key", "vm_ip", "guacamole_connection_id"])
@pytest.mark.parametrize("invalid_value", [123, {"unexpected": "object"}])
def test_instance_patch_rejects_non_string_protected_fields_with_422(
    fe009_context, field: str, invalid_value: object
) -> None:
    factory, _operator, admin, hospital_id = fe009_context
    original_values = {
        "compatibility_key": "compat-before-type",
        "vm_ip": "192.0.2.30",
        "guacamole_connection_id": "connection-before-type",
    }
    with factory() as session:
        environment = RemoteEnvironment(
            id=uuid.uuid4(),
            hospital_id=hospital_id,
            name="脱敏类型保护环境",
            environment_type=EnvironmentType.PRODUCTION,
            workspace_policy=WorkspacePolicy.DEDICATED,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        instance = WorkspaceInstance(
            id=uuid.uuid4(),
            dedicated_environment_id=environment.id,
            proxmox_node="redacted-node-type",
            proxmox_vm_id=9014,
            vm_name="redacted-vm-type",
            compatibility_key=original_values["compatibility_key"],
            vm_ip=original_values["vm_ip"],
            guacamole_connection_id=original_values["guacamole_connection_id"],
            status=WorkspaceInstanceStatus.AVAILABLE,
        )
        session.add_all([environment, instance])
        session.commit()
        instance_id = instance.id

    with _client(factory, admin, admin) as client:
        response = client.patch(
            f"/api/v1/workspace-instances/{instance_id}",
            json={field: invalid_value},
        )
        assert response.status_code == 422

    with factory() as session:
        stored = session.get(WorkspaceInstance, instance_id)
        assert stored is not None
        assert getattr(stored, field) == original_values[field]
        audit_rows = session.scalars(
            select(AuditLog).where(
                AuditLog.object_type == "WORKSPACE_INSTANCE",
                AuditLog.object_id == instance_id,
                AuditLog.action == "WORKSPACE_INSTANCE_UPDATED",
            )
        ).all()
        assert audit_rows == []


def test_pool_patch_preserves_protected_null_blank_and_audits_replacement(fe009_context) -> None:
    factory, _operator, admin, _hospital_id = fe009_context
    with _client(factory, admin, admin) as client:
        created = client.post(
            "/api/v1/workspace-pools",
            json={"name": "脱敏池三态", "compatibility_key": "pool-before"},
        )
        assert created.status_code == 201
        pool_id = created.json()["id"]

        for value in [None, "", "   "]:
            preserved = client.patch(
                f"/api/v1/workspace-pools/{pool_id}",
                json={"compatibility_key": value},
            )
            assert preserved.status_code == 200
            assert preserved.json()["compatibility_configured"] is True

        replaced = client.patch(
            f"/api/v1/workspace-pools/{pool_id}",
            json={"compatibility_key": "pool-after"},
        )
        assert replaced.status_code == 200
        assert replaced.json()["compatibility_configured"] is True

    with factory() as session:
        pool = session.get(WorkspacePool, uuid.UUID(pool_id))
        assert pool is not None
        assert pool.compatibility_key == "pool-after"
        audit_rows = session.scalars(
            select(AuditLog)
            .where(
                AuditLog.object_type == "WORKSPACE_POOL",
                AuditLog.object_id == pool.id,
                AuditLog.action == "WORKSPACE_POOL_UPDATED",
            )
            .order_by(AuditLog.occurred_at)
        ).all()
        assert len(audit_rows) == 1
        assert audit_rows[0].change_summary == {"fields": ["compatibility_key"]}


@pytest.mark.parametrize("invalid_value", [123, {"unexpected": "object"}])
def test_pool_patch_rejects_non_string_compatibility_key_with_422(
    fe009_context, invalid_value: object
) -> None:
    factory, _operator, admin, _hospital_id = fe009_context
    with _client(factory, admin, admin) as client:
        created = client.post(
            "/api/v1/workspace-pools",
            json={"name": "脱敏池类型保护", "compatibility_key": "pool-before-type"},
        )
        assert created.status_code == 201
        pool_id = created.json()["id"]

        response = client.patch(
            f"/api/v1/workspace-pools/{pool_id}",
            json={"compatibility_key": invalid_value},
        )
        assert response.status_code == 422

    with factory() as session:
        pool = session.get(WorkspacePool, uuid.UUID(pool_id))
        assert pool is not None
        assert pool.compatibility_key == "pool-before-type"
        audit_rows = session.scalars(
            select(AuditLog).where(
                AuditLog.object_type == "WORKSPACE_POOL",
                AuditLog.object_id == pool.id,
                AuditLog.action == "WORKSPACE_POOL_UPDATED",
            )
        ).all()
        assert audit_rows == []


def test_pool_patch_keeps_member_lock_for_non_empty_replacement(fe009_context) -> None:
    factory, _operator, admin, _hospital_id = fe009_context
    with _client(factory, admin, admin) as client:
        created = client.post(
            "/api/v1/workspace-pools",
            json={"name": "脱敏池成员锁", "compatibility_key": "pool-locked"},
        )
        assert created.status_code == 201
        pool_id = created.json()["id"]
        member = client.post(
            "/api/v1/workspace-instances",
            json={
                "pool_id": pool_id,
                "proxmox_node": "redacted-node-pool-lock",
                "proxmox_vm_id": 9013,
                "vm_name": "redacted-vm-pool-lock",
                "compatibility_key": "pool-locked",
            },
        )
        assert member.status_code == 201

        for value in [None, "", "   "]:
            preserved = client.patch(
                f"/api/v1/workspace-pools/{pool_id}",
                json={"compatibility_key": value},
            )
            assert preserved.status_code == 200

        locked = client.patch(
            f"/api/v1/workspace-pools/{pool_id}",
            json={"compatibility_key": "pool-replacement-blocked"},
        )
        assert locked.status_code == 409
        assert locked.json()["error"]["code"] == "WORKSPACE_POOL_COMPATIBILITY_LOCKED"


def test_pool_release_auto_verifies_before_reallocation(fe009_context) -> None:
    factory, operator, admin, hospital_id = fe009_context
    with factory() as session:
        pool = WorkspacePool(
            id=uuid.uuid4(),
            name="脱敏分配池",
            pool_type="SHARED",
            compatibility_key="compat",
            enabled=True,
        )
        environment = RemoteEnvironment(
            id=uuid.uuid4(),
            hospital_id=hospital_id,
            name="脱敏共享环境",
            environment_type=EnvironmentType.PRODUCTION,
            workspace_policy=WorkspacePolicy.POOL,
            workspace_pool_id=pool.id,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        instance = WorkspaceInstance(
            id=uuid.uuid4(),
            pool_id=pool.id,
            proxmox_node="redacted-node",
            proxmox_vm_id=9004,
            vm_name="redacted-vm-4",
            guacamole_connection_id="guac-pool-release",
            compatibility_key="compat",
            status=WorkspaceInstanceStatus.AVAILABLE,
            proxmox_status=ProxmoxStatus.RUNNING,
            proxmox_last_synced_at=utcnow(),
        )
        environment_id = environment.id
        session.add_all([pool, environment, instance])
        session.commit()

    with _client(factory, operator, admin) as client:
        acquired = client.post(
            f"/api/v1/remote-environments/{environment_id}/leases",
            json={"idempotency_key": "pool-release-a", "reason": "脱敏池验证"},
        )
        assert acquired.status_code == 201
        lease_id = acquired.json()["id"]
        released = client.post(f"/api/v1/leases/{lease_id}/release", json={})
        assert released.status_code == 200
        acquired_again = client.post(
            f"/api/v1/remote-environments/{environment_id}/leases",
            json={"idempotency_key": "pool-release-b", "reason": "复用后申请"},
        )
        assert acquired_again.status_code == 201
