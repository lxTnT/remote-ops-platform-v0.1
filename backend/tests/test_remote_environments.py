from __future__ import annotations

import uuid
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.auth import get_current_user, require_admin
from app.api.dependencies import get_db
from app.api.errors import AppError
from app.api.remote_environments import build_occupancy_summaries
from app.auth.hospital_access import access_group_name_key
from app.core.config import get_settings
from app.db.base import Base
from app.db.models import (
    AccessGroup,
    AccessGroupMember,
    AuditLog,
    EnvironmentType,
    Hospital,
    HospitalAccessGrant,
    ProxmoxStatus,
    RemoteEnvironment,
    RemoteEnvironmentAsset,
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
    WorkspaceReuseStatus,
    utcnow,
)
from app.main import create_app
from app.proxmox.provider import FakeProxmoxProvider, ProxmoxVmSnapshot
from app.workspaces.assets import (
    WINDOWS_ASSET_INVENTORY_KEY,
    WINDOWS_ASSET_INVENTORY_POOL_ID,
    ensure_windows_asset_inventory,
)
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


@pytest.mark.parametrize("fact", ["slot", "session", "none"])
def test_unknown_lease_status_is_fail_closed_in_environment_and_hospital(
    remote_context, fact: str
) -> None:
    factory, hospital, operator, admin = remote_context
    environment = _seed_unknown_occupancy(factory, hospital, operator, fact=fact)

    with _client(factory, user=admin, admin=admin) as client:
        response = client.get(
            "/api/v1/remote-environments",
            params={"hospital_id": str(hospital.id)},
        )
        detail = client.get(f"/api/v1/hospitals/{hospital.id}")

    assert response.status_code == 200
    assert detail.status_code == 200
    item = next(item for item in response.json() if item["id"] == str(environment.id))
    detail_item = next(
        item for item in detail.json()["remote_environments"] if item["id"] == str(environment.id)
    )
    for body in (item, detail_item):
        assert body["occupancy"]["state"] == "UNKNOWN"
        assert body["status_category"] == "UNKNOWN"
        assert "FUTURE_STATE" not in str(body)
        assert "未知状态占用合成夹具" not in str(body)
        assert body["occupancy"].get("display_name") is None


@pytest.mark.parametrize("policy", [WorkspacePolicy.DEDICATED, WorkspacePolicy.POOL])
def test_terminal_lease_with_activity_fact_is_fail_closed(remote_context, policy) -> None:
    factory, hospital, operator, admin = remote_context
    environment = _seed_unknown_occupancy(
        factory,
        hospital,
        operator,
        fact="slot",
        policy=policy,
        raw_status=WorkspaceLeaseStatus.RELEASED.value,
    )
    with _client(factory, user=admin, admin=admin) as client:
        response = client.get(
            "/api/v1/remote-environments",
            params={"hospital_id": str(hospital.id)},
        )
    assert response.status_code == 200
    item = next(item for item in response.json() if item["id"] == str(environment.id))
    assert item["occupancy"]["state"] == "UNKNOWN"
    assert item["status_category"] == "UNKNOWN"


@pytest.mark.parametrize("policy", [WorkspacePolicy.DEDICATED, WorkspacePolicy.POOL])
def test_terminal_lease_without_activity_is_excluded_from_occupancy(remote_context, policy) -> None:
    factory, hospital, operator, admin = remote_context
    environment = _seed_unknown_occupancy(
        factory,
        hospital,
        operator,
        fact="none",
        policy=policy,
        raw_status=WorkspaceLeaseStatus.RELEASED.value,
    )
    with _client(factory, user=admin, admin=admin) as client:
        response = client.get(
            "/api/v1/remote-environments",
            params={"hospital_id": str(hospital.id)},
        )
    assert response.status_code == 200
    item = next(item for item in response.json() if item["id"] == str(environment.id))
    assert item["occupancy"]["state"] == (
        "CAPACITY" if policy == WorkspacePolicy.POOL else "AVAILABLE"
    )


def test_unknown_pool_and_conflicting_facts_remain_fail_closed(remote_context) -> None:
    factory, hospital, operator, admin = remote_context
    unknown_pool = _seed_unknown_occupancy(
        factory, hospital, operator, fact="none", policy=WorkspacePolicy.POOL
    )
    conflicting = _seed_unknown_occupancy(factory, hospital, operator, fact="none", conflict=True)
    with _client(factory, user=admin, admin=admin) as client:
        response = client.get(
            "/api/v1/remote-environments",
            params={"hospital_id": str(hospital.id)},
        )
    assert response.status_code == 200
    items = {item["id"]: item for item in response.json()}
    assert items[str(unknown_pool.id)]["occupancy"]["state"] == "UNKNOWN"
    assert items[str(unknown_pool.id)]["status_category"] == "UNKNOWN"
    assert items[str(conflicting.id)]["occupancy"]["state"] == "UNKNOWN"
    assert items[str(conflicting.id)]["status_category"] == "UNKNOWN"


@pytest.mark.parametrize("raw_status", [None, "FUTURE_STATE"])
def test_occupancy_scalar_boundary_treats_null_and_unknown_as_unknown(
    raw_status: str | None,
) -> None:
    environment = RemoteEnvironment(id=uuid.uuid4(), workspace_policy=WorkspacePolicy.DEDICATED)
    lease_id = uuid.uuid4()
    viewer_id = uuid.uuid4()

    class _Result:
        def all(self) -> list[tuple[object, ...]]:
            now = utcnow()
            return [(lease_id, environment.id, viewer_id, raw_status, now, now, None)]

    class _Session:
        query: object | None = None

        def execute(self, query: object) -> _Result:
            self.query = query
            return _Result()

    result = build_occupancy_summaries(
        _Session(),  # type: ignore[arg-type]
        [environment],
        {environment.id: None},  # type: ignore[dict-item]
        viewer_user_id=viewer_id,
    )
    assert result[environment.id].state == "UNKNOWN"


def test_occupancy_outer_join_keeps_missing_user_fact() -> None:
    environment = RemoteEnvironment(id=uuid.uuid4(), workspace_policy=WorkspacePolicy.DEDICATED)
    viewer_id = uuid.uuid4()

    class _Result:
        def all(self) -> list[tuple[object, ...]]:
            now = utcnow()
            return [(uuid.uuid4(), environment.id, uuid.uuid4(), "LEASED", now, now, None)]

    class _Session:
        query: object | None = None

        def execute(self, query: object) -> _Result:
            self.query = query
            return _Result()

    fake_session = _Session()
    result = build_occupancy_summaries(
        fake_session,  # type: ignore[arg-type]
        [environment],
        {environment.id: None},  # type: ignore[dict-item]
        viewer_user_id=viewer_id,
    )
    assert result[environment.id].state == "OCCUPIED"
    assert result[environment.id].display_name is None
    assert fake_session.query is not None
    assert "LEFT OUTER JOIN USERS" in str(fake_session.query).upper()


def test_lease_schema_requires_status_and_user_foreign_key() -> None:
    lease_table = WorkspaceLease.__table__
    assert lease_table.c.status.nullable is False
    assert lease_table.c.user_id.nullable is False
    user_foreign_keys = [
        foreign_key
        for foreign_key in lease_table.c.user_id.foreign_keys
        if foreign_key.target_fullname.endswith("users.id")
    ]
    assert len(user_foreign_keys) == 1
    assert user_foreign_keys[0].ondelete == "RESTRICT"


