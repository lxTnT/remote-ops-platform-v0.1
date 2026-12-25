import csv
import io
from datetime import datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import event, insert, select
from test_p2_004_admin import _client
from test_p2_004_admin import admin_context as admin_context

from app.db.models import (
    AuditLog,
    EnvironmentType,
    FileTransferRecord,
    Hospital,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    TransferDirection,
    TransferStatus,
    User,
    UserRole,
    WorkspaceInstance,
    WorkspaceLease,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
)

ROUTE = "/api/v1/admin/file-transfer-audit"
EXPORT_ROUTE = ROUTE + "/export"
EXPORT_ACTION = "FILE_TRANSFER_AUDIT_EXPORTED"
ANCHOR = datetime(2026, 11, 25, 3)
CSV_HEADERS = ["开始时间（UTC）", "方向", "结果", "字节数", "租约编号"]
CSV_WINDOW = {
    "started_from": "2026-11-25T10:59:59+08:00",
    "started_to": "2026-11-24T22:02:00-05:00",
}
AUDIT_FIELDS = {
    "id",
    "lease_id",
    "hospital_name",
    "environment_name",
    "operator_name",
    "direction",
    "status",
    "byte_count",
    "started_at",
    "finished_at",
    "reason_code",
}


@pytest.fixture
def transfer_audit_context(admin_context):
    factory, admin, operator = admin_context
    with factory() as db:
        first_lease = db.scalars(select(WorkspaceLease)).one()
        first_lease.started_at = ANCHOR - timedelta(hours=1)
        first_lease.expected_end_at = ANCHOR + timedelta(hours=1)
        first_environment = db.get(RemoteEnvironment, first_lease.remote_environment_id)
        assert first_environment is not None
        first_hospital = db.get(Hospital, first_environment.hospital_id)
        assert first_hospital is not None
        first_hospital.name = "合成医院 %_\\甲"

        # The actual actor on the first lease is different from the lease holder.
        guest = User(name="Transfer Actor %_\\甲", role=UserRole.OPERATOR)
        second_hospital = Hospital(
            name="合成医院 %A\\乙",
            external_hospital_id="audit-hospital-two",
            feishu_record_id="audit-record-two",
        )
        db.add_all([guest, second_hospital])
        db.flush()
        second_environment = RemoteEnvironment(
            hospital_id=second_hospital.id,
            name="合成环境乙",
            environment_type=EnvironmentType.TEST,
            workspace_policy=WorkspacePolicy.DEDICATED,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        db.add(second_environment)
        db.flush()
        other_asset = WorkspaceInstance(
            dedicated_environment_id=second_environment.id,
            proxmox_node="PRIVATE_TRANSFER_HOST",
            proxmox_vm_id=215,
            vm_name="合成资产乙",
            guacamole_connection_id="PRIVATE_CONNECTION_ID",
        )
        db.add(other_asset)
        db.flush()
        second_lease = WorkspaceLease(
            workspace_instance_id=other_asset.id,
            remote_environment_id=second_environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.LEASED,
            started_at=first_lease.started_at,
            expected_end_at=first_lease.expected_end_at,
        )
        db.add(second_lease)
        db.flush()

        for index, lease, actor, direction, status, started_at, reason in (
            (1, first_lease, guest, "UPLOAD", "COMPLETED", ANCHOR, "TRANSFER_COMPLETED"),
            (
                2,
                second_lease,
                operator,
                "DOWNLOAD",
                "CANCELLED",
                ANCHOR,
                "GLOBAL_TRANSFER_DISABLED",
            ),
            (
                3,
                first_lease,
                guest,
                "UPLOAD",
                "FAILED",
                ANCHOR - timedelta(microseconds=1),
                "PRIVATE_RAW_REASON",
            ),
            (
                4,
                first_lease,
                guest,
                "UPLOAD",
                "STARTED",
                ANCHOR + timedelta(minutes=1),
                "TRANSFER_STARTED",
            ),
            (
                5,
                first_lease,
                guest,
                "UPLOAD",
                "COMPLETED",
                ANCHOR + timedelta(minutes=2),
                "TRANSFER_COMPLETED",
            ),
        ):
            db.add(
                FileTransferRecord(
                    id=UUID(int=index),
                    transfer_id=f"PRIVATE_INTERNAL_TRANSFER_{index}",
                    lease_id=lease.id,
                    operator_id=actor.id,
                    direction=TransferDirection(direction),
                    status=TransferStatus(status),
                    extension="PRIVATE_EXTENSION",
                    file_name_digest="a" * 64,
                    byte_count=index * 10,
                    reason_code=reason,
                    started_at=started_at,
                    finished_at=None if status == "STARTED" else started_at + timedelta(seconds=5),
                )
            )
        db.commit()
        yield factory, admin, operator, first_lease.id, second_lease.id


def test_admin_file_transfer_audit_across_leases_is_redacted_and_select_only(
    transfer_audit_context,
) -> None:
    factory, admin, _, first_lease, second_lease = transfer_audit_context
    with _client(factory, admin=admin) as client:
        queries: list[str] = []

        def capture(_connection, _cursor, statement, _parameters, _context, _executemany):
            queries.append(statement)

        engine = factory.kw["bind"]
        event.listen(engine, "before_cursor_execute", capture)
        try:
            response = client.get(ROUTE)
        finally:
            event.remove(engine, "before_cursor_execute", capture)

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert queries and all(query.lstrip().upper().startswith("SELECT") for query in queries)
    body = response.json()
    assert set(body) == {"items", "total", "offset", "limit"}
    assert body["total"] == 5 and body["offset"] == 0 and body["limit"] == 20
    assert [item["id"] for item in body["items"]] == [str(UUID(int=n)) for n in (5, 4, 2, 1, 3)]
    assert {item["lease_id"] for item in body["items"]} == {str(first_lease), str(second_lease)}
    assert all(set(item) == AUDIT_FIELDS for item in body["items"])
    by_status = {item["status"]: item for item in body["items"]}
    assert by_status["COMPLETED"]["operator_name"] == "Transfer Actor %_\\甲"
    assert by_status["COMPLETED"]["started_at"] == "2026-11-25T03:00:00Z"
    assert by_status["COMPLETED"]["finished_at"] == "2026-11-25T03:00:05Z"
    assert by_status["CANCELLED"]["reason_code"] == "GLOBAL_TRANSFER_DISABLED"
    assert by_status["STARTED"]["finished_at"] is None
    assert by_status["FAILED"]["reason_code"] is None
    for private in ("PRIVATE_", "a" * 64):
        assert private not in response.text


@pytest.mark.parametrize(
    ("reason", "expected"),
    [("TRANSFER_COMPLETED", None), ("TRANSFER_NO_BLOB", None), ("TRANSFER_ZERO_BYTES", 0)],
)
def test_zero_byte_evidence_is_projected_consistently_without_rewriting_history(
    transfer_audit_context, reason, expected
) -> None:
    factory, admin, _, lease_id, _ = transfer_audit_context
    with factory() as session:
        transfer = session.get(FileTransferRecord, UUID(int=1))
        transfer.byte_count = 0
        transfer.reason_code = reason
        session.commit()
    with _client(factory, admin=admin) as client:
        query = {**CSV_WINDOW, "lease_id": str(lease_id), "status": "COMPLETED"}
        item = client.get(ROUTE, params=query).json()["items"][0]
        assert item["byte_count"] == expected and item["reason_code"] == reason
        assert item["operator_name"] == "Transfer Actor %_\\甲"
        rows = _quoted_rows(client.post(EXPORT_ROUTE, params=query))
        assert rows[1][3] == ("未确认" if expected is None else "0")
        path = f"/api/v1/admin/workspace-leases/{lease_id}/audit-timeline"
        events = client.get(path).json()["items"]
        event = next(
            event for event in events if event["action"] == "FILE_TRANSFER_COMPLETED"
            and event["occurred_at"] == item["finished_at"]
        )
        assert event["byte_count"] == expected and event["outcome"] == "RECORDED"
        assert event["actor_name"] == item["operator_name"]
    with factory() as session:
        persisted = session.get(FileTransferRecord, UUID(int=1))
        assert persisted.byte_count == 0 and persisted.reason_code == reason


def test_file_transfer_failure_reasons_are_bounded(transfer_audit_context) -> None:
    factory, admin, _, _, _ = transfer_audit_context
    with factory() as session:
        transfer = session.get(FileTransferRecord, UUID(int=3))
        transfer.reason_code = "GUAC_ACK_517"
        session.commit()
    with _client(factory, admin=admin) as client:
        result = client.get(ROUTE, params={"status": "FAILED"}).json()
        assert result["items"][0]["reason_code"] == "GUAC_ACK_FAILED"


def test_admin_file_transfer_audit_intersects_literal_filters_with_utc_range(
    transfer_audit_context,
) -> None:
    factory, admin, _, first_lease, second_lease = transfer_audit_context
    with _client(factory, admin=admin) as client:
        result = client.get(
            ROUTE,
            params={
                "started_from": "2026-11-25T11:00:00+08:00",
                "started_to": "2026-11-24T22:02:00-05:00",
                "hospital_name": "%_\\",
                "operator_name": "transfer actor %_\\",
                "direction": "UPLOAD",
                "status": "COMPLETED",
                "lease_id": str(first_lease),
            },
        ).json()
        assert result["total"] == 1
        assert [item["id"] for item in result["items"]] == [str(UUID(int=1))]

        literal_hospital = client.get(ROUTE, params={"hospital_name": "%_\\"}).json()
        literal_operator = client.get(ROUTE, params={"operator_name": "%_\\"}).json()
        for result in (literal_hospital, literal_operator):
            assert result["total"] == 4
            assert {item["lease_id"] for item in result["items"]} == {str(first_lease)}
        discordant = client.get(
            ROUTE, params={"hospital_name": "%_\\", "lease_id": str(second_lease)}
        ).json()
        assert discordant["total"] == 0 and discordant["items"] == []


def test_admin_file_transfer_audit_same_time_breaks_ties_across_pages(
    transfer_audit_context,
) -> None:
    factory, admin, _, _, _ = transfer_audit_context
    with _client(factory, admin=admin) as client:
        params = {
            "started_from": "2026-11-25T03:00:00",
            "started_to": "2026-11-25T03:00:01Z",
            "limit": 1,
        }
        for offset, expected_id in enumerate((2, 1)):
            response = client.get(ROUTE, params={**params, "offset": offset})
            assert response.status_code == 200
            page = response.json()
            assert page["total"] == 2 and page["offset"] == offset and page["limit"] == 1
            assert [item["id"] for item in page["items"]] == [str(UUID(int=expected_id))]


def test_file_transfer_audit_only_allows_authenticated_administrators(admin_context) -> None:
    factory, admin, operator = admin_context
    for credentials, status in (
        ({"admin": None}, 401),
        ({"admin": None, "operator": operator}, 403),
    ):
        with _client(factory, **credentials) as client:
            response = client.get(ROUTE)
            assert response.status_code == status
            assert response.headers["Cache-Control"] == "no-store"
    with _client(factory, admin=admin) as client:
        for params in (
            {"hospital_name": "x" * 121},
            {"limit": 101},
            {"offset": 100001},
            {"started_from": "0001-01-01T00:00:00+14:00"},
        ):
            response = client.get(ROUTE, params=params)
            assert response.status_code == 422


def _quoted_rows(response) -> list[list[str]]:
    assert response.status_code == 200
    assert response.headers["Content-Type"] == "text/csv; charset=utf-8"
    assert (
        response.headers["Content-Disposition"] == 'attachment; filename="file-transfer-audit.csv"'
    )
    assert response.headers["Cache-Control"] == "no-store"
    assert response.content.startswith(b"\xef\xbb\xbf")
    return list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"), newline="")))


def test_export_matches_filtered_list_beyond_one_page_without_leaking_metadata(
    transfer_audit_context,
) -> None:
    factory, admin, _, first_lease, _ = transfer_audit_context
    filters = {
        **CSV_WINDOW,
        "hospital_name": "%_\\",
        "operator_name": "transfer actor %_\\",
        "direction": "UPLOAD",
        "lease_id": str(first_lease),
    }
    with _client(factory, admin=admin) as client:
        pages = [
            client.post(ROUTE + "/search", json={**filters, "offset": n, "limit": 1}).json()
            for n in range(3)
        ]
        assert all(page["total"] == 3 for page in pages)
        response = client.post(EXPORT_ROUTE + "/search", json=filters)
        rows = _quoted_rows(response)
        assert rows[0] == CSV_HEADERS
        assert rows[1:] == [
            ["2026-11-25T03:01:00Z", "上传", "进行中", "40", str(first_lease)],
            ["2026-11-25T03:00:00Z", "上传", "已完成", "10", str(first_lease)],
            ["2026-11-25T02:59:59.999999Z", "上传", "失败", "30", str(first_lease)],
        ]
        assert [int(row[3]) for row in rows[1:]] == [p["items"][0]["byte_count"] for p in pages]
        for private in ("PRIVATE_", "Transfer Actor", "合成医院", "合成环境", "a" * 64):
            assert private not in response.text

        audits = client.get(
            "/api/v1/admin/audit-logs", params={"category": "OPERATION", "action": EXPORT_ACTION}
        ).json()
        assert audits["total"] == 1
        assert audits["items"][0]["actor_user_id"] == str(admin.id)
        assert audits["items"][0]["result"] == "SUCCESS"

    with factory() as db:
        log = db.scalars(select(AuditLog).where(AuditLog.action == EXPORT_ACTION)).one()
        assert log.actor_user_id == admin.id
        assert log.change_summary == {
            "started_from": "2026-11-25T02:59:59Z",
            "started_to": "2026-11-25T03:02:00Z",
            "row_count": 3,
            "hospital_filter": True,
            "operator_filter": True,
            "lease_filter": True,
            "direction": "UPLOAD",
            "status": None,
            "reason_code": None,
        }


def test_export_preserves_order_for_equal_timestamps_and_includes_final_result_filter(
    transfer_audit_context,
) -> None:
    factory, admin, _, first_lease, second_lease = transfer_audit_context
    filters = {
        "started_from": "2026-11-25T03:00:00Z",
        "started_to": "2026-11-25T03:00:01Z",
    }
    with _client(factory, admin=admin) as client:
        response = client.post(EXPORT_ROUTE, params=filters)
        assert _quoted_rows(response) == [
            CSV_HEADERS,
            ["2026-11-25T03:00:00Z", "下载", "已取消", "20", str(second_lease)],
            ["2026-11-25T03:00:00Z", "上传", "已完成", "10", str(first_lease)],
        ]
        response = client.post(EXPORT_ROUTE, params={**filters, "status": "CANCELLED"})
        assert _quoted_rows(response)[1:] == [
            ["2026-11-25T03:00:00Z", "下载", "已取消", "20", str(second_lease)]
        ]


def test_export_accepts_exactly_31_days_and_returns_header_for_empty_scope(
    transfer_audit_context,
) -> None:
    factory, admin, _, _, _ = transfer_audit_context
    with _client(factory, admin=admin) as client:
        response = client.post(
            EXPORT_ROUTE,
            params={"started_from": "2026-10-01T00:00:00Z", "started_to": "2026-11-01T00:00:00Z"},
        )
        assert _quoted_rows(response) == [CSV_HEADERS]
    with factory() as db:
        log = db.scalars(select(AuditLog).where(AuditLog.action == EXPORT_ACTION)).one()
        assert log.result == "SUCCESS"
        assert log.change_summary is not None and log.change_summary["row_count"] == 0


@pytest.mark.parametrize(
    "filters",
    [
        {},
        {"started_from": "2026-11-25T03:00:00Z"},
        {"started_to": "2026-11-25T03:00:00Z"},
        {"started_from": "2026-11-25T11:00:00+08:00", "started_to": "2026-11-25T03:00:00Z"},
        {"started_from": "2026-11-25T03:00:01Z", "started_to": "2026-11-25T03:00:00Z"},
        {"started_from": "2026-10-01T00:00:00Z", "started_to": "2026-11-01T00:00:00.000001Z"},
        {"started_from": "0001-01-01T00:00:00+14:00", "started_to": "0001-01-03T00:00:00Z"},
    ],
)
def test_export_rejects_out_of_contract_time_ranges_and_audits_failure(
    transfer_audit_context,
    filters,
) -> None:
    factory, admin, _, _, _ = transfer_audit_context
    with _client(factory, admin=admin) as client:
        response = client.post(EXPORT_ROUTE, params=filters)
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "AUDIT_EXPORT_TIME_RANGE"
        assert "Content-Disposition" not in response.headers
    with factory() as db:
        log = db.scalars(select(AuditLog).where(AuditLog.action == EXPORT_ACTION)).one()
        assert log.actor_user_id == admin.id and log.result == "FAILURE"
        assert log.change_summary is not None and log.change_summary["row_count"] == 0
        assert log.change_summary["reason_code"] == "AUDIT_EXPORT_TIME_RANGE"


def test_export_caps_rows_without_truncating_results(transfer_audit_context) -> None:
    factory, admin, operator, first_lease, _ = transfer_audit_context
    new_transfers = [
        {
            "id": UUID(int=10_000 + index),
            "transfer_id": f"csv-boundary-{index}",
            "lease_id": first_lease,
            "operator_id": operator.id,
            "direction": TransferDirection.UPLOAD,
            "status": TransferStatus.COMPLETED,
            "extension": "txt",
            "file_name_digest": "a" * 64,
            "byte_count": index,
            "reason_code": "TRANSFER_COMPLETED",
            "started_at": ANCHOR,
            "finished_at": ANCHOR + timedelta(seconds=5),
        }
        for index in range(4996)
    ]
    filters = {
        "started_from": "2026-11-25T00:00:00Z",
        "started_to": "2026-11-26T00:00:00Z",
    }
    with factory() as db:
        db.execute(insert(FileTransferRecord), new_transfers[:-1])
        db.commit()
    with _client(factory, admin=admin) as client:
        response = client.post(EXPORT_ROUTE, params=filters)
        assert len(_quoted_rows(response)) == 5001

    with factory() as db:
        db.execute(insert(FileTransferRecord), new_transfers[-1:])
        db.commit()
    with _client(factory, admin=admin) as client:
        response = client.post(EXPORT_ROUTE, params=filters)
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "AUDIT_EXPORT_TOO_MANY_ROWS"
        assert "Content-Disposition" not in response.headers
        audits = client.get(
            "/api/v1/admin/audit-logs", params={"category": "OPERATION", "action": EXPORT_ACTION}
        ).json()
        assert audits["items"][0]["reason_code"] == "AUDIT_EXPORT_TOO_MANY_ROWS"
        assert audits["items"][0]["result"] == "FAILURE"
    with factory() as db:
        logs = db.scalars(select(AuditLog).where(AuditLog.action == EXPORT_ACTION)).all()
        assert {log.result: log.change_summary["row_count"] for log in logs} == {
            "SUCCESS": 5000,
            "FAILURE": 0,
        }


def test_export_requires_admin_and_enforces_same_origin(transfer_audit_context) -> None:
    factory, admin, operator, _, _ = transfer_audit_context
    for credentials, status in (
        ({"admin": None}, 401),
        ({"admin": None, "operator": operator}, 403),
    ):
        with _client(factory, **credentials) as client:
            response = client.post(EXPORT_ROUTE, params=CSV_WINDOW)
            assert response.status_code == status
            assert "Content-Disposition" not in response.headers
    with _client(factory, admin=admin) as client:
        response = client.post(
            EXPORT_ROUTE, params=CSV_WINDOW, headers={"Origin": "https://outside.example"}
        )
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "CSRF_ORIGIN_INVALID"
    with factory() as db:
        assert db.scalars(select(AuditLog).where(AuditLog.action == EXPORT_ACTION)).first() is None
