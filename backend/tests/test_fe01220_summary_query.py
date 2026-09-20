"""S3: summary selection belongs to the complete server-side result set."""

from datetime import timedelta
from uuid import UUID

import pytest
from sqlalchemy import event, select, text
from test_remote_environments import _client
from test_remote_environments import remote_context as _remote_context

from app.db.models import (
    EnvironmentType,
    ProxmoxStatus,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
    utcnow,
)

remote_context = _remote_context


def _seed(factory, hospital_id, states, *, start=1):
    ids = []
    with factory() as session:
        for index, state in enumerate(states, start=start):
            environment = RemoteEnvironment(
                id=UUID(int=index),
                hospital_id=hospital_id,
                name=f"synthetic-{index:03}",
                environment_type=EnvironmentType.TEST,
                workspace_policy=WorkspacePolicy.DEDICATED,
                status=RemoteEnvironmentStatus.ENABLED,
            )
            session.add(environment)
            session.add(
                WorkspaceInstance(
                    dedicated_environment_id=environment.id,
                    proxmox_node="synthetic-node",
                    proxmox_vm_id=index,
                    vm_name=f"synthetic-vm-{index}",
                    guacamole_connection_id=f"synthetic-connection-{index}",
                    status=WorkspaceInstanceStatus.AVAILABLE,
                    proxmox_status=ProxmoxStatus.STOPPED
                    if state == "NOT_RUNNING"
                    else ProxmoxStatus.RUNNING,
                    proxmox_last_synced_at=utcnow()
                    - timedelta(seconds=1000 if state == "PENDING_UPDATE" else 5),
                )
            )
            ids.append(str(environment.id))
        session.commit()
    return ids


def test_summary_filter_finds_only_available_eleventh_row_before_paging(
    remote_context, monkeypatch
):
    factory, hospital, _operator, admin = remote_context
    ids = _seed(factory, hospital.id, ["NOT_RUNNING"] * 10 + ["AVAILABLE"])

    def no_provider(*_args, **_kwargs):
        pytest.fail("GET summary must never call PVE")

    monkeypatch.setattr("app.proxmox.provider.HttpProxmoxProvider.get_vm_status", no_provider)
    with _client(factory, user=admin, admin=admin) as client:
        legacy = client.get("/api/v1/remote-environments", params={"limit": 10}).json()
        assert len(legacy) == 10
        assert ids[-1] not in [item["id"] for item in legacy]
        response = client.get(
            "/api/v1/remote-environments",
            params={
                "summary_state": "AVAILABLE",
                "summary_sort": "CAPACITY",
                "offset": 0,
                "limit": 10,
                "include_freshness": True,
            },
        )
        assert response.status_code == 200
        body = response.json()
        assert body["total"] == 1
        assert [item["id"] for item in body["items"]] == [ids[-1]]
        assert body["offset"] == 0 and body["limit"] == 10
        assert body["applied_summary_query"] == {
            "summary_state": "AVAILABLE",
            "summary_sort": "CAPACITY",
        }
        assert body["items"][0]["occupancy"]["capacity_available"] is None
        assert body["items"][0]["occupancy"]["capacity_total"] is None
        assert isinstance(body["items"][0]["evaluation"]["safe_member_count"], int)
        assert body["items"][0]["requestable"] is True
        empty = client.get(
            "/api/v1/remote-environments",
            params={
                "summary_state": "AVAILABLE",
                "offset": 10,
                "limit": 10,
                "include_freshness": True,
            },
        ).json()
        assert empty["items"] == [] and empty["total"] == 1
        assert empty["applied_summary_query"] == {
            "summary_state": "AVAILABLE",
            "summary_sort": None,
        }


def test_summary_sort_is_global_and_stable_across_pages(remote_context):
    factory, hospital, _operator, admin = remote_context
    states = ["PENDING_UPDATE", "NOT_RUNNING", "AVAILABLE"] * 5
    ids = _seed(factory, hospital.id, states)
    expected = sorted(
        ids,
        key=lambda value: (
            -int(states[int(UUID(value)) - 1] == "AVAILABLE"),
            int(states[int(UUID(value)) - 1] == "PENDING_UPDATE"),
            value,
        ),
    )
    with _client(factory, user=admin, admin=admin) as client:

        def page(offset):
            response = client.get(
                "/api/v1/remote-environments",
                params={
                    "summary_sort": "CAPACITY",
                    "offset": offset,
                    "limit": 10,
                    "include_freshness": True,
                },
            )
            assert response.status_code == 200
            assert response.json()["total"] == 15
            assert response.json()["applied_summary_query"] == {
                "summary_state": None,
                "summary_sort": "CAPACITY",
            }
            return [item["id"] for item in response.json()["items"]]

        assert page(0) + page(10) == expected
        assert page(0) == expected[:10]
        legacy = client.get(
            "/api/v1/remote-environments",
            params={
                "name": "synthetic-00",
                "status": "ENABLED",
                "limit": 100,
            },
        ).json()
        assert [item["id"] for item in legacy] == ids[:9]
        # The response's legacy category and other values remain unchanged.
        old = client.get(
            "/api/v1/remote-environments",
            params={
                "status_category": "AVAILABLE",
                "include_freshness": True,
            },
        ).json()
        combined = client.get(
            "/api/v1/remote-environments",
            params={
                "status_category": "AVAILABLE",
                "summary_state": "AVAILABLE",
                "include_freshness": True,
            },
        ).json()
        old_by_id = {item["id"]: item for item in old["items"]}
        assert combined["total"] == 5
        for item in combined["items"]:
            for key in (
                "requestable",
                "computed_state",
                "availability_error_code",
                "status_category",
                "evaluation",
            ):
                assert item[key] == old_by_id[item["id"]][key]