def test_admin_environment_options_are_bounded_literal_and_no_store(remote_context) -> None:
    factory, hospital, _operator, admin = remote_context
    other_hospital = Hospital(
        id=uuid.uuid4(),
        external_hospital_id="hospital-redacted-2",
        feishu_record_id="rec-redacted-2",
        name="脱敏医院-第二家",
    )
    with factory() as session:
        session.add(other_hospital)
        environments = [
            RemoteEnvironment(
                id=uuid.uuid4(),
                hospital_id=hospital.id,
                name="字面百分号%环境",
                environment_type=EnvironmentType.TEST,
                workspace_policy=WorkspacePolicy.DEDICATED,
                status=RemoteEnvironmentStatus.MAINTENANCE,
            ),
            RemoteEnvironment(
                id=uuid.uuid4(),
                hospital_id=hospital.id,
                name="禁用维护环境",
                environment_type=EnvironmentType.PRODUCTION,
                workspace_policy=WorkspacePolicy.DEDICATED,
                status=RemoteEnvironmentStatus.DISABLED,
            ),
            RemoteEnvironment(
                id=uuid.uuid4(),
                hospital_id=hospital.id,
                name="字面下划线_环境",
                environment_type=EnvironmentType.TEST,
                workspace_policy=WorkspacePolicy.DEDICATED,
                status=RemoteEnvironmentStatus.ENABLED,
            ),
            RemoteEnvironment(
                id=uuid.uuid4(),
                hospital_id=hospital.id,
                name="字面反斜线\\环境",
                environment_type=EnvironmentType.TEST,
                workspace_policy=WorkspacePolicy.DEDICATED,
                status=RemoteEnvironmentStatus.ENABLED,
            ),
            RemoteEnvironment(
                id=uuid.uuid4(),
                hospital_id=other_hospital.id,
                name="禁用维护环境",
                environment_type=EnvironmentType.TEST,
                workspace_policy=WorkspacePolicy.DEDICATED,
                status=RemoteEnvironmentStatus.ENABLED,
                vpn_entry="https://redacted.invalid/fe013m-private-entry",
            ),
        ]
        session.add_all(environments)
        session.commit()
        first_id, second_id = environments[0].id, environments[1].id
        same_name_id = environments[-1].id

    with _client(factory, user=admin, admin=admin) as client:
        literal = client.get("/api/v1/admin/remote-environment-options", params={"name": "%"})
        literal_underscore = client.get(
            "/api/v1/admin/remote-environment-options", params={"name": "_"}
        )
        literal_backslash = client.get(
            "/api/v1/admin/remote-environment-options", params={"name": "\\"}
        )
        by_id = client.get(
            "/api/v1/admin/remote-environment-options",
            params=[
                ("ids", str(first_id)),
                ("ids", str(first_id)),
                ("ids", str(second_id)),
                ("ids", str(same_name_id)),
                ("ids", str(uuid.uuid4())),
                ("limit", "1"),
            ],
        )
        invalid = client.get(
            "/api/v1/admin/remote-environment-options",
            params={"ids": str(first_id), "name": "环境"},
        )
        named = client.get(
            "/api/v1/admin/remote-environment-options", params={"name": "环境", "limit": "1"}
        )
        wizard_page = client.get(
            "/api/v1/admin/remote-environment-options", params={"offset": "0", "limit": "50"}
        )

    assert literal.status_code == 200
    assert literal.headers["cache-control"] == "no-store"
    assert [item["id"] for item in literal.json()["items"]] == [str(first_id)]
    assert [item["name"] for item in literal_underscore.json()["items"]] == ["字面下划线_环境"]
    assert [item["name"] for item in literal_backslash.json()["items"]] == ["字面反斜线\\环境"]
    assert by_id.status_code == 200
    options = {item["id"]: item for item in by_id.json()["items"]}
    assert set(options) == {str(first_id), str(second_id), str(same_name_id)}
    assert by_id.json()["total"] == 3
    assert by_id.json()["limit"] == 50
    assert options[str(second_id)]["name"] == options[str(same_name_id)]["name"]
    assert options[str(second_id)]["hospital_name"] == hospital.name
    assert options[str(same_name_id)]["hospital_name"] == other_hospital.name
    assert options[str(same_name_id)]["hospital_id"] == str(other_hospital.id)
    assert "fe013m-private-entry" not in by_id.text
    assert set(options[str(same_name_id)]) == {
        "id",
        "name",
        "hospital_id",
        "hospital_name",
        "status",
        "workspace_policy",
    }
    assert invalid.status_code == 422
    assert named.status_code == 200
    assert named.json()["total"] >= len(named.json()["items"])
    assert wizard_page.status_code == 200
    assert wizard_page.json()["limit"] == 50
    assert {str(first_id), str(second_id)} <= {item["id"] for item in wizard_page.json()["items"]}


@pytest.mark.parametrize(
    "query",
    [
        {"limit": "0"},
        {"limit": "51"},
        {"limit": "100"},
        {"offset": "-1"},
        {"offset": "100001"},
        {"ids": "not-a-uuid"},
    ],
)
def test_admin_environment_options_rejects_bounds_and_invalid_ids(remote_context, query) -> None:
    factory, _hospital, _operator, admin = remote_context
    with _client(factory, user=admin, admin=admin) as client:
        response = client.get("/api/v1/admin/remote-environment-options", params=query)
    assert response.status_code == 422


def test_admin_environment_options_enforces_auth_and_does_not_evaluate(
    remote_context, monkeypatch
) -> None:
    factory, hospital, operator, admin = remote_context
    evaluate = Mock(side_effect=AssertionError("options endpoint called evaluator"))
    monkeypatch.setattr("app.api.remote_environments.evaluate_remote_environments", evaluate)
    with _client(factory, user=operator) as client:
        forbidden = client.get("/api/v1/admin/remote-environment-options")
    anonymous_app = create_app()

    def override_db() -> Generator[Session, None, None]:
        with factory() as session:
            yield session

    anonymous_app.dependency_overrides[get_db] = override_db
    with TestClient(anonymous_app) as client:
        anonymous = client.get("/api/v1/admin/remote-environment-options")
    with _client(factory, user=admin, admin=admin) as client:
        allowed = client.get(
            "/api/v1/admin/remote-environment-options", params={"name": hospital.name}
        )
    assert forbidden.status_code == 403
    assert anonymous.status_code == 401
    assert allowed.status_code == 200
    assert evaluate.call_count == 0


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


