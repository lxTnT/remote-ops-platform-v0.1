from datetime import datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event, select
from test_p2_004_admin import _client
from test_p2_004_admin import admin_context as admin_context

from app.db.models import AuditLog, SyncRun, SyncRunStatus, WorkspaceLease

ROUTE = "/api/v1/admin/task-audit"
ANCHOR = datetime(2026, 11, 25, 3)
AUDIT_FIELDS = {
    "id",
    "kind",
    "action",
    "result",
    "occurred_at",
    "finished_at",
    "target_id",
    "target_name",
    "reason_code",
}
PRIVATE_MARKER = "PRIVATE_TASK_AUDIT_FIELD"


@pytest.fixture
def task_audit_context(admin_context):
    factory, admin, operator = admin_context
    with factory() as db:
        lease = db.scalars(select(WorkspaceLease)).one()
        unknown_asset = uuid4()
        run_id = uuid4()
        db.add_all(
            [
                SyncRun(
                    id=run_id,
                    provider="feishu_base",
                    status=SyncRunStatus.SOURCE_UNAVAILABLE,
                    started_at=ANCHOR,
                    finished_at=ANCHOR + timedelta(minutes=2),
                    error_code="SYNC_SOURCE_UNAVAILABLE",
                    last_page_token=PRIVATE_MARKER,
                ),
                SyncRun(
                    provider="feishu_base",
                    status=SyncRunStatus.FAILED,
                    started_at=ANCHOR + timedelta(minutes=2),
                    error_code=PRIVATE_MARKER,
                ),
                SyncRun(
                    provider="feishu_base",
                    status=SyncRunStatus.PARTIAL,
                    started_at=ANCHOR + timedelta(minutes=1),
                ),
                SyncRun(
                    provider="not-feishu",
                    status=SyncRunStatus.SUCCEEDED,
                    started_at=ANCHOR,
                ),
            ]
        )
        rows = [
            (
                "WORKSPACE_INSTANCE",
                lease.workspace_instance_id,
                "PROXMOX_STATUS_REFRESHED",
                "SUCCESS",
                None,
            ),
            (
                "WORKSPACE_INSTANCE",
                lease.workspace_instance_id,
                "PROXMOX_STATUS_REFRESH_FAILED",
                "FAILURE",
                {"reason": "timeout", "detail": PRIVATE_MARKER},
            ),
            (
                "WORKSPACE_INSTANCE",
                None,
                "PROXMOX_STATUS_REFRESH_FAILED",
                "DISCARDED",
                {"reason": "SUPERSEDED"},
            ),
            (
                "WORKSPACE_INSTANCE",
                unknown_asset,
                "PROXMOX_STATUS_REFRESH_FAILED",
                "FAILURE",
                {"reason": PRIVATE_MARKER},
            ),
            (
                "WORKSPACE_INSTANCE",
                lease.workspace_instance_id,
                "PROXMOX_STATUS_REFRESH_FAILED",
                "UNRECOGNIZED",
                {"reason": {"detail": PRIVATE_MARKER}},
            ),
            (
                "WORKSPACE_LEASE",
                lease.id,
                "LEASE_EXPIRY_RELEASE_REQUESTED",
                "SUCCESS",
                {"reason": "lease_expired", "owner": PRIVATE_MARKER},
            ),
            ("WORKSPACE_LEASE", lease.id, "LEASE_RELEASE_RETRY_REQUESTED", "SUCCESS", None),
            (
                "WORKSPACE_LEASE",
                lease.id,
                "LEASE_RELEASE_FAILED",
                "FAILURE",
                {"error_code": "LEASE_STATE_CONFLICT", "detail": PRIVATE_MARKER},
            ),
            (
                "WORKSPACE_LEASE",
                lease.id,
                "LEASE_EXPIRED",
                "SUCCESS",
                {"reason_sha256": PRIVATE_MARKER},
            ),
            ("WORKSPACE_LEASE", lease.id, "LEASE_RELEASED", "SUCCESS", None),
            (
                "WORKSPACE_LEASE",
                lease.workspace_instance_id,
                "PROXMOX_STATUS_REFRESHED",
                "SUCCESS",
                None,
            ),
        ]
        db.add_all(
            AuditLog(
                id=UUID(int=number),
                object_type=object_type,
                object_id=object_id,
                action=action,
                result=result,
                change_summary=summary,
                source_ip="192.0.2.23",
                occurred_at=ANCHOR,
            )
            for number, (object_type, object_id, action, result, summary) in enumerate(rows, 1)
        )
        db.commit()
    return factory, admin, run_id, lease, unknown_asset


