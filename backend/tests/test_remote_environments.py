from __future__ import annotations

import uuid
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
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
    WorkspaceLease,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
    WorkspacePool,
    WorkspaceReuseStatus,
    utcnow,
)
from app.main import create_app
from app.workspaces.service import acquire_lease


@pytest.fixture
def remote_context() -> Generator[tuple[sessionmaker[Session], Hospital, User, User], None, None]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    hospital = Hospital(
        id=uuid.uuid4(),
        external_hospital_id="hospital-redacted-1",
        feishu_record_id="rec-redacted-1",
        name="脱敏医院-接口",
        region="测试区域",
        source_status="ACTIVE",
        enabled=True,
    )
    operator = User(
        id=uuid.uuid4(),
        feishu_user_id="ou-redacted-operator",
        name="脱敏运维",
        role=UserRole.OPERATOR,
    )
    admin = User(
        id=uuid.uuid4(),
        feishu_user_id="ou-redacted-admin",
        name="脱敏管理员",
        role=UserRole.ADMIN,
    )
    with factory() as session:
        session.add_all([hospital, operator, admin])
        session.commit()
    try:
        yield factory, hospital, operator, admin
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def _client(factory: sessionmaker[Session], *, user: User, admin: User | None = None) -> TestClient:
    application = create_app()

    def override_db() -> Generator[Session, None, None]:
        with factory() as session:
            yield session

    application.dependency_overrides[get_db] = override_db
    application.dependency_overrides[get_current_user] = lambda: user
    if admin is not None:
        application.dependency_overrides[require_admin] = lambda: admin
    else:

        def forbidden_admin() -> User:
            raise AppError("FORBIDDEN", "Administrator permission required", status_code=403)

        application.dependency_overrides[require_admin] = forbidden_admin
    return TestClient(application)


def _payload(hospital_id: uuid.UUID, **overrides: object) -> dict[str, object]:
    result: dict[str, object] = {
        "hospital_id": str(hospital_id),
        "name": "生产远程环境",
        "environment_type": "PRODUCTION",
        "vpn_vendor": "脱敏厂商",
        "vpn_auth_type": "MANUAL",
        "vpn_entry": "https://redacted.invalid/vpn",
        "bastion_url": "https://redacted.invalid/bastion",
        "workspace_policy": "DEDICATED",
        "status": "CONFIGURING",
        "instructions": "脱敏说明",
    }
    result.update(overrides)
    return result


