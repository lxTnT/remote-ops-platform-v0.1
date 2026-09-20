from __future__ import annotations

import uuid
from collections.abc import Generator
from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.auth import get_current_user, require_admin
from app.api.dependencies import get_db
from app.db.base import Base
from app.db.models import (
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
    WorkspaceReuseStatus,
    utcnow,
)
from app.main import create_app


def _client(factory: sessionmaker[Session], *, admin: User) -> TestClient:
    application = create_app()

    def override_db() -> Generator[Session, None, None]:
        with factory() as session:
            yield session

    application.dependency_overrides[get_db] = override_db
    application.dependency_overrides[get_current_user] = lambda: admin
    application.dependency_overrides[require_admin] = lambda: admin
    return TestClient(application)


def test_remote_environment_get_keeps_summary_and_never_calls_provider(monkeypatch) -> None:
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    hospital = Hospital(
        id=uuid.uuid4(),
        external_hospital_id="fe01220-get-hospital",
        feishu_record_id="fe01220-get-record",
        name="脱敏 GET 医院",
        source_status="ACTIVE",
        enabled=True,
    )
    admin = User(
        id=uuid.uuid4(),
        feishu_user_id="fe01220-get-admin",
        name="脱敏管理员",
        role=UserRole.ADMIN,
    )
    try:
        now = utcnow()
        with factory() as session:
            pool = WorkspacePool(
                id=uuid.uuid4(),
                name="脱敏 GET 共享池",
                pool_type="SHARED",
                compatibility_key="get-compatible",
                enabled=True,
            )
            pooled = RemoteEnvironment(
                id=uuid.uuid4(),
                hospital=hospital,
                name="脱敏 GET 共享环境",
                environment_type=EnvironmentType.TEST,
                workspace_policy=WorkspacePolicy.POOL,
                workspace_pool=pool,
                status=RemoteEnvironmentStatus.ENABLED,
            )
            dedicated = RemoteEnvironment(
                id=uuid.uuid4(),
                hospital=hospital,
                name="脱敏 GET 专属环境",
                environment_type=EnvironmentType.TEST,
                workspace_policy=WorkspacePolicy.DEDICATED,
                status=RemoteEnvironmentStatus.ENABLED,
            )
            stale_instance = WorkspaceInstance(
                id=uuid.uuid4(),
                pool=pool,
                proxmox_node="get-node",
                proxmox_vm_id=2201,
                vm_name="脱敏 GET 工作空间",
                compatibility_key="get-compatible",
                status=WorkspaceInstanceStatus.AVAILABLE,
                reuse_status=WorkspaceReuseStatus.READY,
                guacamole_connection_id="get-connection",
                proxmox_status=ProxmoxStatus.RUNNING,
                proxmox_last_synced_at=now - timedelta(hours=1),
            )
            session.add_all([hospital, admin, pool, pooled, dedicated, stale_instance])
            session.commit()

        provider_calls: list[tuple[str, int]] = []

        def unexpected_provider_call(*args: object, **kwargs: object) -> object:
            del kwargs
            provider_calls.append((str(args[1]), int(args[2])))
            raise AssertionError("GET availability must not call Proxmox")

        monkeypatch.setattr(
            "app.proxmox.provider.HttpProxmoxProvider.get_vm_status",
            unexpected_provider_call,
        )
        with _client(factory, admin=admin) as client:
            response = client.get(
                "/api/v1/remote-environments",
                params={"hospital_id": str(hospital.id), "include_freshness": "true"},
            )
            hospital_response = client.get(f"/api/v1/hospitals/{hospital.id}")

        assert response.status_code == 200
        assert hospital_response.status_code == 200
        body = response.json()
        assert body["total"] == 2
        items = {item["name"]: item for item in body["items"]}

        pooled_item = items["脱敏 GET 共享环境"]
        assert pooled_item["availability_summary"] == {
            "schema_version": 1,
            "state": "PENDING_UPDATE",
            "observation_state": "PENDING_UPDATE",
            "reason_codes": ["INSTANCE_PROXMOX_STALE", "ENVIRONMENT_NO_SAFE_MEMBER"],
            "capacity_confirmed_available": 0,
            "capacity_unknown": 1,
            "capacity_unavailable": 0,
            "capacity_total": 1,
            "capacity_state": "UNKNOWN",
            "last_success_at": stale_instance.proxmox_last_synced_at.isoformat(),
            "last_attempt_at": stale_instance.proxmox_last_synced_at.isoformat(),
        }
        assert pooled_item["occupancy"]["state"] == "CAPACITY"
        assert pooled_item["occupancy"]["capacity_total"] == 1
        assert pooled_item["occupancy"]["capacity_available"] == 0
        assert isinstance(pooled_item["evaluation"]["member_count"], int)
        assert isinstance(pooled_item["evaluation"]["safe_member_count"], int)

        dedicated_item = items["脱敏 GET 专属环境"]
        assert dedicated_item["availability_summary"]["capacity_state"] == "EXACT"
        assert dedicated_item["availability_summary"]["capacity_total"] == 0
        assert dedicated_item["occupancy"]["state"] == "UNKNOWN"
        assert dedicated_item["occupancy"]["capacity_total"] is None
        assert dedicated_item["occupancy"]["capacity_available"] is None
        hospital_items = {
            item["name"]: item for item in hospital_response.json()["remote_environments"]
        }
        assert hospital_items["脱敏 GET 共享环境"]["availability_summary"]["state"] == (
            "PENDING_UPDATE"
        )
        assert hospital_items["脱敏 GET 共享环境"]["availability_summary"]["capacity_state"] == (
            "UNKNOWN"
        )
        assert provider_calls == []
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()
