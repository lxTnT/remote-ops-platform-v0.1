from datetime import datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import event, select
from test_p2_004_admin import _client
from test_p2_004_admin import admin_context as admin_context

from app.db.models import (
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
ANCHOR = datetime(2026, 11, 25, 3)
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