def test_operator_occupancy_summary_is_redacted_and_pool_is_capacity_only(remote_context) -> None:
    factory, hospital, operator, admin = remote_context
    other = User(
        id=uuid.uuid4(),
        feishu_user_id="ou-redacted-other",
        name="另一位运维",
        role=UserRole.OPERATOR,
    )
    now = utcnow()
    with factory() as session:
        session.add(other)
        dedicated = RemoteEnvironment(
            hospital_id=hospital.id,
            name="专属占用环境",
            environment_type=EnvironmentType.PRODUCTION,
            workspace_policy=WorkspacePolicy.DEDICATED,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        pool = WorkspacePool(
            name="脱敏共享池",
            compatibility_key="shared-compatibility",
            enabled=True,
        )
        pooled = RemoteEnvironment(
            hospital_id=hospital.id,
            name="共享容量环境",
            environment_type=EnvironmentType.TEST,
            workspace_policy=WorkspacePolicy.POOL,
            workspace_pool=pool,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        session.add_all([dedicated, pooled])
        session.flush()
        dedicated_instance = WorkspaceInstance(
            dedicated_environment_id=dedicated.id,
            proxmox_node="redacted-node",
            proxmox_vm_id=3101,
            vm_name="redacted-dedicated",
            guacamole_connection_id="redacted-dedicated-connection",
            status=WorkspaceInstanceStatus.LEASED,
            proxmox_status=ProxmoxStatus.RUNNING,
            proxmox_last_synced_at=now,
        )
        pooled_instance = WorkspaceInstance(
            pool_id=pool.id,
            proxmox_node="redacted-node",
            proxmox_vm_id=3102,
            vm_name="redacted-pooled",
            compatibility_key="shared-compatibility",
            guacamole_connection_id="redacted-pooled-connection",
            status=WorkspaceInstanceStatus.AVAILABLE,
            proxmox_status=ProxmoxStatus.RUNNING,
            proxmox_last_synced_at=now,
        )
        session.add_all([dedicated_instance, pooled_instance])
        session.flush()
        session.add(
            WorkspaceLease(
                workspace_instance_id=dedicated_instance.id,
                remote_environment_id=dedicated.id,
                user_id=operator.id,
                status=WorkspaceLeaseStatus.IN_USE,
                reason="脱敏占用摘要测试",
                started_at=now - timedelta(minutes=20),
                expected_end_at=now + timedelta(hours=2),
            )
        )
        session.commit()

    with _client(factory, user=operator, admin=admin) as own_client:
        own = own_client.get(f"/api/v1/hospitals/{hospital.id}")
    with _client(factory, user=other, admin=admin) as other_client:
        other_view = other_client.get(f"/api/v1/hospitals/{hospital.id}")

    assert own.status_code == 200
    own_items = {item["name"]: item for item in own.json()["remote_environments"]}
    own_occupancy = own_items["专属占用环境"]["occupancy"]
    assert own_occupancy["state"] == "SELF"
    assert own_occupancy["is_self"] is True
    assert own_occupancy["display_name"] == "你"
    assert own_occupancy["phase"] == "连接中"
    assert own_occupancy["expected_end_at"].endswith("Z")
    pool_occupancy = own_items["共享容量环境"]["occupancy"]
    assert pool_occupancy["state"] == "CAPACITY"
    assert pool_occupancy["capacity_total"] == 1
    assert pool_occupancy["capacity_available"] == 1
    assert "lease_id" not in own_occupancy
    assert "user_id" not in own_occupancy
    assert "connection_id" not in own_occupancy

    assert other_view.status_code == 200
    other_items = {item["name"]: item for item in other_view.json()["remote_environments"]}
    other_occupancy = other_items["专属占用环境"]["occupancy"]
    assert other_occupancy["state"] == "OCCUPIED"
    assert other_occupancy["is_self"] is False
    assert other_occupancy["display_name"] == "脱敏运维"
    assert "lease_id" not in other_occupancy
    assert "user_id" not in other_occupancy


def test_admin_detail_and_list_are_safe_and_filterable(remote_context) -> None:
    factory, hospital, operator, admin = remote_context
    disabled_hospital = Hospital(
        id=uuid.uuid4(),
        external_hospital_id="hospital-redacted-disabled",
        feishu_record_id="rec-redacted-disabled",
        name="脱敏医院-已停用",
        region="测试区域",
        source_status="DISABLED",
        enabled=False,
    )
    with factory() as session:
        session.add(disabled_hospital)
        session.add_all(
            [
                RemoteEnvironment(
                    hospital_id=hospital.id,
                    name="已启用环境",
                    environment_type=EnvironmentType.PRODUCTION,
                    workspace_policy=WorkspacePolicy.DEDICATED,
                    status=RemoteEnvironmentStatus.ENABLED,
                    vpn_entry="https://redacted.invalid/vpn",
                    bastion_url="https://redacted.invalid/bastion",
                ),
                RemoteEnvironment(
                    hospital_id=hospital.id,
                    name="维护环境",
                    environment_type=EnvironmentType.TEST,
                    workspace_policy=WorkspacePolicy.DEDICATED,
                    status=RemoteEnvironmentStatus.MAINTENANCE,
                ),
            ]
        )
        session.add(
            RemoteEnvironment(
                hospital_id=disabled_hospital.id,
                name="已停用环境",
                environment_type=EnvironmentType.PRODUCTION,
                workspace_policy=WorkspacePolicy.DEDICATED,
                status=RemoteEnvironmentStatus.ENABLED,
            )
        )
        session.commit()

    with _client(factory, user=admin, admin=admin) as client:
        detail = client.get(f"/api/v1/hospitals/{hospital.id}")
        assert detail.status_code == 200
        body = detail.json()
        assert body["freshness"]["server_time"].endswith("Z")
        assert body["freshness"]["last_successful_refresh_at"].endswith("Z")
        assert body["freshness"]["data_updated_at"].endswith("Z")
        assert {item["name"] for item in body["remote_environments"]} == {
            "已启用环境",
            "维护环境",
        }
        assert body["remote_environments"][0]["vpn_entry_configured"] is True
        assert body["remote_environments"][0]["bastion_configured"] is True
        assert "https://redacted.invalid" not in detail.text
        assert '"vpn_entry":' not in detail.text
        assert '"bastion_url":' not in detail.text

        filtered = client.get(
            "/api/v1/remote-environments",
            params={"hospital_id": str(hospital.id), "status": "MAINTENANCE"},
        )
        assert filtered.status_code == 200
        assert [item["name"] for item in filtered.json()] == ["维护环境"]

    with _client(factory, user=operator, admin=admin) as client:
        hospitals = client.get("/api/v1/hospitals")
        assert hospitals.status_code == 200
        assert hospitals.json()["freshness"]["server_time"].endswith("Z")
        assert "脱敏医院-已停用" not in {item["name"] for item in hospitals.json()["items"]}
        assert client.get(f"/api/v1/hospitals/{disabled_hospital.id}").status_code == 404
        response = client.get(
            "/api/v1/remote-environments", params={"hospital_id": str(hospital.id)}
        )
        assert response.status_code == 200
        assert [item["name"] for item in response.json()] == ["已启用环境"]


def test_remote_environment_list_uses_bounded_batch_evaluation(remote_context) -> None:
    factory, hospital, _operator, admin = remote_context
    with factory() as session:
        for index in range(8):
            environment = RemoteEnvironment(
                id=uuid.uuid4(),
                hospital_id=hospital.id,
                name=f"脱敏批量环境-{index}",
                environment_type=EnvironmentType.TEST,
                workspace_policy=WorkspacePolicy.DEDICATED,
                status=RemoteEnvironmentStatus.ENABLED,
            )
            session.add(
                WorkspaceInstance(
                    id=uuid.uuid4(),
                    dedicated_environment=environment,
                    proxmox_node="redacted-node",
                    proxmox_vm_id=1900 + index,
                    vm_name=f"脱敏批量工作空间-{index}",
                    guacamole_connection_id=f"connection-redacted-1900-{index}",
                    status=WorkspaceInstanceStatus.AVAILABLE,
                    reuse_status=WorkspaceReuseStatus.READY,
                    proxmox_status=ProxmoxStatus.RUNNING,
                    proxmox_last_synced_at=utcnow(),
                )
            )
        session.commit()

    engine = factory.kw["bind"]
    select_statements: list[str] = []

    def count_selects(_conn, _cursor, statement: str, _parameters, _context, _executemany) -> None:
        if statement.lstrip().upper().startswith("SELECT"):
            select_statements.append(statement)

    event.listen(engine, "before_cursor_execute", count_selects)
    try:
        with _client(factory, user=admin, admin=admin) as client:
            response = client.get("/api/v1/remote-environments", params={"limit": 100})
            assert response.status_code == 200
            assert len(response.json()) == 8
    finally:
        event.remove(engine, "before_cursor_execute", count_selects)

    # One list query plus bounded environment/hospital/member/fact reads.  A
    # per-environment evaluator would issue dozens of SELECTs for this fixture.
    assert len(select_statements) <= 10


def test_admin_environment_list_has_server_filters_counts_and_member_names(remote_context) -> None:
    factory, hospital, _operator, admin = remote_context
    with factory() as session:
        for index in range(12):
            environment = RemoteEnvironment(
                id=uuid.uuid4(),
                hospital_id=hospital.id,
                name=f"B资源环境-{index:02d}",
                environment_type=EnvironmentType.TEST,
                workspace_policy=WorkspacePolicy.DEDICATED,
                status=(
                    RemoteEnvironmentStatus.ENABLED
                    if index % 2 == 0
                    else RemoteEnvironmentStatus.MAINTENANCE
                ),
            )
            session.add(environment)
            if index == 0:
                session.flush()
                session.add(
                    WorkspaceInstance(
                        dedicated_environment_id=environment.id,
                        proxmox_node="redacted-node",
                        proxmox_vm_id=4100,
                        vm_name="B工作空间-00",
                        guacamole_connection_id="connection-redacted-b-00",
                        status=WorkspaceInstanceStatus.AVAILABLE,
                        reuse_status=WorkspaceReuseStatus.READY,
                        proxmox_status=ProxmoxStatus.RUNNING,
                        proxmox_last_synced_at=utcnow(),
                    )
                )
        session.commit()

    with _client(factory, user=admin, admin=admin) as client:
        page = client.get(
            "/api/v1/remote-environments",
            params={"offset": 2, "limit": 3, "include_freshness": "true"},
        )
        assert page.status_code == 200
        body = page.json()
        assert body["total"] == 12
        assert body["offset"] == 2
        assert body["limit"] == 3
        assert len(body["items"]) == 3
        assert body["items"][0]["name"] == "B资源环境-02"

        filtered = client.get(
            "/api/v1/remote-environments",
            params={
                "name": "B资源环境",
                "status": "MAINTENANCE",
                "include_freshness": "true",
            },
        )
        assert filtered.status_code == 200
        filtered_body = filtered.json()
        assert filtered_body["total"] == 6
        assert [item["name"] for item in filtered_body["items"]] == [
            "B资源环境-01",
            "B资源环境-03",
            "B资源环境-05",
            "B资源环境-07",
            "B资源环境-09",
            "B资源环境-11",
        ]

        member = client.get(
            "/api/v1/remote-environments",
            params={"name": "B资源环境-00", "include_freshness": "true"},
        )
        assert member.status_code == 200
        member_item = member.json()["items"][0]
        assert member_item["status_category"] == "AVAILABLE"
        assert member_item["evaluation"]["members"][0]["workspace_name"] == "B工作空间-00"


def test_admin_create_patch_audit_and_write_only_fields(remote_context) -> None:
    factory, hospital, operator, admin = remote_context
    with _client(factory, user=admin, admin=admin) as client:
        created = client.post("/api/v1/remote-environments", json=_payload(hospital.id))
        assert created.status_code == 201
        body = created.json()
        environment_id = body["id"]
        assert body["vpn_entry_configured"] is True
        assert body["bastion_configured"] is True
        assert "https://redacted.invalid" not in created.text

        patched = client.patch(
            f"/api/v1/remote-environments/{environment_id}",
            json={"name": "生产远程环境-修改", "status": "MAINTENANCE"},
        )
        assert patched.status_code == 200
        assert patched.json()["name"] == "生产远程环境-修改"
        assert patched.json()["status"] == "MAINTENANCE"
        assert patched.json()["vpn_entry_configured"] is True

    with factory() as session:
        audit = list(
            session.scalars(
                select(AuditLog).where(AuditLog.object_type == "REMOTE_ENVIRONMENT")
            ).all()
        )
        assert {item.action for item in audit} == {
            "REMOTE_ENVIRONMENT_CREATED",
            "REMOTE_ENVIRONMENT_UPDATED",
        }
        assert all("redacted.invalid" not in str(item.change_summary) for item in audit)


def test_environment_enable_requires_a_safe_resource_member(remote_context) -> None:
    factory, hospital, _operator, admin = remote_context
    with _client(factory, user=admin, admin=admin) as client:
        created = client.post("/api/v1/remote-environments", json=_payload(hospital.id))
        assert created.status_code == 201
        environment_id = created.json()["id"]

        blocked = client.patch(
            f"/api/v1/remote-environments/{environment_id}",
            json={"status": "ENABLED"},
        )
        assert blocked.status_code == 409
        assert blocked.json()["error"]["code"] == "REMOTE_ENVIRONMENT_NOT_READY"

    with factory() as session:
        instance = WorkspaceInstance(
            id=uuid.uuid4(),
            dedicated_environment_id=uuid.UUID(environment_id),
            proxmox_node="redacted-node",
            proxmox_vm_id=1801,
            vm_name="脱敏工作空间",
            guacamole_connection_id="connection-redacted-1801",
            status=WorkspaceInstanceStatus.AVAILABLE,
            reuse_status=WorkspaceReuseStatus.READY,
            proxmox_status=ProxmoxStatus.RUNNING,
            proxmox_last_synced_at=utcnow(),
        )
        session.add(instance)
        session.commit()

    with _client(factory, user=admin, admin=admin) as client:
        enabled = client.patch(
            f"/api/v1/remote-environments/{environment_id}",
            json={"status": "ENABLED"},
        )
        assert enabled.status_code == 200
        body = enabled.json()
        assert body["status"] == "ENABLED"
        assert body["computed_state"] == "READY"
        assert body["requestable"] is True
        assert body["evaluation"]["safe_member_count"] == 1


def test_environment_rebinding_rejects_active_facts_on_old_members(remote_context) -> None:
    factory, hospital, operator, admin = remote_context
    with factory() as session:
        pool = WorkspacePool(
            id=uuid.uuid4(),
            name="脱敏共享池-重绑定",
            pool_type="SHARED",
            enabled=True,
            compatibility_key="compat-redacted-rebinding",
        )
        environment = RemoteEnvironment(
            id=uuid.uuid4(),
            hospital_id=hospital.id,
            name="脱敏活动专属环境",
            environment_type=EnvironmentType.PRODUCTION,
            workspace_policy=WorkspacePolicy.DEDICATED,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        instance = WorkspaceInstance(
            id=uuid.uuid4(),
            dedicated_environment_id=environment.id,
            proxmox_node="redacted-node",
            proxmox_vm_id=1810,
            vm_name="脱敏活动专属工作空间",
            guacamole_connection_id="connection-redacted-1810",
            status=WorkspaceInstanceStatus.LEASED,
            reuse_status=WorkspaceReuseStatus.READY,
            proxmox_status=ProxmoxStatus.RUNNING,
            proxmox_last_synced_at=utcnow(),
        )
        lease = WorkspaceLease(
            id=uuid.uuid4(),
            workspace_instance=instance,
            remote_environment=environment,
            user=operator,
            status=WorkspaceLeaseStatus.LEASED,
            started_at=utcnow(),
            expected_end_at=utcnow() + timedelta(hours=1),
        )
        session.add_all([pool, environment, instance, lease])
        session.flush()
        session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=lease.id))
        session.commit()

    with _client(factory, user=admin, admin=admin) as client:
        response = client.patch(
            f"/api/v1/remote-environments/{environment.id}",
            json={
                "workspace_policy": "POOL",
                "workspace_pool_id": str(pool.id),
            },
        )
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "WORKSPACE_IN_USE"

    with factory() as session:
        stored = session.get(RemoteEnvironment, environment.id)
        assert stored is not None
        assert stored.workspace_policy == WorkspacePolicy.DEDICATED
        assert stored.workspace_pool_id is None
        assert session.get(WorkspaceLeaseSlot, instance.id) is not None


def test_enabled_external_fault_is_visible_to_admin_but_redacted_for_operator(
    remote_context,
) -> None:
    factory, hospital, operator, admin = remote_context
    with factory() as session:
        environment = RemoteEnvironment(
            id=uuid.uuid4(),
            hospital_id=hospital.id,
            name="脱敏动态故障环境",
            environment_type=EnvironmentType.PRODUCTION,
            workspace_policy=WorkspacePolicy.DEDICATED,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        instance = WorkspaceInstance(
            id=uuid.uuid4(),
            dedicated_environment_id=environment.id,
            proxmox_node="redacted-node",
            proxmox_vm_id=1802,
            vm_name="脱敏状态异常工作空间",
            guacamole_connection_id="connection-redacted-1802",
            status=WorkspaceInstanceStatus.AVAILABLE,
            reuse_status=WorkspaceReuseStatus.READY,
            proxmox_status=ProxmoxStatus.STOPPED,
            proxmox_last_synced_at=utcnow(),
        )
        session.add_all([environment, instance])
        session.commit()

        with pytest.raises(AppError) as error:
            acquire_lease(
                session,
                environment_id=environment.id,
                user_id=operator.id,
                reason="脱敏动态状态验证",
                idempotency_key="fe012-dynamic-fault",
            )
        assert error.value.code == "VM_EXTERNAL_STATUS_UNSAFE"

    with _client(factory, user=admin, admin=admin) as client:
        response = client.get(
            "/api/v1/remote-environments",
            params={"hospital_id": str(hospital.id)},
        )
        assert response.status_code == 200
        body = response.json()[0]
        assert body["status"] == "ENABLED"
        assert body["computed_state"] == "UNAVAILABLE"
        assert body["status_category"] == "STALE_STATUS"
        assert body["requestable"] is False
        assert body["availability_error_code"] == "VM_EXTERNAL_STATUS_UNSAFE"
        assert body["availability_message"] == "工作空间状态待确认，请稍后重试。"
        assert body["evaluation"]["reason_codes"]
        assert "INSTANCE_PROXMOX_NOT_RUNNING" in body["evaluation"]["reason_codes"]
        assert (
            body["evaluation"]["members"][0]["workspace_name"]
            == "脱敏状态异常工作空间"
        )

    with _client(factory, user=operator, admin=admin) as client:
        response = client.get(
            "/api/v1/remote-environments",
            params={"hospital_id": str(hospital.id)},
        )
        assert response.status_code == 200
        body = response.json()[0]
        assert body["status"] == "ENABLED"
        assert body["computed_state"] == "UNAVAILABLE"
        assert body["status_category"] == "STALE_STATUS"
        assert body["requestable"] is False
        assert body["availability_error_code"] == "VM_EXTERNAL_STATUS_UNSAFE"
        assert body["availability_message"] == "工作空间状态待确认，请稍后重试。"
        assert body["evaluation"] is None
        assert str(instance.id) not in response.text


def test_reuse_pending_status_category_is_separate_from_configuration_and_filters(
    remote_context,
) -> None:
    factory, hospital, _operator, admin = remote_context
    now = utcnow()
    with factory() as session:
        reuse_only = RemoteEnvironment(
            hospital_id=hospital.id,
            name="复用待检查环境",
            environment_type=EnvironmentType.TEST,
            workspace_policy=WorkspacePolicy.DEDICATED,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        reuse_and_stale = RemoteEnvironment(
            hospital_id=hospital.id,
            name="复用状态过期环境",
            environment_type=EnvironmentType.TEST,
            workspace_policy=WorkspacePolicy.DEDICATED,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        reuse_and_config = RemoteEnvironment(
            hospital_id=hospital.id,
            name="复用配置异常环境",
            environment_type=EnvironmentType.TEST,
            workspace_policy=WorkspacePolicy.DEDICATED,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        session.add_all([reuse_only, reuse_and_stale, reuse_and_config])
        session.flush()
        session.add_all(
            [
                WorkspaceInstance(
                    dedicated_environment_id=reuse_only.id,
                    proxmox_node="redacted-node",
                    proxmox_vm_id=4901,
                    vm_name="复用待检查工作空间",
                    guacamole_connection_id="connection-redacted-4901",
                    status=WorkspaceInstanceStatus.AVAILABLE,
                    reuse_status=WorkspaceReuseStatus.CLEANUP_REQUIRED,
                    proxmox_status=ProxmoxStatus.RUNNING,
                    proxmox_last_synced_at=now,
                ),
                WorkspaceInstance(
                    dedicated_environment_id=reuse_and_stale.id,
                    proxmox_node="redacted-node",
                    proxmox_vm_id=4902,
                    vm_name="复用过期工作空间",
                    guacamole_connection_id="connection-redacted-4902",
                    status=WorkspaceInstanceStatus.AVAILABLE,
                    reuse_status=WorkspaceReuseStatus.CLEANUP_REQUIRED,
                    proxmox_status=ProxmoxStatus.STOPPED,
                    proxmox_last_synced_at=now,
                ),
                WorkspaceInstance(
                    dedicated_environment_id=reuse_and_config.id,
                    proxmox_node="",
                    proxmox_vm_id=4903,
                    vm_name="复用配置工作空间",
                    guacamole_connection_id="",
                    status=WorkspaceInstanceStatus.AVAILABLE,
                    reuse_status=WorkspaceReuseStatus.CLEANUP_REQUIRED,
                    proxmox_status=ProxmoxStatus.RUNNING,
                    proxmox_last_synced_at=now,
                ),
            ]
        )
        session.commit()

    with _client(factory, user=admin, admin=admin) as client:
        response = client.get(
            "/api/v1/remote-environments",
            params={"status": "ENABLED", "include_freshness": "true"},
        )
        assert response.status_code == 200
        items = {item["name"]: item for item in response.json()["items"]}
        assert response.json()["total"] == 3
        assert items["复用待检查环境"]["status_category"] == "REUSE_PENDING"
        assert items["复用状态过期环境"]["status_category"] == "REUSE_PENDING"
        assert items["复用配置异常环境"]["status_category"] == "CONFIGURATION_ERROR"
        assert items["复用待检查环境"]["computed_state"] == "CONFIGURATION_ERROR"
        assert "INSTANCE_REUSE_NOT_READY" in items["复用待检查环境"]["evaluation"]["reason_codes"]

        lifecycle_filter = client.get(
            "/api/v1/remote-environments",
            params={
                "name": "复用待检查",
                "status": "MAINTENANCE",
                "include_freshness": "true",
            },
        )
        assert lifecycle_filter.status_code == 200
        assert lifecycle_filter.json()["total"] == 0


def test_validation_conflict_pool_and_operator_permissions(remote_context) -> None:
    factory, hospital, operator, admin = remote_context
    with _client(factory, user=admin, admin=admin) as client:
        first = client.post("/api/v1/remote-environments", json=_payload(hospital.id))
        assert first.status_code == 201
        duplicate = client.post("/api/v1/remote-environments", json=_payload(hospital.id))
        assert duplicate.status_code == 409
        assert duplicate.json()["error"]["code"] == "REMOTE_ENVIRONMENT_CONFLICT"

        missing_pool = client.post(
            "/api/v1/remote-environments",
            json=_payload(hospital.id, name="共享环境", workspace_policy="POOL"),
        )
        assert missing_pool.status_code == 422
        assert missing_pool.json()["error"]["code"] == "WORKSPACE_POOL_INVALID"

        different_hospital = uuid.uuid4()
        changed = client.patch(
            f"/api/v1/remote-environments/{first.json()['id']}",
            json={"hospital_id": str(different_hospital)},
        )
        assert changed.status_code == 422
        assert changed.json()["error"]["code"] == "VALIDATION_ERROR"

        null_status = client.patch(
            f"/api/v1/remote-environments/{first.json()['id']}",
            json={"status": None},
        )
        assert null_status.status_code == 422
        assert null_status.json()["error"]["code"] == "VALIDATION_ERROR"

    with _client(factory, user=operator) as client:
        denied_create = client.post("/api/v1/remote-environments", json=_payload(hospital.id))
        assert denied_create.status_code == 403
        assert denied_create.json()["error"]["code"] == "FORBIDDEN"

        denied_patch = client.patch(
            f"/api/v1/remote-environments/{uuid.uuid4()}",
            json={"name": "不应写入"},
        )
        assert denied_patch.status_code == 403
        assert denied_patch.json()["error"]["code"] == "FORBIDDEN"


def test_pool_assignment_requires_enabled_existing_pool(remote_context) -> None:
    factory, hospital, _operator, admin = remote_context
    with factory() as session:
        disabled_pool = WorkspacePool(
            name="脱敏禁用池", pool_type="SHARED", enabled=False, compatibility_key="脱敏"
        )
        session.add(disabled_pool)
        session.commit()
        pool_id = disabled_pool.id

    with _client(factory, user=admin, admin=admin) as client:
        response = client.post(
            "/api/v1/remote-environments",
            json=_payload(
                hospital.id,
                name="共享环境",
                workspace_policy="POOL",
                workspace_pool_id=str(pool_id),
            ),
        )
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "WORKSPACE_POOL_INVALID"


def test_cors_allows_patch_for_frontend_configuration(remote_context) -> None:
    factory, _hospital, _operator, admin = remote_context
    with _client(factory, user=admin, admin=admin) as client:
        response = client.options(
            "/api/v1/remote-environments/redacted-id",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "PATCH",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        assert response.status_code == 200
        assert "PATCH" in response.headers["access-control-allow-methods"]


def test_validation_error_does_not_echo_write_only_values(remote_context) -> None:
    factory, hospital, _operator, admin = remote_context
    secret_url = "https://redacted.invalid/" + ("x" * 600)
    with _client(factory, user=admin, admin=admin) as client:
        response = client.post(
            "/api/v1/remote-environments",
            json=_payload(hospital.id, vpn_entry=secret_url),
        )
        assert response.status_code == 422
        assert secret_url not in response.text
        assert "redacted.invalid" not in response.text


def test_unsynced_hospital_is_not_readable_or_configurable(remote_context) -> None:
    factory, _hospital, _operator, admin = remote_context
    manual_hospital = Hospital(
        id=uuid.uuid4(),
        external_hospital_id="manual-hospital-redacted",
        feishu_record_id=None,
        name="脱敏手工医院",
        source_status="ACTIVE",
        enabled=True,
    )
    with factory() as session:
        session.add(manual_hospital)
        session.commit()

    with _client(factory, user=admin, admin=admin) as client:
        detail = client.get(f"/api/v1/hospitals/{manual_hospital.id}")
        assert detail.status_code == 404
        assert detail.json()["error"]["code"] == "REMOTE_ENVIRONMENT_NOT_FOUND"
        listing = client.get(
            "/api/v1/remote-environments", params={"hospital_id": str(manual_hospital.id)}
        )
        assert listing.status_code == 404
        assert listing.json()["error"]["code"] == "REMOTE_ENVIRONMENT_NOT_FOUND"
        create = client.post("/api/v1/remote-environments", json=_payload(manual_hospital.id))
        assert create.status_code == 404
        assert create.json()["error"]["code"] == "REMOTE_ENVIRONMENT_NOT_FOUND"


def test_concurrent_same_name_api_writes_have_one_winner(tmp_path) -> None:
    database_file = tmp_path / "remote-environment-concurrency.sqlite3"
    engine = create_engine(
        f"sqlite:///{database_file}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    hospital = Hospital(
        id=uuid.uuid4(),
        external_hospital_id="concurrent-hospital-redacted",
        feishu_record_id="concurrent-record-redacted",
        name="脱敏并发医院",
        source_status="ACTIVE",
        enabled=True,
    )
    admin = User(
        id=uuid.uuid4(),
        feishu_user_id="concurrent-admin-redacted",
        name="脱敏并发管理员",
        role=UserRole.ADMIN,
    )
    with factory() as session:
        session.add_all([hospital, admin])
        session.commit()

    def write(client: TestClient) -> int:
        return client.post(
            "/api/v1/remote-environments",
            json=_payload(hospital.id, name="并发环境"),
        ).status_code

    try:
        with (
            _client(factory, user=admin, admin=admin) as first_client,
            _client(factory, user=admin, admin=admin) as second_client,
            ThreadPoolExecutor(max_workers=2) as executor,
        ):
            statuses = list(executor.map(write, [first_client, second_client]))
        assert sorted(statuses) == [201, 409]
        with factory() as session:
            assert session.query(RemoteEnvironment).count() == 1
            assert session.query(AuditLog).count() == 1
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()
