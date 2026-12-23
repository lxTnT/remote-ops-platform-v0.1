from datetime import timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import event, select, text
from test_p2_004_admin import _client
from test_p2_004_admin import admin_context as admin_context

from app.core.config import get_settings
from app.db.models import (
    FileTransferRecord,
    FileTransferSetting,
    GuacamoleRevokeOutbox,
    ProxmoxRefreshControl,
    SyncRun,
    SyncRunStatus,
    TransferDirection,
    TransferStatus,
    WorkspaceInstance,
    WorkspaceLease,
    WorkspaceLeaseStatus,
    utcnow,
)
from app.proxmox.runtime_status import COUNTS
from app.workspaces.file_transfer import GLOBAL_SETTING_ID

ROUTE = "/api/v1/admin/ops-health"
GIB = 1024**3


def test_admin_health_projects_safe_live_observations(admin_context, monkeypatch, tmp_path):
    factory, admin, operator = admin_context
    now = utcnow()
    last_success_at = now - timedelta(hours=3)
    with factory() as session:
        session.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32))"))
        session.execute(text("INSERT INTO alembic_version (version_num) VALUES ('20261124_0029')"))
        report = {
            **dict.fromkeys(COUNTS, 0),
            "mode": "ACTIVE",
            "round_duration_ms": 100,
            "error_code": "NONE",
            "eligible_count": 1,
            "attempted": 1,
            "succeeded": 1,
            "last_background_success_at": now.replace(tzinfo=timezone.utc).isoformat(),
            "last_background_failure_at": None,
        }
        session.add(
            ProxmoxRefreshControl(
                id=1,
                enabled=True,
                runtime_reported_at=now,
                runtime_capability_enabled=True,
                runtime_report_version=1,
                runtime_report=report,
            )
        )
        running = SyncRun(
            provider="feishu_base",
            status=SyncRunStatus.RUNNING,
            started_at=now - timedelta(minutes=10),
        )
        session.add_all(
            [
                running,
                SyncRun(
                    provider="feishu_base",
                    status=SyncRunStatus.SUCCEEDED,
                    started_at=last_success_at - timedelta(minutes=5),
                    finished_at=last_success_at,
                ),
                SyncRun(
                    provider="feishu_base",
                    status=SyncRunStatus.FAILED,
                    started_at=now - timedelta(minutes=3),
                    finished_at=now - timedelta(minutes=2),
                    error_code="PRIVATE_UNRECOGNIZED_ERROR",
                    last_page_token="PRIVATE_PAGE_TOKEN",
                ),
                SyncRun(
                    provider="unrelated_fixture",
                    status=SyncRunStatus.SUCCEEDED,
                    started_at=now - timedelta(seconds=4),
                    finished_at=now - timedelta(seconds=2),
                ),
            ]
        )
        lease = session.scalars(select(WorkspaceLease)).one()
        # Include ERROR, STALE and enough MISSING rows to exercise accurate capped counts.
        for index in range(23):
            session.add(
                WorkspaceInstance(
                    dedicated_environment_id=lease.remote_environment_id,
                    proxmox_node="PRIVATE_NODE",
                    proxmox_vm_id=200 + index,
                    vm_name=f"fixture-{index:02}",
                    proxmox_last_error_at=now if index == 0 else None,
                    proxmox_last_error_code="PRIVATE_OBSERVATION_ERROR",
                )
            )
        lease.status = WorkspaceLeaseStatus.RELEASING
        lease.last_activity_at = now - timedelta(minutes=20)
        lease.release_generation = 2
        session.add(
            GuacamoleRevokeOutbox(
                lease_id=lease.id,
                launch_reference="PRIVATE_LAUNCH",
                status="DEAD_LETTER",
                reason="USER_RELEASE",
                last_error_code="GUACAMOLE_REVOKE_PERMANENT_FAILURE",
                required_for_release=True,
                release_generation=2,
            )
        )
        other_releases = [
            WorkspaceLease(
                workspace_instance_id=lease.workspace_instance_id,
                remote_environment_id=lease.remote_environment_id,
                user_id=operator.id,
                started_at=now - timedelta(minutes=19) + timedelta(seconds=index),
                expected_end_at=now + timedelta(hours=1),
                status=WorkspaceLeaseStatus.RELEASING,
                release_generation=2,
            )
            for index in range(21)
        ]
        session.add_all(other_releases)
        session.flush()
        session.add(
            GuacamoleRevokeOutbox(
                lease_id=other_releases[0].id,
                launch_reference="PRIVATE_WAITING_LAUNCH",
                status="SUCCEEDED",
                reason="USER_RELEASE",
                required_for_release=True,
                release_generation=2,
            )
        )
        session.add_all(
            [
                FileTransferSetting(id=GLOBAL_SETTING_ID, kill_switch_enabled=True),
                FileTransferRecord(
                    lease_id=lease.id,
                    transfer_id="PRIVATE_TRANSFER",
                    operator_id=operator.id,
                    direction=TransferDirection.UPLOAD,
                    status=TransferStatus.STARTED,
                    extension="txt",
                    file_name_digest="b" * 64,
                    reason_code="TRANSFER_STARTED",
                ),
            ]
        )
        session.commit()
        run_id = str(running.id)
        release_ids = [str(item.id) for item in [lease, *other_releases]]

    settings = get_settings().model_copy(
        update={
            "file_transfer_enabled": True,
            "file_transfer_directory_root": str(tmp_path),
            "guacamole_disconnect_alert_seconds": 30,
        }
    )
    monkeypatch.setattr(
        "app.workspaces.file_transfer.shutil.disk_usage",
        lambda _path: SimpleNamespace(total=100 * GIB, used=80 * GIB, free=20 * GIB),
    )
    statements = []
    engine = factory.kw["bind"]

    def record_query(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    with _client(factory, admin=admin) as client:
        client.app.dependency_overrides[get_settings] = lambda: settings
        event.listen(engine, "before_cursor_execute", record_query)
        try:
            response = client.get(ROUTE)
        finally:
            event.remove(engine, "before_cursor_execute", record_query)

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert statements and all(statement.lstrip().startswith("SELECT") for statement in statements)
    data = response.json()
    assert data["server_time"].endswith("Z")
    assert data["sync"]["state"] == "RUNNING"
    assert data["sync"]["run_id"] == run_id
    assert data["sync"]["last_success_at"] == last_success_at.isoformat() + "Z"
    pve = data["pve"]
    assert pve["state"] == "RUNNING"
    assert (pve["missing_count"], pve["stale_count"], pve["error_count"]) == (22, 1, 1)
    assert len(pve["items"]) == 20
    assert pve["items"][0]["state"] == "ERROR"
    assert pve["items"][0]["observed_at"] == now.isoformat() + "Z"
    assert pve["items"][1]["state"] == "MISSING"
    assert pve["items"][1]["observed_at"] is None
    releases = data["releases"]
    with _client(factory, admin=admin) as client:
        client.app.dependency_overrides[get_settings] = lambda: settings
        attention = client.get(ROUTE + "/attention")
        assert attention.headers["cache-control"] == "no-store"
        assert attention.json()["release_timeouts"] == 22
    assert releases["total"] == 22
    assert [item["lease_id"] for item in releases["items"]] == release_ids[:20]
    assert [(item["status"], item["reason_code"]) for item in releases["items"][:3]] == [
        ("FAILED", "GUACAMOLE_REVOKE_PERMANENT_FAILURE"),
        ("WAITING_FOR_DISCONNECT", "GUACAMOLE_DISCONNECT_TIMEOUT"),
        ("REVOKE_PENDING", None),
    ]
    assert releases["items"][0]["since"] == (now - timedelta(minutes=20)).isoformat() + "Z"
    assert data["transfer"] == {
        "enabled": True,
        "kill_switch_enabled": True,
        "active_count": 1,
        "capacity_status": "BLOCKED",
        "reason_code": "TRANSFER_VOLUME_THRESHOLD",
    }
    assert "PRIVATE_" not in response.text
    assert str(tmp_path) not in response.text
    assert "192.0.2.10" not in response.text


@pytest.mark.parametrize(
    ("enabled", "used", "free", "expected_status", "expected_reason"),
    [
        (False, 0, 0, "DISABLED", None),
        (True, 25, 75, "OK", None),
        (True, 25, 19, "BLOCKED", "HOST_DISK_THRESHOLD"),
        (True, None, None, "UNKNOWN", "TRANSFER_DISK_STATE_UNAVAILABLE"),
    ],
)
def test_no_history_and_capacity_protection(
    admin_context, monkeypatch, tmp_path, enabled, used, free, expected_status, expected_reason
):
    factory, admin, _ = admin_context
    settings = get_settings().model_copy(
        update={
            "file_transfer_enabled": enabled,
            "file_transfer_directory_root": str(tmp_path),
        }
    )
    calls = []

    def disk_usage(path):
        calls.append(path)
        if used is None or free is None:
            raise OSError("PRIVATE_DISK_PATH_OR_ERROR")
        return SimpleNamespace(total=100 * GIB, used=used * GIB, free=free * GIB)

    monkeypatch.setattr("app.workspaces.file_transfer.shutil.disk_usage", disk_usage)
    with _client(factory, admin=admin) as client:
        client.app.dependency_overrides[get_settings] = lambda: settings
        response = client.get(ROUTE)
    assert response.status_code == 200
    data = response.json()
    assert data["sync"] == {
        "state": "UNKNOWN",
        "run_id": None,
        "started_at": None,
        "finished_at": None,
        "last_success_at": None,
        "reason_code": None,
    }
    assert data["pve"]["state"] == "UNAVAILABLE"
    assert data["pve"]["stale_count"] == 1
    assert data["releases"] == {"total": 0, "items": []}
    assert data["transfer"] == {
        "enabled": enabled,
        "kill_switch_enabled": None,
        "active_count": 0,
        "capacity_status": expected_status,
        "reason_code": expected_reason,
    }
    assert len(calls) == int(enabled)
    assert "PRIVATE_DISK_PATH_OR_ERROR" not in response.text


def test_sync_failure_reason_is_allowlisted(admin_context):
    factory, admin, _ = admin_context
    with factory() as session:
        run = SyncRun(
            provider="feishu_base",
            status=SyncRunStatus.SOURCE_UNAVAILABLE,
            error_code="SYNC_SOURCE_UNAVAILABLE",
        )
        session.add(run)
        session.commit()
    with _client(factory, admin=admin) as client:
        result = client.get(ROUTE)
        assert result.status_code == 200
        assert result.json()["sync"]["reason_code"] == "SYNC_SOURCE_UNAVAILABLE"
        with factory() as session:
            run = session.get(SyncRun, run.id)
            run.error_code = "PRIVATE_SOURCE_PATH"
            session.commit()
        result = client.get(ROUTE)
    assert result.status_code == 200
    assert result.json()["sync"]["reason_code"] is None
    assert "PRIVATE_SOURCE_PATH" not in result.text


def test_operator_and_anonymous_cannot_read_health(admin_context):
    factory, _, operator = admin_context
    with _client(factory, admin=None, operator=operator) as client:
        assert client.get(ROUTE + "/attention").status_code == 403
        response = client.get(ROUTE)
    assert response.status_code == 403
    assert response.headers["Cache-Control"] == "no-store"
    with _client(factory, admin=None) as client:
        assert client.get(ROUTE).status_code == 401