def test_summary_query_receipt_is_null_for_legacy_envelopes_and_plain_lists(remote_context):
    factory, _hospital, _operator, admin = remote_context
    with _client(factory, user=admin, admin=admin) as client:
        envelope = client.get(
            "/api/v1/remote-environments",
            params={"include_freshness": True},
        )
        assert envelope.status_code == 200
        assert envelope.json()["applied_summary_query"] is None

        plain = client.get("/api/v1/remote-environments")
        assert plain.status_code == 200
        assert isinstance(plain.json(), list)
        assert all("applied_summary_query" not in item for item in plain.json())


@pytest.mark.parametrize(
    "query",
    [
        {"summary_state": "INVALID"},
        {"summary_sort": "INVALID"},
        {"summary_state": ""},
        {"summary_sort": ""},
        {"summary_state": "available"},
        {"summary_sort": "capacity"},
    ],
)
def test_summary_query_rejects_invalid_values(remote_context, query):
    factory, _hospital, _operator, admin = remote_context
    with _client(factory, user=admin, admin=admin) as client:
        assert client.get("/api/v1/remote-environments", params=query).status_code == 422


def test_summary_query_preserves_operator_visibility(remote_context):
    factory, hospital, operator, admin = remote_context
    ids = _seed(factory, hospital.id, ["AVAILABLE"] * 11)
    with factory() as session:
        hidden = session.get(RemoteEnvironment, UUID(ids[-1]))
        hidden.status = RemoteEnvironmentStatus.DISABLED
        unknown_environment_id = UUID(ids[0])
        unknown_instance = session.scalar(
            select(WorkspaceInstance).where(
                WorkspaceInstance.dedicated_environment_id == unknown_environment_id
            )
        )
        assert unknown_instance is not None
        unknown_instance.status = WorkspaceInstanceStatus.MAINTENANCE
        now = utcnow()
        unknown_lease = WorkspaceLease(
            workspace_instance_id=unknown_instance.id,
            remote_environment_id=unknown_environment_id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.IN_USE,
            reason="synthetic active occupancy",
            started_at=now - timedelta(minutes=10),
            expected_end_at=now + timedelta(hours=1),
        )
        session.add(unknown_lease)
        session.flush()
        session.add(
            WorkspaceLeaseSlot(
                workspace_instance_id=unknown_instance.id,
                lease_id=unknown_lease.id,
            )
        )
        session.execute(text("PRAGMA ignore_check_constraints = ON"))
        session.execute(
            text("UPDATE workspace_leases SET status = 'FUTURE_STATE' WHERE id = :lease_id"),
            {"lease_id": unknown_lease.id.bytes},
        )
        session.commit()
    with _client(factory, user=operator) as client:
        visible = client.get(
            "/api/v1/remote-environments",
            params={
                "summary_sort": "CAPACITY",
                "include_freshness": True,
            },
        ).json()
        assert visible["total"] == 10
        assert ids[-1] not in [item["id"] for item in visible["items"]]
        assert all(item["evaluation"] is None for item in visible["items"])
        unknown_occupancy = client.get(
            "/api/v1/remote-environments",
            params={
                "summary_state": "BUSY_OR_BLOCKED",
                "summary_sort": "CAPACITY",
                "include_freshness": True,
            },
        ).json()
        assert unknown_occupancy["total"] == 1
        unknown_item = unknown_occupancy["items"][0]
        assert unknown_item["id"] == ids[0]
        assert unknown_item["availability_summary"]["state"] == "BUSY_OR_BLOCKED"
        assert unknown_item["occupancy"]["state"] == "UNKNOWN"
        assert unknown_item["evaluation"] is None
        disabled = client.get(
            "/api/v1/remote-environments",
            params={
                "summary_state": "DISABLED",
                "include_freshness": True,
            },
        ).json()
        assert disabled["items"] == [] and disabled["total"] == 0
    with _client(factory, user=admin, admin=admin) as client:
        disabled = client.get(
            "/api/v1/remote-environments",
            params={
                "summary_state": "DISABLED",
                "include_freshness": True,
            },
        ).json()
        assert disabled["total"] == 1
        assert [item["id"] for item in disabled["items"]] == [ids[-1]]


def test_summary_query_uses_batch_reads_when_candidate_count_grows(remote_context):
    factory, hospital, _operator, admin = remote_context
    _seed(factory, hospital.id, ["AVAILABLE"] * 11)
    counts = []
    engine = factory.kw["bind"]
    with _client(factory, user=admin, admin=admin) as client:
        for size in (11, 51):
            statements = []

            def collect(
                _connection, _cursor, statement, _parameters, _context, _many, rows=statements
            ):
                if statement.lstrip().upper().startswith("SELECT"):
                    rows.append(statement)

            event.listen(engine, "before_cursor_execute", collect)
            try:
                response = client.get(
                    "/api/v1/remote-environments",
                    params={
                        "summary_state": "AVAILABLE",
                        "summary_sort": "CAPACITY",
                        "limit": 10,
                        "include_freshness": True,
                    },
                )
                assert response.status_code == 200
                assert response.json()["total"] == size
                counts.append(len(statements))
            finally:
                event.remove(engine, "before_cursor_execute", collect)
            if size == 11:
                _seed(factory, hospital.id, ["AVAILABLE"] * 40, start=12)
    assert counts[1] <= counts[0] + 1
