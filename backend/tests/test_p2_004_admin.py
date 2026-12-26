from __future__ import annotations

import uuid
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.api.dependencies import get_db
from app.auth.local import hash_password
from app.db.base import Base
from app.db.models import (
    AuditLog,
    EnvironmentType,
    GuacamoleRevokeOutbox,
    Hospital,
    LdapIdentityState,
    LocalCredential,
    ProxmoxStatus,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    RemoteSession,
    User,
    UserRole,
    UserStatus,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseReleaseRetry,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
    utcnow,
)
from app.main import create_app
from app.workspaces.service import retry_release_revokes


@pytest.fixture
def admin_context(tmp_path) -> Generator[tuple[sessionmaker[Session], User, User], None, None]:
    engine = create_engine(f"sqlite:///{(tmp_path / 'p2_004.db').as_posix()}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    with factory() as session:
        admin = User(id=uuid.uuid4(), name="脱敏管理员", role=UserRole.ADMIN)
        operator = User(id=uuid.uuid4(), name="脱敏操作员", role=UserRole.OPERATOR)
        hospital = Hospital(
            id=uuid.uuid4(),
            external_hospital_id="redacted-hospital-id",
            feishu_record_id="redacted-record-id",
            name="脱敏医院",
        )
        session.add_all([admin, operator, hospital])
        session.flush()
        session.add_all(
            [
                LocalCredential(
                    user_id=admin.id,
                    username="admin",
                    password_hash=hash_password("Admin-Password-123!"),
                    password_must_change=False,
                ),
                LocalCredential(
                    user_id=operator.id,
                    username="operator",
                    password_hash=hash_password("Operator-Password-123!"),
                    password_must_change=False,
                ),
            ]
        )
        environment = RemoteEnvironment(
            id=uuid.uuid4(),
            hospital_id=hospital.id,
            name="脱敏生产环境",
            environment_type=EnvironmentType.PRODUCTION,
            workspace_policy=WorkspacePolicy.DEDICATED,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        now = utcnow()
        instance = WorkspaceInstance(
            id=uuid.uuid4(),
            dedicated_environment_id=environment.id,
            proxmox_node="redacted-node",
            proxmox_vm_id=100,
            vm_name="脱敏工作空间",
            vm_ip="192.0.2.10",
            status=WorkspaceInstanceStatus.IN_USE,
            proxmox_status=ProxmoxStatus.RUNNING,
            proxmox_last_synced_at=now,
        )
        old_instance = WorkspaceInstance(
            id=uuid.uuid4(),
            dedicated_environment_id=environment.id,
            proxmox_node="redacted-node",
            proxmox_vm_id=101,
            vm_name="脱敏离线空间",
            status=WorkspaceInstanceStatus.OFFLINE,
            proxmox_status=ProxmoxStatus.RUNNING,
            proxmox_last_synced_at=now - timedelta(hours=2),
        )
        session.add_all([environment, instance, old_instance])
        session.flush()
        lease = WorkspaceLease(
            id=uuid.uuid4(),
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.IN_USE,
            reason="内部测试原因，不应通过管理员 API 回显",
            started_at=now - timedelta(minutes=20),
            expected_end_at=now + timedelta(hours=2),
            last_activity_at=now - timedelta(minutes=2),
        )
        session.add(lease)
        session.flush()
        session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=lease.id))
        session.add(
            AuditLog(
                id=uuid.uuid4(),
                actor_user_id=operator.id,
                action="LEASE_ACQUIRED",
                object_type="WORKSPACE_LEASE",
                object_id=lease.id,
                result="SUCCESS",
                source_ip="192.0.2.20",
                change_summary={"secret": "should-not-return"},
                occurred_at=now - timedelta(minutes=10),
            )
        )
        session.commit()
        yield factory, admin, operator
    engine.dispose()


def _client(
    factory: sessionmaker[Session], *, admin: User | None, operator: User | None = None
) -> TestClient:
    application = create_app()

    def override_db() -> Generator[Session, None, None]:
        with factory() as session:
            yield session

    application.dependency_overrides[get_db] = override_db
    if admin is not None and operator is not None:
        raise ValueError("choose one authenticated test user")
    client = TestClient(application)
    user = admin or operator
    if user is not None:
        username = "admin" if user.role == UserRole.ADMIN else "operator"
        password = (
            "Admin-Password-123!" if user.role == UserRole.ADMIN else "Operator-Password-123!"
        )
        login = client.post(
            "/api/v1/auth/local/login",
            json={"username": username, "password": password},
        )
        assert login.status_code == 200
    return client