def test_hospital_scope_applies_before_catalog_totals_and_environment_evaluation(
    remote_context, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.api import remote_environments, sync

    factory, allowed, operator, admin = remote_context
    with factory() as session:
        denied = Hospital(
            id=uuid.uuid4(),
            external_hospital_id="fixture-denied-hospital",
            feishu_record_id="fixture-denied-record",
            name="A-Scoped hidden hospital",
            enabled=True,
        )
        empty = Hospital(
            id=uuid.uuid4(),
            external_hospital_id="fixture-retired-hospital",
            feishu_record_id="fixture-retired-record",
            name="B-Scoped retired hospital",
            enabled=False,
        )
        session.add_all([denied, empty])
        for hospital, name in (
            (denied, "A-Hidden env"),
            (allowed, "B-Allowed env"),
            (empty, "C-Retired env"),
        ):
            session.add(
                RemoteEnvironment(
                    id=uuid.uuid4(),
                    hospital_id=hospital.id,
                    name=name,
                    environment_type=EnvironmentType.TEST,
                    workspace_policy=WorkspacePolicy.DEDICATED,
                    status=RemoteEnvironmentStatus.ENABLED,
                )
            )
        group_name = "Synthetic scoped viewer group"
        group = AccessGroup(name=group_name, name_key=access_group_name_key(group_name))
        session.add(group)
        session.flush()
        session.add_all(
            [
                AccessGroupMember(group_id=group.id, user_id=operator.id),
                HospitalAccessGrant(hospital_id=allowed.id, group_id=group.id),
                HospitalAccessGrant(hospital_id=empty.id, user_id=operator.id),
            ]
        )
        session.commit()

    evaluate = Mock(wraps=remote_environments.evaluate_remote_environments)
    detail_evaluate = Mock(wraps=sync.evaluate_remote_environments)
    monkeypatch.setattr(remote_environments, "evaluate_remote_environments", evaluate)
    monkeypatch.setattr(sync, "evaluate_remote_environments", detail_evaluate)
    monkeypatch.setattr(get_settings(), "hospital_access_enforced", True)
    unknown_id = uuid.uuid4()
    with _client(factory, user=operator) as client:
        directory = client.get(
            "/api/v1/hospitals",
            params=[
                ("hospital_id", str(denied.id)),
                ("hospital_id", str(allowed.id)),
                ("hospital_id", str(empty.id)),
                ("limit", "1"),
            ],
        )
        assert directory.status_code == 200
        assert directory.headers["cache-control"] == "no-store"
        assert directory.json()["total"] == 1
        assert [row["id"] for row in directory.json()["items"]] == [str(allowed.id)]

        assert client.get(f"/api/v1/hospitals/{denied.id}").json() == client.get(
            f"/api/v1/hospitals/{unknown_id}"
        ).json()
        assert detail_evaluate.call_count == 0
        visible = client.get(f"/api/v1/hospitals/{allowed.id}")
        assert visible.status_code == 200
        assert [item["name"] for item in visible.json()["remote_environments"]] == ["B-Allowed env"]

        empty_scope = client.get("/api/v1/remote-environments", params={"hospital_id": unknown_id})
        forbidden = client.get("/api/v1/remote-environments", params={"hospital_id": denied.id})
        assert forbidden.status_code == empty_scope.status_code == 404
        assert forbidden.json() == empty_scope.json()
        assert evaluate.call_count == 0

        for params in (
            {"limit": 1, "include_freshness": True},
            {"limit": 1, "include_freshness": True, "summary_sort": "CAPACITY"},
        ):
            listing = client.get("/api/v1/remote-environments", params=params)
            assert listing.status_code == 200
            assert listing.json()["total"] == 1
            assert [row["name"] for row in listing.json()["items"]] == ["B-Allowed env"]
            assert evaluate.call_args.args[1] == [uuid.UUID(listing.json()["items"][0]["id"])]
        assert evaluate.call_count == 2

    with _client(factory, user=admin, admin=admin) as client:
        directory = client.get("/api/v1/hospitals")
        assert directory.json()["total"] == 3
        assert client.get(f"/api/v1/hospitals/{denied.id}").status_code == 200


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


def _seed_unknown_occupancy(
    factory: sessionmaker[Session],
    hospital: Hospital,
    operator: User,
    *,
    fact: str,
    policy: WorkspacePolicy = WorkspacePolicy.DEDICATED,
    raw_status: str = "FUTURE_STATE",
    conflict: bool = False,
) -> RemoteEnvironment:
    with factory() as session:
        environment = RemoteEnvironment(
            id=uuid.uuid4(),
            hospital_id=hospital.id,
            name=f"未知状态环境-{fact}-{policy.value}",
            environment_type=EnvironmentType.TEST,
            workspace_policy=policy,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        pool = None
        if policy == WorkspacePolicy.POOL:
            pool = WorkspacePool(
                id=uuid.uuid4(),
                name=f"未知状态共享池-{fact}",
                pool_type="SHARED",
                enabled=True,
                compatibility_key=f"unknown-status-{fact}",
            )
            environment.workspace_pool = pool
        instance = WorkspaceInstance(
            id=uuid.uuid4(),
            pool=pool,
            dedicated_environment=environment if policy == WorkspacePolicy.DEDICATED else None,
            proxmox_node="redacted-node",
            proxmox_vm_id=uuid.uuid4().int % 10000,
            vm_name=f"未知状态工作空间-{fact}",
            compatibility_key=pool.compatibility_key if pool is not None else None,
            guacamole_connection_id=f"connection-{fact}-{uuid.uuid4()}",
            status=WorkspaceInstanceStatus.AVAILABLE,
            reuse_status=WorkspaceReuseStatus.READY,
            proxmox_status=ProxmoxStatus.RUNNING,
            proxmox_last_synced_at=utcnow(),
        )
        lease = WorkspaceLease(
            id=uuid.uuid4(),
            workspace_instance=instance,
            remote_environment=environment,
            user=operator,
            status=WorkspaceLeaseStatus.RELEASED,
            reason="未知状态占用合成夹具",
            started_at=utcnow() - timedelta(minutes=5),
            expected_end_at=utcnow() + timedelta(hours=1),
        )
        session.add_all([environment, instance, lease])
        session.flush()
        if fact == "slot":
            session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=lease.id))
        elif fact == "session":
            session.add(RemoteSession(lease_id=lease.id, guacamole_session_id=f"session-{fact}"))
        if conflict:
            second_instance = WorkspaceInstance(
                id=uuid.uuid4(),
                dedicated_environment=environment,
                proxmox_node="redacted-node-2",
                proxmox_vm_id=uuid.uuid4().int % 10000,
                vm_name=f"未知状态冲突工作空间-{fact}",
                guacamole_connection_id=f"connection-{fact}-{uuid.uuid4()}",
                status=WorkspaceInstanceStatus.AVAILABLE,
                reuse_status=WorkspaceReuseStatus.READY,
                proxmox_status=ProxmoxStatus.RUNNING,
                proxmox_last_synced_at=utcnow(),
            )
            session.add(
                WorkspaceLease(
                    id=uuid.uuid4(),
                    workspace_instance=second_instance,
                    remote_environment=environment,
                    user=operator,
                    status=WorkspaceLeaseStatus.LEASED,
                    reason="未知状态冲突合成夹具",
                    started_at=utcnow() - timedelta(minutes=4),
                    expected_end_at=utcnow() + timedelta(hours=1),
                )
            )
        session.execute(text("PRAGMA ignore_check_constraints = ON"))
        session.execute(
            text("UPDATE workspace_leases SET status = :status WHERE id = :id"),
            {"id": lease.id.bytes, "status": raw_status},
        )
        session.commit()
        return environment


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


def _pool_environment(hospital: Hospital, pool: WorkspacePool, name: str) -> RemoteEnvironment:
    return RemoteEnvironment(
        id=uuid.uuid4(),
        hospital_id=hospital.id,
        name=name,
        environment_type=EnvironmentType.TEST,
        workspace_policy=WorkspacePolicy.POOL,
        workspace_pool=pool,
        status=RemoteEnvironmentStatus.ENABLED,
        file_upload_enabled=False,
        file_download_enabled=False,
    )


def _pool_member(
    pool: WorkspacePool,
    vm_id: int,
    *,
    status: WorkspaceInstanceStatus = WorkspaceInstanceStatus.AVAILABLE,
    proxmox_status: ProxmoxStatus = ProxmoxStatus.RUNNING,
    snapshot_fresh: bool = True,
    reuse_status: WorkspaceReuseStatus = WorkspaceReuseStatus.READY,
) -> WorkspaceInstance:
    return WorkspaceInstance(
        id=uuid.uuid4(),
        pool=pool,
        proxmox_node="fixture-node",
        proxmox_vm_id=vm_id,
        vm_name=f"合成工作空间-{vm_id}",
        guacamole_connection_id=f"fixture-connection-{vm_id}",
        compatibility_key=pool.compatibility_key,
        status=status,
        reuse_status=reuse_status,
        proxmox_status=proxmox_status,
        proxmox_last_synced_at=utcnow() if snapshot_fresh else None,
    )


def _pool_lease(
    session: Session,
    instance: WorkspaceInstance,
    environment: RemoteEnvironment,
    user: User,
    *,
    status: WorkspaceLeaseStatus = WorkspaceLeaseStatus.LEASED,
    with_slot: bool = True,
) -> WorkspaceLease:
    lease = WorkspaceLease(
        id=uuid.uuid4(),
        workspace_instance=instance,
        remote_environment=environment,
        user_id=user.id,
        status=status,
        reason="合成夹具事由",
        started_at=utcnow(),
        expected_end_at=utcnow() + timedelta(hours=1),
    )
    instance.status = WorkspaceInstanceStatus(status.value)
    session.add(lease)
    if with_slot:
        session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=lease.id))
    return lease