def test_feishu_results_only_use_recorded_runs_and_range(task_audit_context) -> None:
    factory, admin, run_id, *_ = task_audit_context
    with _client(factory, admin=admin) as client:
        response = client.get(ROUTE)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["total"] == 3
        assert [row["result"] for row in response.json()["items"]] == [
            "FAILED",
            "PARTIAL",
            "UNAVAILABLE",
        ]
        assert response.json()["items"][0]["reason_code"] is None
        assert PRIVATE_MARKER not in response.text

        filters = {
            "kind": "FEISHU_SYNC",
            "target_id": str(run_id),
            "result": "UNAVAILABLE",
            "occurred_from": "2026-11-25T11:00:00+08:00",
            "occurred_to": "2026-11-25T11:02:00+08:00",
        }
        exact = client.get(ROUTE, params=filters).json()
        assert exact["total"] == 1
        assert exact["items"] == [
            {
                "id": str(run_id),
                "kind": "FEISHU_SYNC",
                "action": "FEISHU_SYNC",
                "result": "UNAVAILABLE",
                "occurred_at": "2026-11-25T03:00:00Z",
                "finished_at": "2026-11-25T03:02:00Z",
                "target_id": str(run_id),
                "target_name": None,
                "reason_code": "SYNC_SOURCE_UNAVAILABLE",
            }
        ]
        before = client.get(ROUTE, params={**filters, "occurred_to": filters["occurred_from"]})
        assert before.json()["total"] == 0


def test_pve_preserves_unattributed_records_and_stable_paging(task_audit_context) -> None:
    factory, admin, _, lease, unknown_asset = task_audit_context
    with _client(factory, admin=admin) as client:
        params = {"kind": "PVE_REFRESH", "limit": 2}
        first = client.get(ROUTE, params=params).json()
        second = client.get(ROUTE, params={**params, "offset": 2}).json()
        assert first["total"] == second["total"] == 5
        assert [row["id"] for row in first["items"] + second["items"]] == [
            str(UUID(int=number)) for number in [5, 4, 3, 2]
        ]
        unknown, deleted = first["items"]
        discarded, failed = second["items"]
        assert unknown["result"] == "UNKNOWN" and unknown["reason_code"] is None
        assert deleted["target_id"] == str(unknown_asset)
        assert deleted["reason_code"] is None and deleted["target_name"] is None
        assert discarded["result"] == "DISCARDED" and discarded["target_id"] is None
        assert discarded["reason_code"] == "SUPERSEDED" and discarded["target_name"] is None
        assert failed["result"] == "FAILED" and failed["target_name"] == "脱敏工作空间"
        assert failed["reason_code"] == "timeout" and failed["finished_at"] is None

        exact = client.get(
            ROUTE,
            params={**params, "target_id": str(lease.workspace_instance_id), "result": "FAILED"},
        ).json()
        assert exact["total"] == 1 and exact["items"] == [failed]


def test_release_read_is_select_only_and_keeps_action_semantics(task_audit_context) -> None:
    factory, admin, _, lease, _ = task_audit_context
    statements = []

    def capture(_conn, _cursor, sql, _parameters, _context, _executemany) -> None:
        statements.append(sql)

    engine = factory.kw["bind"]
    with _client(factory, admin=admin) as client:
        event.listen(engine, "before_cursor_execute", capture)
        try:
            response = client.get(
                ROUTE, params={"kind": "LEASE_RELEASE", "target_id": str(lease.id)}
            )
        finally:
            event.remove(engine, "before_cursor_execute", capture)
        assert response.status_code == 200 and response.json()["total"] == 4
        assert statements and all(
            statement.lstrip().upper().startswith("SELECT") for statement in statements
        )
        items = response.json()["items"]
        assert [(row["action"], row["result"], row["reason_code"]) for row in items] == [
            ("LEASE_EXPIRED", "SUCCEEDED", None),
            ("LEASE_RELEASE_FAILED", "FAILED", "LEASE_STATE_CONFLICT"),
            ("LEASE_RELEASE_RETRY_REQUESTED", "REQUESTED", None),
            ("LEASE_EXPIRY_RELEASE_REQUESTED", "REQUESTED", "lease_expired"),
        ]
        assert all(set(row) == AUDIT_FIELDS for row in items)
        assert all(row["target_name"] == "脱敏生产环境" for row in items)
        assert PRIVATE_MARKER not in response.text and "192.0.2.23" not in response.text


def test_task_audit_requires_admin_and_valid_filters(admin_context) -> None:
    factory, admin, operator = admin_context
    with _client(factory, admin=None) as client:
        assert client.get(ROUTE).status_code == 401
    with _client(factory, admin=None, operator=operator) as client:
        assert client.get(ROUTE).status_code == 403
    with _client(factory, admin=admin) as client:
        assert client.get(ROUTE).json() == {"items": [], "total": 0, "offset": 0, "limit": 20}
        for invalid in [
            {"kind": "UNKNOWN"},
            {"result": "SUCCESS"},
            {"target_id": "bad"},
            {"offset": -1},
            {"offset": 100001},
            {"limit": 101},
            {"occurred_from": "0001-01-01T00:00:00+08:00"},
        ]:
            assert client.get(ROUTE, params=invalid).status_code == 422