def test_admin_summary_and_lease_query_are_deidentified_and_paginated(admin_context) -> None:
    factory, admin, operator = admin_context
    with _client(factory, admin=admin) as client:
        summary = client.get("/api/v1/admin/workspaces/summary")
        assert summary.status_code == 200
        assert summary.json()["workspace_total"] == 2
        assert summary.json()["occupied_count"] == 1
        assert summary.json()["active_lease_count"] == 1
        assert summary.json()["snapshot_stale_count"] == 1

        response = client.get(
            "/api/v1/admin/workspace-leases",
            params={"current_only": "true", "offset": 0, "limit": 1},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["total"] == 1
        assert body["offset"] == 0
        assert body["limit"] == 1
        item = body["items"][0]
        assert item["started_at"].endswith("Z")
        assert item["expected_end_at"].endswith("Z")
        assert item["last_activity_at"].endswith("Z")
        assert item["user_name"] == "脱敏操作员"
        assert item["consistency"] == "CONSISTENT"
        assert item["proxmox"]["state"] == "FRESH"
        assert "192.0.2.10" not in response.text
        assert "redacted-node" not in response.text
        assert "内部测试原因" not in response.text

        filtered = client.get(
            "/api/v1/admin/workspace-leases", params={"user_id": str(operator.id)}
        )
        assert filtered.status_code == 200
        assert filtered.json()["total"] == 1
        time_filtered = client.get(
            "/api/v1/admin/workspace-leases",
            params={
                "started_from": "2000-01-01T00:00:00Z",
                "started_to": "2100-01-01T00:00:00Z",
            },
        )
        assert time_filtered.status_code == 200
        assert time_filtered.json()["total"] == 1


def test_admin_can_locate_exact_historical_lease_among_reused_instances(admin_context) -> None:
    factory, admin, operator = admin_context
    with factory() as session:
        active = session.scalars(select(WorkspaceLease)).one()
        old_id = uuid.uuid4()
        old = WorkspaceLease(
            id=old_id,
            workspace_instance_id=active.workspace_instance_id,
            remote_environment_id=active.remote_environment_id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASED,
            reason="历史租约的内部原因",
            started_at=active.started_at - timedelta(hours=2),
            expected_end_at=active.started_at - timedelta(hours=1),
            released_at=active.started_at - timedelta(minutes=30),
        )
        session.add(old)
        session.commit()
        active_id = active.id

    endpoint = "/api/v1/admin/workspace-leases"
    with _client(factory, admin=admin) as client:
        historical = client.get(endpoint, params={"lease_id": str(old_id), "limit": 1})
        assert historical.status_code == 200
        assert historical.json()["total"] == 1
        (record,) = historical.json()["items"]
        assert record["lease_id"] == str(old_id)
        assert record["status"] == "RELEASED"
        assert "历史租约的内部原因" not in historical.text
        assert str(active_id) not in historical.text

        current = client.get(endpoint, params={"lease_id": str(active_id), "current_only": True})
        assert current.status_code == 200
        assert [item["lease_id"] for item in current.json()["items"]] == [str(active_id)]
        absent = client.get(endpoint, params={"lease_id": str(uuid.uuid4())})
        assert absent.status_code == 200
        assert absent.json()["total"] == 0
        assert absent.json()["items"] == []
        invalid = client.get(endpoint, params={"lease_id": "not-a-lease-id"})
        assert invalid.status_code == 422

    with _client(factory, admin=None, operator=operator) as client:
        assert client.get(endpoint, params={"lease_id": str(old_id)}).status_code == 403
    with _client(factory, admin=None) as client:
        assert client.get(endpoint, params={"lease_id": str(old_id)}).status_code == 401


def test_admin_lease_due_sort_is_stable_before_pagination(admin_context) -> None:
    factory, admin, operator = admin_context
    due = datetime(2026, 8, 11, 4)
    tie_earlier_id, tie_later_id, latest_id = (uuid.UUID(int=number) for number in (1, 2, 3))
    with factory() as session:
        active = session.scalars(select(WorkspaceLease)).one()
        for identifier, relative_start, relative_due in (
            (tie_earlier_id, -1, 0),
            (tie_later_id, -2, 0),
            (latest_id, -3, 10),
        ):
            session.add(
                WorkspaceLease(
                    id=identifier,
                    workspace_instance_id=active.workspace_instance_id,
                    remote_environment_id=active.remote_environment_id,
                    user_id=operator.id,
                    status=WorkspaceLeaseStatus.RELEASED,
                    started_at=due + timedelta(hours=relative_start),
                    expected_end_at=due + timedelta(hours=relative_due),
                    released_at=due,
                )
            )
        session.commit()

    endpoint = "/api/v1/admin/workspace-leases"
    with _client(factory, admin=admin) as client:
        for sort, expected in (
            ("due_asc", [tie_later_id, tie_earlier_id, latest_id]),
            ("due_desc", [latest_id, tie_later_id, tie_earlier_id]),
            (None, [tie_earlier_id, tie_later_id, latest_id]),
        ):
            paged_ids = []
            for offset in range(0, 3, 2):
                params = {"scope": "history", "limit": 2, "offset": offset}
                if sort is not None:
                    params["sort"] = sort
                response = client.get(endpoint, params=params)
                assert response.status_code == 200
                assert response.json()["total"] == 3
                paged_ids.extend(item["lease_id"] for item in response.json()["items"])
            assert paged_ids == [str(identifier) for identifier in expected]
        assert client.get(endpoint, params={"sort": "unknown"}).status_code == 422


def test_admin_lease_query_detects_orphan_active_lease(admin_context) -> None:
    factory, admin, _operator = admin_context
    with factory() as session:
        session.query(WorkspaceLeaseSlot).delete()
        session.commit()
    with _client(factory, admin=admin) as client:
        response = client.get("/api/v1/admin/workspace-leases", params={"current_only": "true"})
        assert response.status_code == 200
        assert response.json()["items"][0]["consistency"] == "ORPHAN_ACTIVE_LEASE"


def test_admin_lease_query_exposes_fixed_force_release_alert(admin_context) -> None:
    factory, admin, _operator = admin_context
    with factory() as session:
        lease = session.scalar(select(WorkspaceLease))
        assert lease is not None
        lease.status = WorkspaceLeaseStatus.RELEASING
        lease.force_release_requested = True
        lease.last_activity_at = utcnow() - timedelta(minutes=5)
        session.add(
            GuacamoleRevokeOutbox(
                lease_id=lease.id,
                launch_reference=f"remote-launch:{uuid.uuid4()}",
                reason="FORCE_RELEASED",
                status="SUCCEEDED",
                next_attempt_at=utcnow(),
            )
        )
        session.commit()

    with _client(factory, admin=admin) as client:
        response = client.get("/api/v1/admin/workspace-leases", params={"current_only": True})
        assert response.status_code == 200
        item = response.json()["items"][0]
        assert item["release_delivery_status"] == "WAITING_FOR_DISCONNECT"
        assert item["release_error_code"] == "GUACAMOLE_DISCONNECT_TIMEOUT"


def test_lease_picker_scopes_searches_and_never_exposes_credentials(admin_context):
    factory, admin, operator = admin_context
    path = "/api/v1/admin/workspace-lease-options"
    base = {"scope": "current"}
    with _client(factory, admin=None, operator=operator) as client:
        assert client.get(path, params={**base, "kind": "user"}).status_code == 403
    with factory() as session:
        session.get(User, operator.id).status = UserStatus.DISABLED
        session.add(
            LdapIdentityState(
                user_id=operator.id,
                directory_id="qa",
                object_guid=uuid.uuid4(),
                login_name="sample.domain@example.test",
            )
        )
        env = session.scalars(select(RemoteEnvironment)).one()
        env.status = RemoteEnvironmentStatus.DISABLED
        session.commit()
    with _client(factory, admin=admin) as client:
        for kind, q in [
            ("user", "operator"),
            ("user", "sample.domain"),
            ("hospital", "redacted-hospital"),
            ("environment", "生产"),
            ("asset", "VM 100"),
            ("asset", "脱敏工作"),
        ]:
            response = client.get(path, params={**base, "kind": kind, "q": q})
            assert response.status_code == 200, response.text
            (row,) = response.json()["items"]
            assert "192.0.2.10" not in response.text and "password" not in response.text
            if kind in ("user", "environment"):
                assert "已停用" in row["detail"]
            assert client.get(path, params={"kind": kind, "scope": "history"}).json()["items"] == []
        for key in ("remote_environment_id", "hospital_id"):
            assert (
                client.get(path, params={**base, "kind": "asset", key: str(uuid.uuid4())}).json()[
                    "items"
                ]
                == []
            )
        filters = {
            "hospital_name": "redacted-hospital",
            "environment_name": "生产",
            "asset": "100",
            "user_name": "sample.domain",
        }
        for key in filters:
            assert (
                client.get(
                    "/api/v1/admin/workspace-leases", params={**base, **filters, key: "other"}
                ).json()["total"]
                == 0
            )
        assert (
            client.get("/api/v1/admin/workspace-leases", params={**base, **filters}).json()["total"]
            == 1
        )


def test_admin_lease_hospital_keyword_search(admin_context) -> None:
    factory, admin, _ = admin_context
    with factory() as session:
        hospital = session.scalars(select(Hospital)).one()
        hospital.name = "示例市第一医院（东区）"
        key = str(hospital.id)
        session.commit()
    url = "/api/v1/admin/workspace-leases"
    with _client(factory, admin=admin) as client:
        assert client.get(url, params={"hospital_id": "示例市第一医院"}).status_code == 422
        for keyword in ("示例市第一医院（东区）", "  第一医院  ", "东区"):
            response = client.get(url, params={"hospital_name": keyword, "scope": "current"})
            assert response.status_code == 200
            assert response.json()["total"] == 1
        for keyword in ("另一个", "%", "_", "/"):
            assert client.get(url, params={"hospital_name": keyword}).json()["total"] == 0
        assert client.get(url, params={"hospital_id": key}).json()["total"] == 1
        assert client.get(url, params={"hospital_name": "长" * 256}).status_code == 422


def test_admin_current_view_includes_orphan_sessions_without_double_counting_status(
    admin_context,
) -> None:
    factory, admin, operator = admin_context
    with factory() as session:
        offline_instance = session.scalar(
            select(WorkspaceInstance).where(
                WorkspaceInstance.status == WorkspaceInstanceStatus.OFFLINE
            )
        )
        environment = session.scalar(select(RemoteEnvironment))
        assert offline_instance is not None
        assert environment is not None
        now = utcnow()
        orphan_lease = WorkspaceLease(
            id=uuid.uuid4(),
            workspace_instance_id=offline_instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASED,
            started_at=now - timedelta(hours=1),
            expected_end_at=now - timedelta(minutes=30),
            released_at=now - timedelta(minutes=10),
        )
        ended_lease = WorkspaceLease(
            id=uuid.uuid4(),
            workspace_instance_id=offline_instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.EXPIRED,
            started_at=now - timedelta(hours=3),
            expected_end_at=now - timedelta(hours=2),
            released_at=now - timedelta(hours=2),
        )
        session.add_all([orphan_lease, ended_lease])
        session.flush()
        session.add(
            RemoteSession(
                id=uuid.uuid4(),
                lease_id=orphan_lease.id,
                guacamole_session_id=f"orphan-{uuid.uuid4().hex}",
                connected_at=now - timedelta(minutes=5),
            )
        )
        session.commit()

    with _client(factory, admin=admin) as client:
        summary = client.get("/api/v1/admin/workspaces/summary")
        assert summary.status_code == 200
        body = summary.json()
        assert body["workspace_total"] == 2
        assert body["occupied_count"] == 2
        assert body["offline_count"] == 0
        assert body["abnormal_count"] == 0

        current = client.get("/api/v1/admin/workspace-leases", params={"current_only": "true"})
        assert current.status_code == 200
        current_body = current.json()
        assert current_body["total"] == 2
        assert any(
            item["consistency"] == "ORPHAN_ACTIVE_SESSION" and item["current_occupancy"] is True
            for item in current_body["items"]
        )
        scoped_current = client.get(
            "/api/v1/admin/workspace-leases", params={"scope": "current"}
        ).json()
        assert scoped_current["total"] == 2
        assert [item["lease_id"] for item in scoped_current["items"]] == [
            item["lease_id"] for item in current_body["items"]
        ]
        scoped_history = client.get(
            "/api/v1/admin/workspace-leases", params={"scope": "history", "limit": 1}
        ).json()
        assert scoped_history["total"] == 1
        assert [item["lease_id"] for item in scoped_history["items"]] == [str(ended_lease.id)]
        assert scoped_history["items"][0]["current_occupancy"] is False
        for keyword, count in (("脱敏", 1), ("另一家", 0)):
            result = client.get(
                "/api/v1/admin/workspace-leases",
                params={"scope": "history", "hospital_name": keyword, "limit": 1},
            ).json()
            assert result["total"] == count
            assert result["items"] == (scoped_history["items"] if count else [])
        all_leases = client.get("/api/v1/admin/workspace-leases").json()
        assert all_leases["total"] == 3


def test_private_search_scope_counts_order_and_restricted_fields(admin_context) -> None:
    factory, admin, operator = admin_context
    endpoint = "/api/v1/admin/audit-logs/search"
    with factory.begin() as session:
        for index, result in enumerate(["SUCCESS", "FAILURE", "FAILURE"]):
            session.add(AuditLog(
                actor_user_id=operator.id, action="AUTH_LOGIN", object_type="USER",
                result=result, object_id=operator.id, occurred_at=datetime(2025, 1, index + 1),
                change_summary={"login_ref": "a" * 24 if index == 1 else "PRIVATE_MARKER"},
            ))
    with _client(factory, admin=admin) as client:
        query = {"keyword": "OPERatOR", "category": "LOGIN", "limit": 1, "sort": "oldest"}
        result = client.post(endpoint, json=query)
        assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
        assert result.json()["result_counts"] == {"SUCCESS": 1, "FAILURE": 2}
        assert result.json()["items"][0]["result"] == "SUCCESS"
        for index, expected in [(1, "a" * 24), (2, None)]:
            page = client.post(endpoint, json={**query, "offset": index})
            assert "PRIVATE_MARKER" not in page.text
            assert page.json()["items"][0]["login_ref"] == expected
            assert page.json()["total"] == 3
        assert client.post(endpoint, json={"keyword": "%_"}).json()["total"] == 0
        assert client.post(endpoint, json={"keyword": "a\nb"}).status_code == 422
        assert client.post(endpoint + "?q=test", json=query).status_code == 422
        for path, body in [
            ("hospitals", {"q": "脱敏"}), ("remote-environments", {"name": "脱敏"}),
            ("admin/access-users", {"q": "operator"}), ("admin/access-groups", {"q": "name"}),
            ("admin/grant-rules", {"q": "a"}), ("admin/workspace-leases", {"asset": "VM 100"}),
            ("admin/remote-environment-options", {"name": "脱敏"}),
            ("admin/workspace-lease-options", {"scope": "current", "kind": "asset", "q": "100"}),
            ("admin/collaboration-audit", {"guest": "a"}),
            ("admin/file-transfer-audit", {"operator_name": "a"}),
        ]:
            search = client.post(f"/api/v1/{path}/search", json=body)
            assert search.status_code == 200, (path, search.text)
    with _client(factory, admin=None, operator=operator) as client:
        assert client.post(endpoint, json=query).status_code == 403


def test_admin_audit_query_filters_and_never_returns_sensitive_fields(admin_context) -> None:
    factory, admin, operator = admin_context
    with factory() as session:
        audit = session.scalar(select(AuditLog))
        assert audit is not None
        object_id = str(audit.object_id)
    with _client(factory, admin=admin) as client:
        response = client.get(
            "/api/v1/admin/audit-logs",
            params={
                "actor_user_id": str(operator.id),
                "object_type": "WORKSPACE_LEASE",
                "object_id": object_id,
            },
        )
        assert response.status_code == 200
        body = response.json()
        assert body["total"] == 1
        assert body["items"][0]["actor_name"] == "脱敏操作员"
        assert body["items"][0]["occurred_at"].endswith("Z")
        assert "source_ip" not in response.text
        assert "should-not-return" not in response.text
        assert "change_summary" not in response.text

        page_one = client.get("/api/v1/admin/audit-logs", params={"limit": 1, "offset": 0})
        page_two = client.get("/api/v1/admin/audit-logs", params={"limit": 1, "offset": 1})
        assert page_one.status_code == page_two.status_code == 200
        if page_two.json()["items"]:
            assert page_one.json()["items"][0]["id"] != page_two.json()["items"][0]["id"]

        time_filtered = client.get(
            "/api/v1/admin/audit-logs",
            params={
                "occurred_from": "2000-01-01T00:00:00Z",
                "occurred_to": "2100-01-01T00:00:00Z",
            },
        )
        assert time_filtered.status_code == 200
        assert time_filtered.json()["total"] >= 1


def test_admin_audit_reads_only_public_named_rule_changes(admin_context) -> None:
    factory, admin, operator = admin_context
    rule_id, operation_id = uuid.uuid4(), uuid.uuid4()
    metadata = {
        "name": "规则新名",
        "user_id": str(operator.id),
        "group_id": None,
        "starts_at": None,
        "expires_at": None,
        "private_note": "internal-named-rule-sentinel",
    }
    with factory.begin() as session:
        hospital = str(session.scalar(select(Hospital.id)))
        session.add(
            AuditLog(
                actor_user_id=admin.id,
                action="HOSPITAL_GRANT_RULE_UPDATED",
                object_type="HOSPITAL_GRANT_RULE",
                object_id=rule_id,
                result="SUCCESS",
                change_summary={
                    "rule_id": str(rule_id),
                    "operation_id": str(operation_id),
                    "before": {**metadata, "name": "规则原名"},
                    "after": metadata,
                    "added_hospital_ids": [hospital],
                    "removed_hospital_ids": [],
                },
            )
        )
    with _client(factory, admin=admin) as client:
        response = client.get(
            "/api/v1/admin/audit-logs", params={"category": "OPERATION", "object_id": str(rule_id)}
        )
        assert response.status_code == 200
        (row,) = response.json()["items"]
        assert row["access_operation_id"] == str(operation_id)
        assert row["rule_change"]["before"]["name"] == "规则原名"
        assert row["rule_change"]["after"]["name"] == "规则新名"
        assert row["rule_change"]["added_hospital_ids"] == [hospital]
        assert "internal-named-rule-sentinel" not in response.text


def test_admin_audit_links_both_sides_of_a_grant_transfer(admin_context) -> None:
    factory, admin, operator = admin_context
    operation_id, source_grant, target_grant, source_group = (uuid.uuid4() for _ in range(4))
    action = "HOSPITAL_ACCESS_GRANT_TRANSFERRED"
    with factory.begin() as session:
        session.add(
            AuditLog(
                actor_user_id=admin.id,
                action=action,
                object_type="HOSPITAL_ACCESS_GRANT",
                object_id=source_grant,
                result="SUCCESS",
                change_summary={
                    "hospital_id": str(session.scalar(select(Hospital.id))),
                    "from_group_id": str(source_group),
                    "from_user_id": None,
                    "to_user_id": str(operator.id),
                    "to_group_id": None,
                    "source_grant_id": str(source_grant),
                    "target_grant_id": str(target_grant),
                    "operation_id": str(operation_id),
                    "unused_field": "internal-transfer-data",
                },
            )
        )
    with _client(factory, admin=admin) as client:
        response = client.get(
            "/api/v1/admin/audit-logs", params={"category": "OPERATION", "action": action}
        )
        assert response.status_code == 200
        (row,) = response.json()["items"]
        assert row["access_operation_id"] == str(operation_id)
        change = row["access_change"]
        assert change["from_group_id"] == str(source_group)
        assert change["to_user_id"] == str(operator.id)
        assert change["source_grant_id"] == str(source_grant)
        assert change["target_grant_id"] == str(target_grant)
        assert "internal-transfer-data" not in response.text


def test_admin_audit_displays_only_valid_grant_windows(admin_context) -> None:
    factory, admin, operator = admin_context
    action = "HOSPITAL_ACCESS_GRANT_RESCHEDULED"
    with factory.begin() as session:
        hospital_id = session.scalar(select(Hospital.id))
        good = {
            "user_id": str(operator.id),
            "hospital_id": str(hospital_id),
            "before_starts_at": None,
            "before_expires_at": "2030-01-01T00:00:00Z",
            "starts_at": None,
            "expires_at": "2030-02-01T00:00:00Z",
            "private_diagnostic": "internal-sentinel",
        }
        IDs = [uuid.uuid4(), uuid.uuid4()]
        for object_id, summary in zip(
            IDs, (good, {**good, "before_expires_at": "malformed"}), strict=True
        ):
            session.add(
                AuditLog(
                    actor_user_id=admin.id,
                    action=action,
                    object_type="HOSPITAL_ACCESS_GRANT",
                    object_id=object_id,
                    result="SUCCESS",
                    change_summary=summary,
                )
            )
    with _client(factory, admin=admin) as client:
        result = client.get(
            "/api/v1/admin/audit-logs", params={"category": "OPERATION", "action": action}
        )
        assert result.status_code == 200
        rows = {row["object_id"]: row for row in result.json()["items"]}
        assert rows[str(IDs[0])]["access_change"]["before_starts_at"] is None
        assert rows[str(IDs[0])]["access_change"]["before_expires_at"] == "2030-01-01T00:00:00Z"
        assert rows[str(IDs[0])]["access_change"]["expires_at"] == "2030-02-01T00:00:00Z"
        assert rows[str(IDs[1])]["access_change"] is None
        assert "internal-sentinel" not in result.text


def test_admin_audit_categories_filter_before_pagination_and_allowlist_metadata(
    admin_context,
) -> None:
    factory, admin, operator = admin_context
    start = datetime(2025, 3, 1, 0, 0)
    with factory() as session:
        environment = session.scalar(select(RemoteEnvironment))
        assert environment is not None
        session.add_all(
            [
                AuditLog(
                    id=uuid.UUID(int=1),
                    action="AUTH_LOGIN_FAILED",
                    object_type="AUTHENTICATION",
                    result="FAILURE",
                    source_ip="192.0.2.23",
                    change_summary={
                        "provider": "local",
                        "reason": "invalid_credentials",
                        "raw": "arbitrary-legacy-input",
                    },
                    occurred_at=start,
                ),
                AuditLog(
                    id=uuid.UUID(int=2),
                    actor_user_id=operator.id,
                    action="AUTH_LOGOUT",
                    object_type="USER",
                    object_id=operator.id,
                    result="SUCCESS",
                    change_summary={"provider": "feishu"},
                    occurred_at=start,
                ),
                AuditLog(
                    id=uuid.UUID(int=3),
                    action="AUTH_LOGIN",
                    object_type="AUTHENTICATION",
                    result="FAILURE",
                    change_summary={"provider": "unknown", "reason": "arbitrary-legacy-input"},
                    occurred_at=start + timedelta(minutes=1),
                ),
                AuditLog(
                    actor_user_id=admin.id,
                    action="USER_PASSWORD_RESET",
                    object_type="USER",
                    object_id=operator.id,
                    result="SUCCESS",
                    change_summary={"provider": "local"},
                    occurred_at=start,
                ),
                AuditLog(
                    actor_user_id=admin.id,
                    action="REMOTE_ENVIRONMENT_UPDATED",
                    object_type="REMOTE_ENVIRONMENT",
                    object_id=environment.id,
                    result="SUCCESS",
                    change_summary={
                        "fields": ["status", "arbitrary-legacy-input", "status", "name"]
                    },
                    occurred_at=start,
                ),
                AuditLog(
                    actor_user_id=operator.id,
                    action="LEASE_ACQUIRE_FAILED",
                    object_type="REMOTE_ENVIRONMENT",
                    object_id=environment.id,
                    result="FAILURE",
                    change_summary={"error_code": "WORKSPACE_BUSY"},
                    occurred_at=start,
                ),
            ]
        )
        session.commit()

    with _client(factory, admin=admin) as client:
        endpoint = "/api/v1/admin/audit-logs"
        bounds = {
            "occurred_from": "2025-03-01T08:00:00+08:00",
            "occurred_to": "2025-03-01T08:01:00+08:00",
        }
        login = client.get(endpoint, params={**bounds, "category": "LOGIN", "limit": 1})
        assert login.status_code == 200
        assert login.headers["cache-control"] == "no-store"
        assert login.json()["total"] == 2
        logout = login.json()["items"][0]
        assert logout["action"] == "AUTH_LOGOUT"
        assert logout["object_name"] == operator.name
        assert logout["auth_method"] is None

        next_page = client.get(
            endpoint, params={**bounds, "category": "LOGIN", "limit": 1, "offset": 1}
        )
        failed_login = next_page.json()["items"][0]
        assert failed_login["action"] == "AUTH_LOGIN_FAILED"
        assert failed_login["object_name"] is None
        assert failed_login["auth_method"] == "LOCAL"
        assert failed_login["reason_code"] == "INVALID_CREDENTIALS"
        assert "192.0.2.23" not in next_page.text
        assert "arbitrary-legacy-input" not in next_page.text

        upper = client.get(
            endpoint,
            params={
                "category": "LOGIN",
                "occurred_from": bounds["occurred_to"],
                "occurred_to": "2025-03-01T08:02:00+08:00",
            },
        ).json()["items"][0]
        assert upper["reason_code"] is None
        assert upper["auth_method"] is None

        password = client.get(endpoint, params={**bounds, "category": "PASSWORD"}).json()
        assert password["total"] == 1
        assert password["items"][0]["action"] == "USER_PASSWORD_RESET"
        assert password["items"][0]["object_name"] == operator.name

        operation = client.get(endpoint, params={**bounds, "category": "OPERATION"})
        assert "arbitrary-legacy-input" not in operation.text
        operations = {item["action"]: item for item in operation.json()["items"]}
        assert set(operations) == {"REMOTE_ENVIRONMENT_UPDATED", "LEASE_ACQUIRE_FAILED"}
        assert operations["REMOTE_ENVIRONMENT_UPDATED"]["object_name"] == "脱敏生产环境"
        assert operations["REMOTE_ENVIRONMENT_UPDATED"]["detail_fields"] == ["name", "status"]
        assert operations["LEASE_ACQUIRE_FAILED"]["reason_code"] == "WORKSPACE_BUSY"

        explicit_action = client.get(
            endpoint, params={**bounds, "category": "OPERATION", "action": "AUTH_LOGIN_FAILED"}
        )
        assert explicit_action.json()["total"] == 0
        assert client.get(endpoint, params={"category": "UNKNOWN"}).status_code == 422


def test_operator_cannot_access_admin_queries(admin_context) -> None:
    factory, _admin, operator = admin_context
    with _client(factory, admin=None, operator=operator) as client:
        for path in (
            "/api/v1/admin/workspaces/summary",
            "/api/v1/admin/workspaces/occupancy-trend",
            "/api/v1/admin/workspace-leases",
            "/api/v1/admin/audit-logs",
        ):
            assert client.get(path).status_code == 403

    with _client(factory, admin=None) as client:
        for path in (
            "/api/v1/admin/workspaces/summary",
            "/api/v1/admin/workspaces/occupancy-trend",
            "/api/v1/admin/workspace-leases",
            "/api/v1/admin/audit-logs",
        ):
            assert client.get(path).status_code == 401


def test_occupancy_trend_and_day_details_share_actual_lease_intervals(
    admin_context, monkeypatch
) -> None:
    factory, admin, operator = admin_context
    # 16:00 UTC begins the next day in Beijing.
    start = datetime(2026, 11, 24, 16)
    day_two = start + timedelta(days=1)
    as_of = day_two + timedelta(days=1, hours=6)
    monkeypatch.setattr("app.api.admin_workspaces.utcnow", lambda: as_of)
    with factory() as session:
        first = session.scalars(select(WorkspaceLease)).one()
        first.started_at = start - timedelta(hours=1)
        first.expected_end_at = first.started_at + timedelta(minutes=5)
        first.released_at = start + timedelta(hours=3)
        first.status = WorkspaceLeaseStatus.RELEASED
        first_id = str(first.id)
        other = session.scalars(
            select(WorkspaceInstance.id).where(WorkspaceInstance.id != first.workspace_instance_id)
        ).one()

        def lease(
            instance: uuid.UUID,
            begins: datetime,
            ends: datetime | None,
            status: WorkspaceLeaseStatus = WorkspaceLeaseStatus.RELEASED,
        ) -> WorkspaceLease:
            row = WorkspaceLease(
                id=uuid.uuid4(),
                workspace_instance_id=instance,
                remote_environment_id=first.remote_environment_id,
                user_id=operator.id,
                status=status,
                started_at=begins,
                expected_end_at=begins + timedelta(minutes=5),
                released_at=ends,
            )
            session.add(row)
            return row

        lease(first.workspace_instance_id, start + timedelta(hours=1), start + timedelta(hours=2))
        lease(other, first.released_at, start + timedelta(hours=4))
        current = lease(
            other, day_two + timedelta(hours=1), None, WorkspaceLeaseStatus.DISCONNECTED
        )
        current_id = str(current.id)
        lease(
            first.workspace_instance_id,
            day_two + timedelta(hours=2),
            day_two + timedelta(hours=3),
        )
        lease(first.workspace_instance_id, day_two, None)  # terminal, actual end unknown
        lease(first.workspace_instance_id, start + timedelta(hours=1), start + timedelta(hours=1))
        lease(
            first.workspace_instance_id,
            as_of + timedelta(minutes=1),
            None,
            WorkspaceLeaseStatus.LEASED,
        )
        session.commit()

    trend_path = "/api/v1/admin/workspaces/occupancy-trend"
    details_path = "/api/v1/admin/workspace-leases"
    with _client(factory, admin=admin) as client:
        response = client.get(trend_path)
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        trend = response.json()
        assert trend["as_of"] == "2026-11-26T22:00:00Z"
        assert trend["days"] == [
            {"date": f"2026-11-{day}", "peak_occupied": peak}
            for day, peak in zip(range(21, 28), [0, 0, 0, 1, 1, 2, 1], strict=True)
        ]
        month = client.get(trend_path, params={"days": 30}).json()["days"]
        assert len(month) == 30
        assert month[-7:] == trend["days"]
        assert client.get(trend_path, params={"days": 8}).status_code == 422

        first_day = client.get(details_path, params={"occupied_on": "2026-11-25"})
        assert first_day.status_code == 200
        assert first_day.json()["total"] == 3
        assert first_id in {item["lease_id"] for item in first_day.json()["items"]}

        second_day = client.get(
            details_path, params={"occupied_on": "2026-11-26", "limit": 1, "offset": 1}
        )
        assert second_day.status_code == 200
        assert second_day.json()["total"] == 2
        assert [item["lease_id"] for item in second_day.json()["items"]] == [current_id]
        today = client.get(details_path, params={"occupied_on": "2026-11-27"})
        assert [item["lease_id"] for item in today.json()["items"]] == [current_id]
        assert client.get(details_path, params={"occupied_on": "2026-11-28"}).json()["total"] == 0
        assert client.get(details_path, params={"occupied_on": "2026-11-31"}).status_code == 422
        assert client.get(details_path, params={"occupied_on": "0001-01-01"}).status_code == 422
        assert client.get(details_path, params={"occupied_on": "9999-12-31"}).json()["total"] == 0


def test_admin_release_recovery_is_deidentified_idempotent_and_operator_forbidden(
    admin_context,
) -> None:
    factory, admin, operator = admin_context
    with factory() as session:
        lease = session.scalar(select(WorkspaceLease))
        assert lease is not None
        lease.status = WorkspaceLeaseStatus.RELEASING
        lease.release_generation = 7
        lease.force_release_requested = True
        session.add(
            GuacamoleRevokeOutbox(
                lease_id=lease.id,
                launch_reference="remote-launch:historical-redacted",
                reason="FORCE_RELEASED",
                status="DEAD_LETTER",
                required_for_release=True,
                release_generation=7,
                next_attempt_at=utcnow(),
                last_error_code="GUACAMOLE_REVOKE_PERMANENT_FAILURE",
            )
        )
        session.commit()
        lease_id = lease.id

    with _client(factory, admin=admin) as client:
        diagnostic = client.get(f"/api/v1/admin/workspace-leases/{lease_id}/release-recovery")
        assert diagnostic.status_code == 200
        body = diagnostic.json()
        assert body["release_delivery_status"] == "FAILED"
        assert body["required_count"] == 1
        assert body["failed_count"] == 1
        assert body["blocker_reason"] == "REVOKE_DEAD_LETTER"
        assert "historical-redacted" not in diagnostic.text
        assert "launch_reference" not in diagnostic.text
        assert "release_generation" not in diagnostic.text
        assert "7" not in diagnostic.text

        retry = client.post(
            f"/api/v1/admin/workspace-leases/{lease_id}/release-recovery/retry",
            json={"idempotency_key": "release-retry-1"},
        )
        assert retry.status_code == 200
        assert retry.json()["rearmed_count"] == 1
        assert retry.json()["release_delivery_status"] == "REVOKE_PENDING"
        replay = client.post(
            f"/api/v1/admin/workspace-leases/{lease_id}/release-recovery/retry",
            json={"idempotency_key": "release-retry-1"},
        )
        assert replay.status_code == 200
        assert replay.json()["rearmed_count"] == 0

        # Idempotency records are durable, not a single last-key slot.  A
        # different key may re-arm a newly failed delivery, but replaying the
        # first key must never re-arm it again (A -> B -> A).
        with factory() as session:
            row = session.scalar(select(GuacamoleRevokeOutbox))
            assert row is not None
            row.status = "DEAD_LETTER"
            session.commit()
        retry_b = client.post(
            f"/api/v1/admin/workspace-leases/{lease_id}/release-recovery/retry",
            json={"idempotency_key": "release-retry-2"},
        )
        assert retry_b.status_code == 200
        assert retry_b.json()["rearmed_count"] == 1
        with factory() as session:
            row = session.scalar(select(GuacamoleRevokeOutbox))
            assert row is not None
            row.status = "DEAD_LETTER"
            session.commit()
        retry_a_again = client.post(
            f"/api/v1/admin/workspace-leases/{lease_id}/release-recovery/retry",
            json={"idempotency_key": "release-retry-1"},
        )
        assert retry_a_again.status_code == 200
        assert retry_a_again.json()["rearmed_count"] == 0
        assert "release_generation" not in retry_a_again.text
        assert "7" not in retry_a_again.text

    with _client(factory, admin=None, operator=operator) as client:
        assert (
            client.get(f"/api/v1/admin/workspace-leases/{lease_id}/release-recovery").status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/admin/workspace-leases/{lease_id}/release-recovery/retry",
                json={"idempotency_key": "operator-must-fail"},
            ).status_code
            == 403
        )

    with factory() as session:
        row = session.scalar(select(GuacamoleRevokeOutbox))
        assert row is not None and row.status == "DEAD_LETTER" and row.rearm_count == 2
        actions = session.scalars(select(AuditLog.action)).all()
        assert "LEASE_RELEASE_RETRY_REQUESTED" in actions
        audit_rows = session.scalars(
            select(AuditLog).where(AuditLog.action == "LEASE_RELEASE_RETRY_REQUESTED")
        ).all()
        assert audit_rows
        assert all("release_generation" not in str(row.change_summary) for row in audit_rows)
        assert all("7" not in str(row.change_summary) for row in audit_rows)
        retry_records = session.scalars(
            select(WorkspaceLeaseReleaseRetry).where(
                WorkspaceLeaseReleaseRetry.lease_id == lease_id
            )
        ).all()
        assert len(retry_records) == 2
        assert {record.rearmed_count for record in retry_records} == {1}