@pytest.mark.parametrize("asset_list", [True, False])
@pytest.mark.parametrize("via_group", [True, False])
def test_shared_asset_occupancy_requires_only_requested_hospital_grant(
    remote_context, monkeypatch, asset_list: bool, via_group: bool
) -> None:
    factory, hospital, viewer, _admin = remote_context
    monkeypatch.setattr(get_settings(), "hospital_access_enforced", True)
    with factory() as session:
        owner = User(name="共享资产占用人", role=UserRole.OPERATOR)
        source = Hospital(
            id=uuid.uuid4(), name="来源医院", external_hospital_id="fixture-source",
            feishu_record_id="fixture-record", enabled=True,
        )
        pool = WorkspacePool(name="合成资源池", compatibility_key="fixture", enabled=True)
        requested = _pool_environment(hospital, pool, "申请环境")
        holding = _pool_environment(source, pool, "来源环境")
        member = _pool_member(pool, 3500, snapshot_fresh=False)
        session.add_all([owner, source, requested, holding, member])
        if asset_list:
            for environment in (requested, holding):
                environment.asset_list_enabled = True
                environment.workspace_policy = WorkspacePolicy.DEDICATED
                environment.workspace_pool = None
                session.add(RemoteEnvironmentAsset(
                    remote_environment_id=environment.id, workspace_instance_id=member.id
                ))
        group = AccessGroup(name="协同组", name_key=access_group_name_key("协同组"))
        session.add(group)
        session.flush()
        if via_group:
            session.add(AccessGroupMember(group_id=group.id, user_id=viewer.id))
            grant = HospitalAccessGrant(group_id=group.id, hospital_id=hospital.id)
        else:
            grant = HospitalAccessGrant(user_id=viewer.id, hospital_id=hospital.id)
        session.add(grant)
        session.flush()
        lease = _pool_lease(session, member, holding, owner, status=WorkspaceLeaseStatus.IN_USE)
        session.commit()

    def read_details() -> dict[str, object]:
        with _client(factory, user=viewer) as client:
            response = client.get(f"/api/v1/hospitals/{hospital.id}")
        assert response.status_code == 200
        for hidden in (
            source.name, holding.name, source.id, holding.id, owner.id, member.id, lease.id,
            lease.reason, member.vm_name, member.guacamole_connection_id,
        ):
            assert str(hidden) not in response.text
        environment = response.json()["remote_environments"][0]
        assert environment["requestable"] is False
        assert environment["availability_message"] == "当前资产均已占用，请在释放后重试。"
        return environment["occupancy"]["pool_details"]

    expected = {
        "occupants": [{
            "display_name": owner.name, "is_self": False, "status": "IN_USE",
            "expected_end_at": lease.expected_end_at.isoformat() + "Z",
        }],
        "unavailable": [],
    }
    with _client(factory, user=viewer) as client:
        assert client.get(f"/api/v1/hospitals/{source.id}").status_code == 404
    assert read_details() == expected
    with factory() as session:
        session.add(HospitalAccessGrant(hospital_id=source.id, user_id=viewer.id))
        session.commit()
    assert read_details() == expected
    with factory() as session:
        if via_group:
            session.get(AccessGroup, group.id).enabled = False
        else:
            session.get(HospitalAccessGrant, grant.id).expires_at = utcnow() - timedelta(seconds=1)
        session.commit()
    with _client(factory, user=viewer) as client:
        denied = client.get(f"/api/v1/hospitals/{hospital.id}")
        assert denied.status_code == 404
        assert owner.name not in denied.text


@pytest.mark.parametrize("scoped", [False, True])
def test_blocked_pool_details_use_shared_members_and_redact_source(
    remote_context, monkeypatch: pytest.MonkeyPatch, scoped: bool
) -> None:
    factory, hospital, operator, admin = remote_context
    monkeypatch.setattr(get_settings(), "hospital_access_enforced", scoped)
    with factory() as session:
        other = User(name="跨院运维甲", role=UserRole.OPERATOR)
        behind = User(name="仅其他池可见", role=UserRole.OPERATOR)
        source = Hospital(
            id=uuid.uuid4(),
            name="合成来源医院",
            external_hospital_id="fixture-other-hospital",
            feishu_record_id="fixture-other-record",
            enabled=True,
        )
        pool = WorkspacePool(name="跨院共享池", compatibility_key="fixture", enabled=True)
        unrelated_pool = WorkspacePool(name="另一共享池", compatibility_key="other", enabled=True)
        requested = _pool_environment(hospital, pool, "申请环境")
        holding = _pool_environment(source, pool, "同池占用环境")
        unrelated = _pool_environment(source, unrelated_pool, "其他池环境")
        # A second environment in this hospital shares the same batched read.
        same_hospital = _pool_environment(hospital, pool, "同院同池环境")
        session.add_all([other, behind, source, requested, holding, unrelated, same_hospital])
        session.flush()
        first = _pool_lease(
            session, _pool_member(pool, 3501), holding, other, status=WorkspaceLeaseStatus.IN_USE
        )
        second = _pool_lease(
            session,
            _pool_member(pool, 3502),
            requested,
            operator,
            status=WorkspaceLeaseStatus.DISCONNECTED,
        )
        foreign = _pool_lease(session, _pool_member(unrelated_pool, 3503), unrelated, behind)
        if scoped:
            session.add(HospitalAccessGrant(hospital_id=hospital.id, user_id=operator.id))
        session.commit()

    detail_url = f"/api/v1/hospitals/{hospital.id}"
    statements: list[str] = []

    def observe_pool_queries(_conn, _cursor, statement, _parameters, _context, _executemany):
        if " AS slot_lease_id" in statement:
            statements.append(statement)

    engine = factory.kw["bind"]
    event.listen(engine, "before_cursor_execute", observe_pool_queries)
    try:
        with _client(factory, user=operator) as client:
            response = client.get(detail_url)
    finally:
        event.remove(engine, "before_cursor_execute", observe_pool_queries)
    assert len(statements) == 1
    assert response.status_code == 200
    self_occupant = {
        "display_name": "你",
        "is_self": True,
        "status": "DISCONNECTED",
        "expected_end_at": second.expected_end_at.isoformat() + "Z",
    }
    for environment in response.json()["remote_environments"]:
        occupancy = environment["occupancy"]
        assert occupancy["state"] == "CAPACITY"
        assert occupancy["capacity_available"] == 0
        details = occupancy["pool_details"]
        expected_occupants = [
            self_occupant,
            {
                "display_name": "跨院运维甲",
                "is_self": False,
                "status": "IN_USE",
                "expected_end_at": first.expected_end_at.isoformat() + "Z",
            },
        ]
        assert details["unavailable"] == []
        assert sorted(details["occupants"], key=lambda occupant: occupant["status"]) == (
            expected_occupants
        )
    for hidden in (first.id, second.id, foreign.id, other.id, first.workspace_instance_id):
        assert str(hidden) not in response.text
    for hidden_value in (source.name, holding.name, behind.name, "合成夹具事由"):
        assert hidden_value not in response.text

    with factory() as session:
        session.get(Hospital, source.id).enabled = False
        lease = session.get(WorkspaceLease, first.id)
        lease.status = WorkspaceLeaseStatus.RELEASING
        lease.workspace_instance.status = WorkspaceInstanceStatus.RELEASING
        session.commit()
    with _client(factory, user=operator) as client:
        hidden = client.get(detail_url)
        listing = client.get(
            "/api/v1/remote-environments", params={"hospital_id": str(hospital.id)}
        )
    assert "跨院运维甲" not in hidden.text
    for item in hidden.json()["remote_environments"]:
        details = item["occupancy"]["pool_details"]
        if scoped:
            assert details["unavailable"] == [{"reason": "OCCUPIED", "count": 1}]
            assert details["occupants"] == [self_occupant]
        else:
            assert {
                "display_name": None,
                "is_self": False,
                "status": "RELEASING",
                "expected_end_at": None,
            } in details["occupants"]
    assert all(item["occupancy"].get("pool_details") is None for item in listing.json())
    with _client(factory, user=admin, admin=admin) as client:
        admin_detail = client.get(detail_url)
    assert all(
        item["occupancy"].get("pool_details") is None
        for item in admin_detail.json()["remote_environments"]
    )

    with factory() as session:
        session.get(Hospital, source.id).enabled = True
        stored_pool = session.get(WorkspacePool, pool.id)
        session.add(_pool_member(stored_pool, 3504))
        session.commit()
    with _client(factory, user=operator) as client:
        partly_free = client.get(detail_url)
    assert "跨院运维甲" not in partly_free.text
    assert all(
        item["occupancy"]["capacity_available"] == 1
        and item["occupancy"].get("pool_details") is None
        for item in partly_free.json()["remote_environments"]
    )