def test_admin_release_retry_same_key_is_idempotent_under_concurrent_calls(admin_context) -> None:
    factory, admin, _operator = admin_context
    with factory() as session:
        lease = session.scalar(select(WorkspaceLease))
        assert lease is not None
        lease.status = WorkspaceLeaseStatus.RELEASING
        lease.release_generation = 11
        row = GuacamoleRevokeOutbox(
            lease_id=lease.id,
            launch_reference="remote-launch:concurrent-retry",
            reason="FORCE_RELEASED",
            status="DEAD_LETTER",
            required_for_release=True,
            release_generation=11,
            next_attempt_at=utcnow(),
        )
        session.add(row)
        session.commit()
        lease_id = lease.id

    def invoke_retry() -> dict[str, object]:
        with factory() as session:
            return retry_release_revokes(
                session,
                lease_id=lease_id,
                admin_user_id=admin.id,
                idempotency_key="concurrent-retry-key",
            )

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _index: invoke_retry(), range(2)))

    assert sorted(bool(result["idempotent_replay"]) for result in results) == [False, True]
    with factory() as session:
        row = session.scalar(select(GuacamoleRevokeOutbox))
        assert row is not None
        assert row.rearm_count == 1
        records = session.scalars(
            select(WorkspaceLeaseReleaseRetry).where(
                WorkspaceLeaseReleaseRetry.lease_id == lease_id
            )
        ).all()
        assert len(records) == 1
        retry_audits = session.scalars(
            select(AuditLog).where(AuditLog.action == "LEASE_RELEASE_RETRY_REQUESTED")
        ).all()
        assert len(retry_audits) == 1