@pytest.mark.parametrize(
    ("lease_status", "expired"),
    [
        (WorkspaceLeaseStatus.LEASED, False),
        (WorkspaceLeaseStatus.LEASED, True),
        (WorkspaceLeaseStatus.RELEASING, False),
    ],
)
def test_blocked_pool_details_separate_real_occupancy_from_other_blockers(
    remote_context, lease_status: WorkspaceLeaseStatus, expired: bool
) -> None:
    factory, hospital, operator, _admin = remote_context
    with factory() as session:
        occupant = User(name="确认运维", role=UserRole.OPERATOR)
        conflicting = User(name="隐藏冲突姓名", role=UserRole.OPERATOR)
        pool = WorkspacePool(name="混合状态池", compatibility_key="fixture", enabled=True)
        wrong_pool = WorkspacePool(name="归属冲突池", compatibility_key="other", enabled=True)
        environment = _pool_environment(hospital, pool, "混合状态环境")
        other_environment = _pool_environment(hospital, wrong_pool, "归属冲突环境")
        session.add_all([occupant, conflicting, environment, other_environment])
        session.flush()
        confirmed = _pool_lease(
            session, _pool_member(pool, 3511), environment, occupant, status=lease_status
        )
        if expired:
            confirmed.started_at -= timedelta(hours=2)
            confirmed.expected_end_at -= timedelta(hours=2)
        ambiguous = _pool_member(pool, 3512)
        _pool_lease(session, ambiguous, environment, conflicting)
        _pool_lease(session, ambiguous, environment, occupant, with_slot=False)
        _pool_lease(session, _pool_member(pool, 3513), other_environment, conflicting)
        _pool_lease(session, _pool_member(pool, 3514), environment, conflicting, with_slot=False)
        session.add_all(
            [
                _pool_member(pool, 3515, proxmox_status=ProxmoxStatus.STOPPED),
                _pool_member(pool, 3516, status=WorkspaceInstanceStatus.MAINTENANCE),
                _pool_member(pool, 3517, snapshot_fresh=False),
                _pool_member(pool, 3518, reuse_status=WorkspaceReuseStatus.CLEANUP_REQUIRED),
                _pool_member(pool, 3519, proxmox_status=ProxmoxStatus.UNKNOWN),
                _pool_member(pool, 3520, proxmox_status=ProxmoxStatus.ERROR),
            ]
        )
        session.commit()
    with _client(factory, user=operator) as client:
        response = client.get(f"/api/v1/hospitals/{hospital.id}")
    assert response.status_code == 200
    assert "隐藏冲突姓名" not in response.text
    result = next(
        item for item in response.json()["remote_environments"] if item["id"] == str(environment.id)
    )
    details = result["occupancy"]["pool_details"]
    assert details["occupants"] == [
        {
            "display_name": "确认运维",
            "is_self": False,
            "status": lease_status.value,
            "expected_end_at": (
                confirmed.expected_end_at.isoformat() + "Z"
                if not expired and lease_status != WorkspaceLeaseStatus.RELEASING
                else None
            ),
        }
    ]
    assert {row["reason"]: row["count"] for row in details["unavailable"]} == {
        "MAINTENANCE": 1,
        "OFFLINE": 1,
        "REUSE_PENDING": 1,
        "UNKNOWN": 6,
    }


@pytest.mark.parametrize("cross_hospital", [False, True])
def test_pool_details_clear_after_release_and_viewer_can_acquire(
    remote_context, monkeypatch, cross_hospital
) -> None:
    factory, hospital, operator, _admin = remote_context
    monkeypatch.setattr(get_settings(), "hospital_access_enforced", True)
    occupant = User(id=uuid.uuid4(), name="先申请的运维", role=UserRole.OPERATOR)
    with factory() as session:
        pool = WorkspacePool(name="轮转验证池", compatibility_key="fixture", enabled=True)
        environment = _pool_environment(hospital, pool, "轮转环境")
        member = _pool_member(pool, 3521)
        source = hospital
        holding = environment
        if cross_hospital:
            source = Hospital(
                id=uuid.uuid4(), external_hospital_id="fixture-roundtrip",
                feishu_record_id="fixture-roundtrip", name="另一家医院", enabled=True,
            )
            holding = _pool_environment(source, pool, "另一环境")
            session.add_all([source, holding])
            for shared in (environment, holding):
                shared.asset_list_enabled = True
                shared.workspace_policy = WorkspacePolicy.DEDICATED
                shared.workspace_pool = None
                session.add(RemoteEnvironmentAsset(
                    remote_environment_id=shared.id, workspace_instance_id=member.id
                ))
        session.add(HospitalAccessGrant(user_id=operator.id, hospital_id=hospital.id))
        session.add(HospitalAccessGrant(user_id=occupant.id, hospital_id=source.id))
        session.add_all([occupant, environment, member])
        session.commit()

    acquire_url = f"/api/v1/remote-environments/{environment.id}/leases"
    detail_url = f"/api/v1/hospitals/{hospital.id}"
    with _client(factory, user=occupant) as first, _client(factory, user=operator) as next_user:
        first_response = first.post(
            f"/api/v1/remote-environments/{holding.id}/leases",
            json={"idempotency_key": "first", "reason": "合成测试"},
        )
        assert first_response.status_code == 201, first_response.text
        busy = next_user.get(detail_url).json()["remote_environments"][0]["occupancy"]
        assert busy["pool_details"]["occupants"] == [
            {
                "display_name": "先申请的运维",
                "is_self": False,
                "status": "LEASED",
                "expected_end_at": first_response.json()["expected_end_at"],
            }
        ]
        release = first.post(f"/api/v1/leases/{first_response.json()['id']}/release")
        assert release.status_code == 200, release.text
        assert release.json()["status"] == "RELEASED"
        available = next_user.get(detail_url).json()["remote_environments"][0]
        assert available["requestable"] is True
        assert available["occupancy"].get("pool_details") is None
        second_response = next_user.post(
            acquire_url, json={"idempotency_key": "second", "reason": "合成测试"}
        )
        assert second_response.status_code == 201, second_response.text
        assert second_response.json()["workspace_instance_id"] == str(member.id)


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


def test_environment_rebinding_fences_old_and_new_observation_members(remote_context) -> None:
    factory, hospital, _operator, admin = remote_context
    with factory() as session:
        pool = WorkspacePool(
            id=uuid.uuid4(),
            name="脱敏共享池-观测围栏",
            pool_type="SHARED",
            enabled=True,
            compatibility_key="compat-redacted-fence",
        )
        environment = RemoteEnvironment(
            id=uuid.uuid4(),
            hospital_id=hospital.id,
            name="脱敏观测围栏环境",
            environment_type=EnvironmentType.PRODUCTION,
            workspace_policy=WorkspacePolicy.DEDICATED,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        old_instance = WorkspaceInstance(
            id=uuid.uuid4(),
            dedicated_environment_id=environment.id,
            proxmox_node="redacted-node-old",
            proxmox_vm_id=1820,
            vm_name="脱敏旧绑定工作空间",
            guacamole_connection_id="connection-redacted-1820",
            status=WorkspaceInstanceStatus.AVAILABLE,
            reuse_status=WorkspaceReuseStatus.READY,
            proxmox_status=ProxmoxStatus.RUNNING,
            proxmox_last_synced_at=utcnow(),
        )
        new_instance = WorkspaceInstance(
            id=uuid.uuid4(),
            pool_id=pool.id,
            proxmox_node="redacted-node-new",
            proxmox_vm_id=1821,
            vm_name="脱敏新绑定工作空间",
            compatibility_key=pool.compatibility_key,
            guacamole_connection_id="connection-redacted-1821",
            status=WorkspaceInstanceStatus.AVAILABLE,
            reuse_status=WorkspaceReuseStatus.READY,
            proxmox_status=ProxmoxStatus.RUNNING,
            proxmox_last_synced_at=utcnow(),
        )
        session.add_all([pool, environment, old_instance, new_instance])
        session.commit()
        old_instance_id = old_instance.id
        new_instance_id = new_instance.id
        environment_id = environment.id
        pool_id = pool.id

    with _client(factory, user=admin, admin=admin) as client:
        response = client.patch(
            f"/api/v1/remote-environments/{environment_id}",
            json={
                "workspace_policy": "POOL",
                "workspace_pool_id": str(pool_id),
            },
        )
        assert response.status_code == 200
        assert response.json()["availability_summary"]["state"] == "PENDING_UPDATE"

    with factory() as session:
        old_stored = session.get(WorkspaceInstance, old_instance_id)
        new_stored = session.get(WorkspaceInstance, new_instance_id)
        assert old_stored is not None and new_stored is not None
        assert old_stored.proxmox_status_reason == "binding_changed"
        assert new_stored.proxmox_status_reason == "binding_changed"
        assert old_stored.observation_generation == 1
        assert new_stored.observation_generation == 1
        assert old_stored.observation_binding_revision == 1
        assert new_stored.observation_binding_revision == 1
        assert old_stored.proxmox_refresh_next_attempt_at is None
        assert new_stored.proxmox_refresh_next_attempt_at is None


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
        assert body["evaluation"]["members"][0]["workspace_name"] == "脱敏状态异常工作空间"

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


def _seed_inventory_asset(factory, number: int) -> uuid.UUID:
    with factory() as session:
        ensure_windows_asset_inventory(session)
        instance = WorkspaceInstance(
            pool_id=WINDOWS_ASSET_INVENTORY_POOL_ID,
            proxmox_node="test-inventory-node",
            proxmox_vm_id=number,
            vm_name=f"测试 Windows {number}",
            guacamole_connection_id=f"test-connection-{number}",
            compatibility_key=WINDOWS_ASSET_INVENTORY_KEY,
            reuse_status=WorkspaceReuseStatus.CLEANUP_REQUIRED,
            status=WorkspaceInstanceStatus.MAINTENANCE,
        )
        session.add(instance)
        session.commit()
        return instance.id


def _approve_inventory_assets(monkeypatch, policy_by_number: dict[int, str]) -> None:
    approved = {
        ("test-inventory-node", number, f"test-connection-{number}") for number in policy_by_number
    }
    source = SimpleNamespace(
        marker=str(uuid.uuid4()),
        permits=lambda *values: values in approved,
        declared=[
            {"connection_id": f"test-connection-{number}", "certificate_policy": policy}
            for number, policy in policy_by_number.items()
        ],
    )
    monkeypatch.setattr("app.workspaces.assets.current_source", lambda: source)
    monkeypatch.setattr("app.workspaces.registration.current_source", lambda: source)


def test_windows_asset_inventory_is_protected(remote_context) -> None:
    factory, hospital, operator, admin = remote_context
    asset_id = _seed_inventory_asset(factory, 901)
    with _client(factory, user=admin, admin=admin) as client:
        first = client.post("/api/v1/admin/windows-assets/inventory")
        second = client.post("/api/v1/admin/windows-assets/inventory")
        assert first.status_code == second.status_code == 200
        assert first.json() == second.json()
        assert first.json()["enabled"] is False
        assert first.json()["pool_config_version"]
        assets = client.get("/api/v1/admin/windows-assets")
        assert assets.json()["inventory_pool_id"] == str(WINDOWS_ASSET_INVENTORY_POOL_ID)
        assert [item["id"] for item in assets.json()["items"]] == [str(asset_id)]
        assert not {"username", "password", "catalog"} & assets.json()["items"][0].keys()
        assert client.get("/api/v1/workspace-pools").json() == []
        assert (
            client.patch(
                f"/api/v1/workspace-pools/{WINDOWS_ASSET_INVENTORY_POOL_ID}",
                json={"enabled": True},
            ).status_code
            == 404
        )
        assert (
            client.patch(
                f"/api/v1/workspace-instances/{asset_id}", json={"status": "AVAILABLE"}
            ).json()["error"]["code"]
            == "WINDOWS_ASSET_NOT_ASSIGNED"
        )
        assert (
            client.post(
                f"/api/v1/workspace-instances/{asset_id}/reuse-verifications",
                json={"confirmed": True, "idempotency_key": "not-yet-assigned"},
            ).json()["error"]["code"]
            == "WINDOWS_ASSET_NOT_ASSIGNED"
        )
        assert (
            client.post(
                "/api/v1/remote-environments",
                json=_payload(
                    hospital.id,
                    workspace_policy="POOL",
                    workspace_pool_id=str(WINDOWS_ASSET_INVENTORY_POOL_ID),
                ),
            ).status_code
            == 422
        )
    with _client(factory, user=operator) as client:
        assert client.get("/api/v1/admin/windows-assets").status_code == 403
        assert client.get("/api/v1/workspace-instances").json() == []


@pytest.mark.parametrize("legacy_key", [None, "previous-pool"])
def test_unassigned_inventory_settings_preserve_legacy_key(remote_context, legacy_key) -> None:
    factory, _, _, admin = remote_context
    asset_id = _seed_inventory_asset(factory, 901)
    with factory() as session:
        asset = session.get(WorkspaceInstance, asset_id)
        asset.compatibility_key = legacy_key
        asset.status = WorkspaceInstanceStatus.OFFLINE
        session.commit()

    path = f"/api/v1/workspace-instances/{asset_id}"
    with _client(factory, user=admin, admin=admin) as client:
        saved = client.patch(path, json={"vm_name": "库存资产", "status": "MAINTENANCE"})
        assert saved.status_code == 200, saved.text
        assert saved.json()["compatibility_key"] == legacy_key
        assert saved.json()["asset_is_unassigned"] is True
        invalid = client.patch(path, json={"compatibility_key": "wrong-pool"})
        assert invalid.json()["error"]["code"] == "WORKSPACE_COMPATIBILITY_INVALID"
        blocked = client.patch(path, json={"status": "AVAILABLE"})
        assert blocked.json()["error"]["code"] == "WINDOWS_ASSET_NOT_ASSIGNED"
    with factory() as session:
        asset = session.get(WorkspaceInstance, asset_id)
        assert asset.status == WorkspaceInstanceStatus.MAINTENANCE
        assert asset.reuse_status == WorkspaceReuseStatus.CLEANUP_REQUIRED
        assert asset.compatibility_key == legacy_key
        assert asset.pool_id == WINDOWS_ASSET_INVENTORY_POOL_ID


def test_windows_asset_assignment_rolls_back_invalid_source(remote_context, monkeypatch) -> None:
    factory, hospital, _operator, admin = remote_context
    approved_id = _seed_inventory_asset(factory, 901)
    unavailable_id = _seed_inventory_asset(factory, 902)
    _approve_inventory_assets(monkeypatch, {901: "STRICT"})
    with _client(factory, user=admin, admin=admin) as client:
        response = client.post(
            "/api/v1/remote-environments",
            json=_payload(
                hospital.id,
                workspace_policy="POOL",
                asset_ids=[str(approved_id), str(unavailable_id)],
            ),
        )
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "CATALOG_OPTION_SOURCE_UNAVAILABLE"
    with factory() as session:
        assert session.scalars(select(RemoteEnvironment.id)).all() == []
        assert session.scalars(select(WorkspacePool.id)).all() == [WINDOWS_ASSET_INVENTORY_POOL_ID]
        assert all(
            item.pool_id == WINDOWS_ASSET_INVENTORY_POOL_ID
            for item in session.scalars(select(WorkspaceInstance)).all()
        )


def test_asset_list_followup_refresh_reaches_an_unobserved_member(remote_context, monkeypatch):
    factory, hospital, _operator, admin = remote_context
    assets = {number: _seed_inventory_asset(factory, number) for number in (901, 902, 903, 904)}
    _approve_inventory_assets(monkeypatch, dict.fromkeys(assets, "STRICT"))
    last_number = max(assets, key=lambda number: assets[number])
    provider = FakeProxmoxProvider({
        ("test-inventory-node", number): ProxmoxVmSnapshot(
            node="test-inventory-node", vm_id=number, name=f"测试 Windows {number}",
            status=ProxmoxStatus.RUNNING if number == last_number else ProxmoxStatus.STOPPED,
            uptime_seconds=None, cpu_usage=None, memory_used_bytes=None,
            memory_max_bytes=None, collected_at=utcnow(),
        ) for number in assets
    })
    monkeypatch.setattr("app.api.remote_environments._asset_activation_provider", lambda: provider)
    selected = [str(asset) for asset in assets.values()]
    with _client(factory, user=admin, admin=admin) as client:
        first = client.post("/api/v1/remote-environments", json=_payload(
            hospital.id, status="ENABLED", asset_ids=selected, confirm_asset_cleanup=True,
        ))
        assert first.status_code == 201, first.json()
        assert first.json()["status"] == "CONFIGURING"
        assert len(provider.calls) == 3
        second = client.patch(f"/api/v1/remote-environments/{first.json()['id']}", json={
            "status": "ENABLED", "asset_ids": selected, "confirm_asset_cleanup": True,
        })
        assert second.status_code == 200, second.json()
        assert second.json()["status"] == "ENABLED"
        assert second.json()["requestable"] is True


def test_windows_asset_lists_overlap_and_refresh_requires_cleanup_confirmation(
    remote_context, monkeypatch
) -> None:
    factory, hospital, operator, admin = remote_context
    first = _seed_inventory_asset(factory, 901)
    overlap = _seed_inventory_asset(factory, 902)
    last = _seed_inventory_asset(factory, 903)
    _approve_inventory_assets(monkeypatch, {901: "STRICT", 902: "STRICT", 903: "STRICT"})
    provider = FakeProxmoxProvider(
        {
            ("test-inventory-node", number): ProxmoxVmSnapshot(
                node="test-inventory-node",
                vm_id=number,
                name=f"测试 Windows {number}",
                status=ProxmoxStatus.RUNNING,
                uptime_seconds=None,
                cpu_usage=None,
                memory_used_bytes=None,
                memory_max_bytes=None,
                collected_at=utcnow(),
            )
            for number in (901, 902, 903)
        }
    )
    monkeypatch.setattr("app.api.remote_environments._asset_activation_provider", lambda: provider)
    with factory() as session:
        other = Hospital(
            external_hospital_id="hospital-redacted-2",
            feishu_record_id="rec-redacted-2",
            name="另一测试医院",
            enabled=True,
            source_status="ACTIVE",
        )
        session.add(other)
        session.commit()
        other_id = other.id
    with _client(factory, user=admin, admin=admin) as client:
        created = client.post(
            "/api/v1/remote-environments",
            json=_payload(hospital.id, status="ENABLED", asset_ids=[str(first), str(overlap)]),
        )
        assert created.status_code == 201, created.json()
        data = created.json()
        assert data["status"] == "CONFIGURING"
        assert data["activation_error_code"] == "WINDOWS_ASSET_CLEANUP_REQUIRED"
        assert set(data["asset_ids"]) == {str(first), str(overlap)}
        assert data["workspace_pool_id"] is None
        assert len(provider.calls) == 2
        assert all(
            item["status"] == "MAINTENANCE"
            for item in client.get("/api/v1/admin/windows-assets").json()["items"]
        )

        path = f"/api/v1/remote-environments/{data['id']}"
        enabled = client.patch(
            path,
            json={
                "status": "ENABLED",
                "asset_ids": [str(overlap), str(first)],
                "confirm_asset_cleanup": True,
            },
        )
        assert enabled.status_code == 200, enabled.json()
        assert enabled.json()["status"] == "ENABLED"
        assert enabled.json()["requestable"] is True
        assert len(provider.calls) == 2

        second = client.post(
            "/api/v1/remote-environments",
            json=_payload(
                other_id,
                status="ENABLED",
                asset_ids=[str(overlap), str(last)],
                confirm_asset_cleanup=True,
            ),
        )
        assert second.status_code == 201, second.json()
        assert second.json()["status"] == "ENABLED"
        assert set(second.json()["asset_ids"]) == {str(overlap), str(last)}
        assert len(provider.calls) == 3
        per_asset = {
            asset["id"]: asset
            for asset in client.get("/api/v1/admin/windows-assets").json()["items"]
        }
        assert per_asset[str(overlap)]["asset_is_unassigned"] is False
        assert set(per_asset[str(overlap)]["linked_environment_ids"]) == {
            data["id"],
            second.json()["id"],
        }
        assert client.get("/api/v1/workspace-pools").json() == []

    with _client(factory, user=operator) as client:
        details = client.get(f"/api/v1/hospitals/{hospital.id}").json()["remote_environments"][0]
        assert details["asset_ids"] is None
        assert details["occupancy"]["capacity_total"] == 2
        assert details["occupancy"]["capacity_available"] == 2

    with factory() as session:
        second_id = uuid.UUID(second.json()["id"])
        expected_end_at = utcnow() + timedelta(hours=1)
        for item_id in (overlap, first):
            now = utcnow()
            instance = session.get(WorkspaceInstance, item_id)
            assert instance is not None
            instance.status = WorkspaceInstanceStatus.LEASED
            lease = WorkspaceLease(
                workspace_instance_id=item_id,
                remote_environment_id=second_id if item_id == overlap else uuid.UUID(data["id"]),
                user_id=admin.id,
                status=WorkspaceLeaseStatus.LEASED,
                started_at=now,
                expected_end_at=expected_end_at,
            )
            session.add(lease)
            session.flush()
            session.add(WorkspaceLeaseSlot(workspace_instance_id=item_id, lease_id=lease.id))
        session.commit()

    with _client(factory, user=operator) as client:
        details = client.get(f"/api/v1/hospitals/{hospital.id}").json()["remote_environments"][0]
        assert details["occupancy"]["capacity_total"] == 2
        assert details["occupancy"]["capacity_available"] == 0
        occupants = details["occupancy"]["pool_details"]["occupants"]
        assert len(occupants) == 2
        assert all(item["display_name"] == admin.name for item in occupants)
        assert all(
            item["expected_end_at"] == expected_end_at.isoformat() + "Z" for item in occupants
        )


def test_windows_asset_dedicated_binding_respects_test_certificate_policy(
    remote_context, monkeypatch
) -> None:
    factory, hospital, _operator, admin = remote_context
    asset = _seed_inventory_asset(factory, 901)
    _approve_inventory_assets(monkeypatch, {901: "TEST_DEDICATED_EXCEPTION"})
    with _client(factory, user=admin, admin=admin) as client:
        for environment_type in ("PRODUCTION", "TEST"):
            rejected = client.post(
                "/api/v1/remote-environments",
                json=_payload(
                    hospital.id, environment_type=environment_type, asset_ids=[str(asset)]
                ),
            )
            assert rejected.status_code == 409

        origin = client.post(
            "/api/v1/remote-environments",
            json=_payload(hospital.id, environment_type="TEST"),
        )
        assert origin.status_code == 201
        origin_id = uuid.UUID(origin.json()["id"])
        with factory() as session:
            instance = session.get(WorkspaceInstance, asset)
            assert instance is not None
            instance.pool_id = None
            instance.dedicated_environment_id = origin_id
            session.commit()
        attached = client.patch(
            f"/api/v1/remote-environments/{origin_id}", json={"asset_ids": [str(asset)]}
        )
        assert attached.status_code == 200, attached.json()
        rejected = client.post(
            "/api/v1/remote-environments",
            json=_payload(
                hospital.id, name="另一测试环境", environment_type="TEST", asset_ids=[str(asset)]
            ),
        )
        assert rejected.status_code == 409


@pytest.mark.parametrize("migrated_pool", [False, True])
def test_windows_asset_config_rejects_transition_with_retained_active_member(
    remote_context, monkeypatch, migrated_pool: bool
) -> None:
    factory, hospital, operator, admin = remote_context
    active_asset = _seed_inventory_asset(factory, 901)
    extra_asset = _seed_inventory_asset(factory, 902)
    _approve_inventory_assets(monkeypatch, {901: "STRICT", 902: "STRICT"})
    with factory() as session:
        instance = session.get(WorkspaceInstance, active_asset)
        assert instance is not None
        pool_id = None
        if migrated_pool:
            pool = WorkspacePool(name="迁移前共享组", enabled=True, compatibility_key="seeded")
            session.add(pool)
            session.flush()
            pool_id = pool.id
            instance.pool_id = pool.id
            instance.compatibility_key = pool.compatibility_key
        instance.status = WorkspaceInstanceStatus.LEASED
        environment = RemoteEnvironment(
            hospital_id=hospital.id,
            name="迁移环境",
            environment_type=EnvironmentType.TEST,
            workspace_policy=WorkspacePolicy.POOL if migrated_pool else WorkspacePolicy.DEDICATED,
            workspace_pool_id=pool_id,
            status=RemoteEnvironmentStatus.ENABLED,
            asset_list_enabled=True,
        )
        session.add(environment)
        session.flush()
        environment_id = environment.id
        session.add(
            RemoteEnvironmentAsset(
                remote_environment_id=environment_id,
                workspace_instance_id=active_asset,
            )
        )
        now = utcnow()
        lease = WorkspaceLease(
            workspace_instance_id=active_asset,
            remote_environment_id=environment_id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.LEASED,
            started_at=now,
            expected_end_at=now + timedelta(hours=1),
        )
        session.add(lease)
        session.flush()
        session.add(WorkspaceLeaseSlot(workspace_instance_id=active_asset, lease_id=lease.id))
        session.commit()

    with _client(factory, user=admin, admin=admin) as client:
        path = f"/api/v1/remote-environments/{environment_id}"
        for patch in (
            {"status": "ENABLED", "asset_ids": [str(active_asset), str(extra_asset)]},
            {"status": "CONFIGURING", "asset_ids": [str(active_asset)]},
        ):
            blocked = client.patch(path, json=patch)
            assert blocked.status_code == 409, blocked.json()
            assert blocked.json()["error"]["code"] == "WORKSPACE_IN_USE"
        unchanged = client.patch(path, json={"status": "ENABLED", "asset_ids": [str(active_asset)]})
        assert unchanged.status_code == 200, unchanged.json()
        assert unchanged.json()["status"] == "ENABLED"
        assert unchanged.json()["asset_ids"] == [str(active_asset)]
        assert unchanged.json()["workspace_pool_id"] == (str(pool_id) if pool_id else None)


def test_windows_asset_legacy_gate_requires_current_catalog_when_retired(
    remote_context, monkeypatch
) -> None:
    factory, hospital, _operator, admin = remote_context
    asset_id = _seed_inventory_asset(factory, 901)
    _approve_inventory_assets(monkeypatch, {})
    with factory() as session:
        instance = session.get(WorkspaceInstance, asset_id)
        assert instance is not None
        pool = WorkspacePool(name="未启用的历史组", enabled=False, compatibility_key="seeded")
        session.add(pool)
        session.flush()
        pool_id = pool.id
        instance.pool_id = pool_id
        environment = RemoteEnvironment(
            hospital_id=hospital.id,
            name="迁移环境",
            environment_type=EnvironmentType.TEST,
            workspace_policy=WorkspacePolicy.POOL,
            workspace_pool_id=pool_id,
            status=RemoteEnvironmentStatus.CONFIGURING,
            asset_list_enabled=True,
        )
        session.add(environment)
        session.flush()
        environment_id = environment.id
        session.add(
            RemoteEnvironmentAsset(
                remote_environment_id=environment_id,
                workspace_instance_id=asset_id,
            )
        )
        session.commit()
    with _client(factory, user=admin, admin=admin) as client:
        refused = client.patch(
            f"/api/v1/remote-environments/{environment_id}",
            json={
                "status": "ENABLED",
                "asset_ids": [str(asset_id)],
                "confirm_asset_cleanup": True,
            },
        )
        assert refused.status_code == 409
        assert refused.json()["error"]["code"] == "CATALOG_OPTION_SOURCE_UNAVAILABLE"
    with factory() as session:
        environment = session.get(RemoteEnvironment, environment_id)
        assert environment is not None and environment.workspace_pool_id == pool_id
        assert session.get(RemoteEnvironmentAsset, (environment_id, asset_id)) is not None


def test_windows_asset_release_preserves_lease_history(remote_context, monkeypatch) -> None:
    factory, hospital, operator, admin = remote_context
    asset = _seed_inventory_asset(factory, 901)
    _approve_inventory_assets(monkeypatch, {901: "STRICT"})
    with _client(factory, user=admin, admin=admin) as client:
        duplicates = client.post(
            "/api/v1/remote-environments",
            json=_payload(hospital.id, asset_ids=[str(asset), str(asset)]),
        )
        assert duplicates.status_code == 422
        created = client.post(
            "/api/v1/remote-environments", json=_payload(hospital.id, asset_ids=[str(asset)])
        )
        assert created.status_code == 201
        environment_id = uuid.UUID(created.json()["id"])

        with factory() as session:
            now = utcnow()
            lease = WorkspaceLease(
                workspace_instance_id=asset,
                remote_environment_id=environment_id,
                user_id=operator.id,
                status=WorkspaceLeaseStatus.ACTIVE,
                started_at=now,
                expected_end_at=now + timedelta(hours=1),
            )
            session.add(lease)
            session.commit()
            lease_id = lease.id

        path = f"/api/v1/remote-environments/{environment_id}"
        new_assignment = {"asset_ids": []}
        blocked = client.patch(path, json=new_assignment)
        assert blocked.status_code == 409
        assert blocked.json()["error"]["code"] == "WORKSPACE_IN_USE"
        with factory() as session:
            lease = session.get(WorkspaceLease, lease_id)
            assert lease is not None
            lease.status = WorkspaceLeaseStatus.RELEASED
            lease.released_at = utcnow()
            session.commit()

        moved = client.patch(path, json=new_assignment)
        assert moved.status_code == 200
        assert moved.json()["workspace_pool_id"] is None
        assert moved.json()["asset_ids"] == []
        with factory() as session:
            instance = session.get(WorkspaceInstance, asset)
            assert instance is not None
            assert instance.pool_id == WINDOWS_ASSET_INVENTORY_POOL_ID
            assert instance.dedicated_environment_id is None
            lease = session.get(WorkspaceLease, lease_id)
            assert lease is not None
            assert lease.workspace_instance_id == asset
            assert lease.remote_environment_id == environment_id
            assert lease.status == WorkspaceLeaseStatus.RELEASED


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


def test_shared_access_info_explicit_grant_required_and_legacy_private(remote_context, monkeypatch):
    factory, hospital, operator, admin = remote_context
    route = "/api/v1/remote-environments"
    detail = f"/api/v1/hospitals/{hospital.id}"
    access = {
        "access_vpn_entry": "vpn.example.test:444",
        "bastion_name": "示例入口",
        "access_bastion_url": "https://portal.example.test/entry",
    }
    with _client(factory, user=admin, admin=admin) as client:
        result = client.post(route, json=_payload(hospital.id, **access))
        assert result.headers["cache-control"] == "no-store"
        assert result.status_code == 201, result.text
        env_id = result.json()["id"]
        assert all(result.json()[k] == v for k, v in access.items())
        assert "redacted.invalid" not in result.text
        assert "portal.example.test" not in client.get(route).text
        patch = client.patch(f"{route}/{env_id}", json={"instructions": "测试说明"})
        assert patch.headers["cache-control"] == "no-store"
        assert all(patch.json()[k] == v for k, v in access.items())
        response = client.get(detail)
        assert "no-store" in response.headers["cache-control"]
        assert "portal.example.test" in response.text and "redacted.invalid" not in response.text
    with factory() as db:
        env = db.get(RemoteEnvironment, uuid.UUID(env_id))
        env.status = RemoteEnvironmentStatus.ENABLED
        assert env.vpn_entry == "https://redacted.invalid/vpn"
        for row in db.scalars(select(AuditLog).where(AuditLog.object_id == env.id)):
            assert "example.test" not in str(row.change_summary)
        db.commit()
    monkeypatch.setattr(get_settings(), "hospital_access_enforced", False)
    with _client(factory, user=operator) as client:
        response = client.get(detail)
        assert response.status_code == 200 and "example.test" not in response.text
    monkeypatch.setattr(get_settings(), "hospital_access_enforced", True)
    with _client(factory, user=operator) as client:
        assert client.get(detail).status_code == 404
        with factory() as db:
            grant = HospitalAccessGrant(user_id=operator.id, hospital_id=hospital.id)
            db.add(grant)
            db.commit()
        result = client.get(detail)
        assert result.status_code == 200 and all(
            result.json()["remote_environments"][0][k] == v for k, v in access.items()
        )
        assert "redacted.invalid" not in result.text
        assert "example.test" not in client.get(route).text
        assert client.patch(f"{route}/{env_id}", json=access).status_code == 403
        with factory() as db:
            db.delete(db.get(HospitalAccessGrant, grant.id))
            db.commit()
        assert client.get(detail).status_code == 404
    with _client(factory, user=admin, admin=admin) as client:
        result = client.patch(
            f"{route}/{env_id}", json={"access_bastion_url": "   ", "status": "MAINTENANCE"}
        )
        assert result.status_code == 200 and result.json()["access_bastion_url"] is None
        assert result.json()["access_vpn_entry"] == access["access_vpn_entry"]
        assert result.json()["bastion_configured"] is True


@pytest.mark.parametrize(
    "field,value",
    [
        ("access_vpn_entry", "https://user:secret@example.test"),
        ("access_vpn_entry", "bad host"),
        ("access_vpn_entry", "https://vpn.example.test?token=secret"),
        ("access_vpn_entry", "example.test:99999"),
        ("access_vpn_entry", "[::1]unexpected"),
        ("access_bastion_url", "javascript:alert(1)"),
        ("access_bastion_url", "https://example.test/#secret"),
        ("access_bastion_url", "https://invalid:bad"),
        ("access_bastion_url", "https://example.test/%40secret"),
    ],
)
def test_access_address_rejected_without_echo(remote_context, field, value):
    factory, hospital, _, admin = remote_context
    with _client(factory, user=admin, admin=admin) as client:
        response = client.post(
            "/api/v1/remote-environments", json=_payload(hospital.id, **{field: value})
        )
        assert response.status_code == 422
        assert response.json()["error"]["code"] in {"INVALID_VPN_ENTRY", "INVALID_BASTION_URL"}
        assert value not in response.text
    with factory() as db:
        assert db.scalar(select(RemoteEnvironment)) is None
