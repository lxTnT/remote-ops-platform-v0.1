from __future__ import annotations

import importlib.util
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session
from test_guacamole_adapter import (
    _acquire,
    _app,
    _connect,
    _launch,
    _seed,
    _v1_event_payload,
)
from test_guacamole_adapter import (
    guacamole_db as guacamole_db,
)

from app.api import auth
from app.api.auth import require_admin
from app.core import config
from app.db.models import (
    GuacamoleEventReceipt,
    ProxmoxRefreshControl,
    RemoteSession,
    WorkspaceInstance,
)
from app.guacamole import FakeGuacamoleProvider
from app.guacamole.service import _canonical_event_payload


@contextmanager
def _capture_orm_selects(factory):
    engine = factory.kw["bind"]
    records = []

    def capture(execute_state):
        statement = execute_state.statement
        if execute_state.session.get_bind() is not engine or not getattr(
            statement, "is_select", False
        ):
            return
        tables = [getattr(source, "name", str(source)) for source in statement.get_final_froms()]
        sql = str(statement.compile(dialect=engine.dialect))
        receipt_kind = None
        if "guacamole_event_receipts" in tables:
            lowered = sql.lower()
            columns = statement.column_descriptions
            if columns and columns[0].get("expr") is GuacamoleEventReceipt.event_id:
                receipt_kind = "terminal"
            elif "event_type =" in lowered:
                receipt_kind = "semantic"
            else:
                receipt_kind = "event_id"
        records.append(
            {
                "tables": tables,
                "for_update": getattr(statement, "_for_update_arg", None) is not None,
                "receipt_kind": receipt_kind,
                "sql": sql,
            }
        )

    event.listen(Session, "do_orm_execute", capture)
    try:
        yield records
    finally:
        event.remove(Session, "do_orm_execute", capture)


def test_v1_rejected_hash_preserves_pve_generation_and_control(guacamole_db):
    operator, _, _, environment, instance = _seed(guacamole_db)
    with _app(
        guacamole_db, user=operator, provider=FakeGuacamoleProvider(), event_authorized=True
    ) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"])).json()
        with guacamole_db() as session:
            row = session.get(WorkspaceInstance, instance.id)
            row.observation_generation = 37
            session.add(ProxmoxRefreshControl(id=1, enabled=False, consecutive_failures=3))
            session.commit()
            before = dict(session.execute(select(ProxmoxRefreshControl.__table__)).mappings().one())
        payload = _v1_event_payload(
            launch=launch,
            connection_id=instance.guacamole_connection_id,
            session_id="integration-tunnel",
            event_type="CONNECT",
        )
        payload["payload_sha256"] = "0" * 64
        response = client.post("/api/v1/guacamole/events/connect", json=payload)
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "EVENT_PAYLOAD_CONFLICT"
        with guacamole_db() as session:
            assert session.get(WorkspaceInstance, instance.id).observation_generation == 37
            assert (
                dict(session.execute(select(ProxmoxRefreshControl.__table__)).mappings().one())
                == before
            )
            assert session.scalar(select(GuacamoleEventReceipt)) is None


def test_strict_event_schema_keeps_admin_identity_permission_and_user_no_leak(
    guacamole_db, monkeypatch
):
    operator, _, admin, environment, instance = _seed(guacamole_db)
    protected = {"proxmox_node", "proxmox_vm_id", "vm_ip", "guacamole_connection_id"}
    with _app(
        guacamole_db, user=operator, provider=FakeGuacamoleProvider(), event_authorized=True
    ) as client:
        # Exercise the real AdminUser dependency, not the convenience fixture override.
        client.app.dependency_overrides.pop(require_admin)
        monkeypatch.setattr(auth, "get_current_user", lambda request, session: operator)
        settings = config.get_settings()
        monkeypatch.setattr(
            config,
            "get_settings",
            lambda: settings.model_copy(update={"environment": "controlled"}),
        )
        response = client.post(
            "/api/v1/guacamole/events/connect",
            json={
                "lease_id": str(UUID(int=123)),
                "connection_id": "synthetic",
                "launch_reference": "synthetic",
                "guacamole_session_id": "synthetic",
            },
        )
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "EVENT_SCHEMA_VERSION_REQUIRED"
        assert client.get(f"/api/v1/admin/workspace-instances/{instance.id}").status_code == 403
        ordinary = client.get(f"/api/v1/workspace-instances/{instance.id}")
        assert ordinary.status_code == 200
        assert not protected.intersection(ordinary.json())
    with _app(guacamole_db, user=admin) as client:
        client.app.dependency_overrides.pop(require_admin)
        monkeypatch.setattr(auth, "get_current_user", lambda request, session: admin)
        detail = client.get(f"/api/v1/admin/workspace-instances/{instance.id}")
        assert detail.status_code == 200
        assert detail.json()["proxmox_vm_id"] == instance.proxmox_vm_id
        assert detail.json()["guacamole_connection_id"] == instance.guacamole_connection_id


@pytest.mark.parametrize(
    "event_type,reason", [("CONNECT", None), ("DISCONNECT", None), ("DISCONNECT", "合成断开")]
)
def test_canonical_hash_matches_gateway_for_same_utf8_identity(event_type, reason):
    path = Path(__file__).resolve().parents[2] / "gateway/app/canonical.py"
    spec = importlib.util.spec_from_file_location("f21_gateway_canonical", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    values = dict(
        event_id=UUID(int=1),
        event_type=event_type,
        lease_id=UUID(int=2),
        connection_id="合成连接",
        launch_reference="launch:synthetic",
        guacamole_session_id="tunnel:synthetic",
        ticket_digest="a" * 64,
        browser_session_digest="b" * 64,
        disconnect_reason=reason,
    )
    body, digest = _canonical_event_payload(**values)
    gateway_body = module.canonical_event_body(**values)
    assert body == gateway_body
    assert digest == module.canonical_event_hash(gateway_body)
    assert "payload_sha256" not in body


@pytest.mark.parametrize(
    "event_type,event_id,expected",
    [
        (
            "CONNECT",
            "11111111-1111-1111-1111-111111111111",
            "b6a68c209b3432531998586fb43b4750e4f387367de63aafbcecfb967e723e48",
        ),
        (
            "DISCONNECT",
            "22222222-2222-2222-2222-222222222222",
            "c1de08242b9db8c0febd115709823d5972709dfd7922b015f16833a25701f0c8",
        ),
    ],
)
def test_canonical_hash_matches_frozen_contract_fixture(event_type, event_id, expected):
    _, digest = _canonical_event_payload(
        event_id=UUID(event_id),
        event_type=event_type,
        lease_id=UUID(int=1),
        connection_id="rdp-01",
        launch_reference="launch-01",
        guacamole_session_id="tunnel-01",
        ticket_digest="a" * 64,
        browser_session_digest="b" * 64,
        disconnect_reason=None,
    )
    assert digest == expected


def test_v1_connect_preserves_nbsp_session_identity_through_api_and_receipt(guacamole_db):
    operator, _, _, environment, instance = _seed(guacamole_db)
    expected = "\u00a0synthetic-nbsp-tunnel\u00a0"
    with _app(
        guacamole_db, user=operator, provider=FakeGuacamoleProvider(), event_authorized=True
    ) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"])).json()
        payload = _v1_event_payload(
            launch=launch,
            connection_id=instance.guacamole_connection_id,
            session_id=expected,
            event_type="CONNECT",
        )
        response = client.post("/api/v1/guacamole/events/connect", json=payload)
        assert response.status_code == 200, response.text
        assert response.json()["replayed"] is False

        with guacamole_db() as session:
            remote = session.scalar(select(RemoteSession))
            receipt = session.scalar(
                select(GuacamoleEventReceipt).where(
                    GuacamoleEventReceipt.event_id == UUID(payload["event_id"])
                )
            )
            assert remote is not None
            assert receipt is not None
            assert (
                remote.guacamole_session_id,
                receipt.guacamole_session_id,
            ) == (expected, expected)

        replay = client.post("/api/v1/guacamole/events/connect", json=payload)
        assert replay.status_code == 200, replay.text
        assert replay.json()["replayed"] is True
        with guacamole_db() as session:
            remote = session.scalar(select(RemoteSession))
            receipt = session.scalar(select(GuacamoleEventReceipt))
            assert remote is not None and remote.guacamole_session_id == expected
            assert receipt is not None and receipt.guacamole_session_id == expected


def test_v1_connect_rejects_ascii_edge_space_identity_without_side_effects(guacamole_db):
    operator, _, _, environment, instance = _seed(guacamole_db)
    with _app(
        guacamole_db, user=operator, provider=FakeGuacamoleProvider(), event_authorized=True
    ) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"])).json()
        payload = _v1_event_payload(
            launch=launch,
            connection_id=instance.guacamole_connection_id,
            session_id=" synthetic-ascii-space ",
            event_type="CONNECT",
        )
        response = client.post("/api/v1/guacamole/events/connect", json=payload)
        assert response.status_code == 422
        with guacamole_db() as session:
            assert session.scalar(select(RemoteSession)) is None
            assert session.scalar(select(GuacamoleEventReceipt)) is None


def test_v1_delayed_disconnect_preserves_nbsp_identity_and_replay(guacamole_db):
    from app.core.config import Settings
    from app.tasks.guacamole_revoke import run_revoke_once

    operator, _, admin, environment, instance = _seed(guacamole_db)
    provider = FakeGuacamoleProvider()
    expected = "\u00a0synthetic-delayed-nbsp\u00a0"
    with _app(
        guacamole_db, user=operator, provider=provider, event_authorized=True
    ) as operator_client:
        lease = _acquire(operator_client, environment.id)
        launch = _launch(operator_client, str(lease["id"])).json()
        with _app(
            guacamole_db, user=admin, provider=provider, event_authorized=True
        ) as admin_client:
            releasing = admin_client.post(
                f"/api/v1/leases/{lease['id']}/force-release",
                json={"reason": "synthetic delayed disconnect identity", "confirmed": True},
            )
            assert releasing.status_code == 200, releasing.text
            with guacamole_db() as session:
                delivered = run_revoke_once(
                    session,
                    FakeGuacamoleProvider(),
                    settings=Settings(database_url="sqlite:///ignored"),
                )
                assert delivered is not None

        payload = _v1_event_payload(
            launch=launch,
            connection_id=instance.guacamole_connection_id,
            session_id=expected,
            event_type="DISCONNECT",
            disconnect_reason="network",
        )
        response = operator_client.post(
            "/api/v1/guacamole/events/disconnect", json=payload
        )
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "FORCE_RELEASED"
        with guacamole_db() as session:
            remote = session.scalar(select(RemoteSession))
            receipt = session.scalar(
                select(GuacamoleEventReceipt).where(
                    GuacamoleEventReceipt.event_id == UUID(payload["event_id"])
                )
            )
            assert remote is not None and remote.disconnected_at is not None
            assert receipt is not None
            assert (
                remote.guacamole_session_id,
                receipt.guacamole_session_id,
            ) == (expected, expected)
            accepted_generation = receipt.accepted_release_generation
            response_counts = (
                len(session.scalars(select(RemoteSession)).all()),
                len(session.scalars(select(GuacamoleEventReceipt)).all()),
            )
            assert response.json()["accepted_release_generation"] == accepted_generation

        replay = operator_client.post(
            "/api/v1/guacamole/events/disconnect", json=payload
        )
        assert replay.status_code == 200, replay.text
        assert replay.json()["replayed"] is True
        assert replay.json()["accepted_release_generation"] == accepted_generation
        with guacamole_db() as session:
            remote = session.scalar(select(RemoteSession))
            receipt = session.scalar(select(GuacamoleEventReceipt))
            assert remote is not None and remote.guacamole_session_id == expected
            assert receipt is not None and receipt.guacamole_session_id == expected
            assert receipt.accepted_release_generation == accepted_generation
            assert (
                len(session.scalars(select(RemoteSession)).all()),
                len(session.scalars(select(GuacamoleEventReceipt)).all()),
            ) == response_counts


def test_v1_nbsp_connect_then_disconnect_reuses_one_session(guacamole_db):
    operator, _, _, environment, instance = _seed(guacamole_db)
    expected = "\u00a0synthetic-normal-nbsp-session\u00a0"
    with _app(
        guacamole_db, user=operator, provider=FakeGuacamoleProvider(), event_authorized=True
    ) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"])).json()
        connected = client.post(
            "/api/v1/guacamole/events/connect",
            json=_v1_event_payload(
                launch=launch,
                connection_id=instance.guacamole_connection_id,
                session_id=expected,
                event_type="CONNECT",
            ),
        )
        assert connected.status_code == 200, connected.text
        disconnected = client.post(
            "/api/v1/guacamole/events/disconnect",
            json=_v1_event_payload(
                launch=launch,
                connection_id=instance.guacamole_connection_id,
                session_id=expected,
                event_type="DISCONNECT",
                disconnect_reason="network",
            ),
        )
        assert disconnected.status_code == 200, disconnected.text

    with guacamole_db() as session:
        remotes = session.scalars(select(RemoteSession)).all()
        receipts = session.scalars(select(GuacamoleEventReceipt)).all()
        assert len(remotes) == 1
        assert remotes[0].guacamole_session_id == expected
        assert remotes[0].disconnected_at is not None
        assert len(receipts) == 2
        assert {receipt.guacamole_session_id for receipt in receipts} == {expected}


def test_legacy_connect_keeps_stripped_session_identity(guacamole_db):
    operator, _, _, environment, instance = _seed(guacamole_db)
    raw_identity = "\u00a0synthetic-legacy-connect\u00a0"
    with _app(
        guacamole_db, user=operator, provider=FakeGuacamoleProvider(), event_authorized=True
    ) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"])).json()
        response = _connect(
            client, launch, instance.guacamole_connection_id, raw_identity
        )
        assert response.status_code == 200, response.text

    with guacamole_db() as session:
        remote = session.scalar(select(RemoteSession))
        assert remote is not None
        assert remote.guacamole_session_id == raw_identity.strip()
        assert session.scalar(select(GuacamoleEventReceipt)) is None


def test_legacy_delayed_disconnect_keeps_stripped_session_identity(guacamole_db):
    from app.core.config import Settings
    from app.tasks.guacamole_revoke import run_revoke_once

    operator, _, admin, environment, instance = _seed(guacamole_db)
    provider = FakeGuacamoleProvider()
    raw_identity = "\u00a0synthetic-legacy-delayed-disconnect\u00a0"
    with _app(
        guacamole_db, user=operator, provider=provider, event_authorized=True
    ) as operator_client:
        lease = _acquire(operator_client, environment.id)
        launch = _launch(operator_client, str(lease["id"])).json()
        with _app(
            guacamole_db, user=admin, provider=provider, event_authorized=True
        ) as admin_client:
            releasing = admin_client.post(
                f"/api/v1/leases/{lease['id']}/force-release",
                json={"reason": "synthetic legacy delayed disconnect", "confirmed": True},
            )
            assert releasing.status_code == 200, releasing.text
            with guacamole_db() as session:
                delivered = run_revoke_once(
                    session,
                    FakeGuacamoleProvider(),
                    settings=Settings(database_url="sqlite:///ignored"),
                )
                assert delivered is not None

        response = operator_client.post(
            "/api/v1/guacamole/events/disconnect",
            json={
                "lease_id": launch["lease_id"],
                "connection_id": instance.guacamole_connection_id,
                "launch_reference": launch["launch_reference"],
                "guacamole_session_id": raw_identity,
                "disconnect_reason": "network",
            },
        )
        assert response.status_code == 200, response.text

    with guacamole_db() as session:
        remote = session.scalar(select(RemoteSession))
        assert remote is not None
        assert remote.guacamole_session_id == raw_identity.strip()
        assert session.scalar(select(GuacamoleEventReceipt)) is None


@pytest.mark.parametrize("event_type", ["CONNECT", "DISCONNECT"])
def test_v1_receipt_row_locks_follow_binding_and_precede_session_locks(
    guacamole_db, event_type
):
    operator, _, _, environment, instance = _seed(guacamole_db)
    with _app(
        guacamole_db, user=operator, provider=FakeGuacamoleProvider(), event_authorized=True
    ) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"])).json()
        if event_type == "DISCONNECT":
            connected = client.post(
                "/api/v1/guacamole/events/connect",
                json=_v1_event_payload(
                    launch=launch,
                    connection_id=instance.guacamole_connection_id,
                    session_id="lock-order-session",
                    event_type="CONNECT",
                ),
            )
            assert connected.status_code == 200, connected.text

        payload = _v1_event_payload(
            launch=launch,
            connection_id=instance.guacamole_connection_id,
            session_id="lock-order-session",
            event_type=event_type,
            disconnect_reason="network" if event_type == "DISCONNECT" else None,
        )
        path = f"/api/v1/guacamole/events/{event_type.lower()}"
        with _capture_orm_selects(guacamole_db) as statements:
            response = client.post(path, json=payload)
        assert response.status_code == 200, response.text

    locks = [item for item in statements if item["for_update"]]
    trace = "\n".join(
        f"{index}: {','.join(item['tables'])} "
        f"{'FOR UPDATE' if item['for_update'] else 'plain SELECT'} "
        f"receipt={item['receipt_kind'] or '-'}"
        for index, item in enumerate(statements)
    )
    lease_index = next(
        index
        for index, item in enumerate(locks)
        if "workspace_leases" in item["tables"]
    )
    binding_index = next(
        index
        for index, item in enumerate(locks)
        if "remote_environments" in item["tables"]
    )
    binding_indexes = [
        index
        for index, item in enumerate(locks)
        if "remote_environments" in item["tables"]
    ]
    session_index = next(
        index
        for index, item in enumerate(locks)
        if "remote_sessions" in item["tables"]
    )
    receipt_locks = [
        (index, item)
        for index, item in enumerate(locks)
        if "guacamole_event_receipts" in item["tables"]
    ]
    kinds = {item["receipt_kind"] for _, item in receipt_locks}
    assert "semantic" in kinds, f"actual ORM SELECT sequence:\n{trace}"
    if event_type == "CONNECT":
        assert "terminal" in kinds, f"actual ORM SELECT sequence:\n{trace}"
    assert lease_index < binding_index, f"actual ORM SELECT sequence:\n{trace}"
    assert all(
        index < session_index for index in binding_indexes
    ), f"actual ORM SELECT sequence:\n{trace}"
    assert all(
        binding_index < index < session_index for index, _ in receipt_locks
    ), f"actual ORM SELECT sequence:\n{trace}"


def test_v1_committed_connect_replay_precedes_later_terminal_receipt(guacamole_db):
    operator, _, _, environment, instance = _seed(guacamole_db)
    with _app(
        guacamole_db, user=operator, provider=FakeGuacamoleProvider(), event_authorized=True
    ) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"])).json()
        connect_payload = _v1_event_payload(
            launch=launch,
            connection_id=instance.guacamole_connection_id,
            session_id="connect-replay-after-terminal",
            event_type="CONNECT",
        )
        first_connect = client.post(
            "/api/v1/guacamole/events/connect", json=connect_payload
        )
        assert first_connect.status_code == 200, first_connect.text
        disconnect = client.post(
            "/api/v1/guacamole/events/disconnect",
            json=_v1_event_payload(
                launch=launch,
                connection_id=instance.guacamole_connection_id,
                session_id="connect-replay-after-terminal",
                event_type="DISCONNECT",
                disconnect_reason="network",
            ),
        )
        assert disconnect.status_code == 200, disconnect.text
        with guacamole_db() as session:
            counts_before = (
                len(session.scalars(select(RemoteSession)).all()),
                len(session.scalars(select(GuacamoleEventReceipt)).all()),
            )

        with _capture_orm_selects(guacamole_db) as statements:
            replay = client.post(
                "/api/v1/guacamole/events/connect", json=connect_payload
            )
        assert replay.status_code == 200, replay.text
        assert replay.json()["replayed"] is True
        assert replay.json()["remote_session_id"] == first_connect.json()["remote_session_id"]
        assert replay.json()["accepted_release_generation"] == first_connect.json()[
            "accepted_release_generation"
        ]

    locks = [item for item in statements if item["for_update"]]
    binding_index = next(
        index
        for index, item in enumerate(locks)
        if "remote_environments" in item["tables"]
    )
    session_index = next(
        index for index, item in enumerate(locks) if "remote_sessions" in item["tables"]
    )
    receipt_locks = [
        (index, item)
        for index, item in enumerate(locks)
        if "guacamole_event_receipts" in item["tables"]
    ]
    assert "terminal" not in {item["receipt_kind"] for _, item in receipt_locks}
    assert all(binding_index < index < session_index for index, _ in receipt_locks)
    with guacamole_db() as session:
        assert (
            len(session.scalars(select(RemoteSession)).all()),
            len(session.scalars(select(GuacamoleEventReceipt)).all()),
        ) == counts_before


def test_v1_late_connect_is_rejected_before_session_lock_by_terminal_receipt(
    guacamole_db,
):
    from app.core.config import Settings
    from app.tasks.guacamole_revoke import run_revoke_once

    operator, _, admin, environment, instance = _seed(guacamole_db)
    provider = FakeGuacamoleProvider()
    session_id = "late-connect-terminal-lock"
    with _app(
        guacamole_db, user=operator, provider=provider, event_authorized=True
    ) as operator_client:
        lease = _acquire(operator_client, environment.id)
        launch = _launch(operator_client, str(lease["id"])).json()
        with _app(
            guacamole_db, user=admin, provider=provider, event_authorized=True
        ) as admin_client:
            releasing = admin_client.post(
                f"/api/v1/leases/{lease['id']}/force-release",
                json={"reason": "synthetic terminal receipt fixture", "confirmed": True},
            )
            assert releasing.status_code == 200, releasing.text
            with guacamole_db() as session:
                delivered = run_revoke_once(
                    session,
                    FakeGuacamoleProvider(),
                    settings=Settings(database_url="sqlite:///ignored"),
                )
                assert delivered is not None

        disconnect = operator_client.post(
            "/api/v1/guacamole/events/disconnect",
            json=_v1_event_payload(
                launch=launch,
                connection_id=instance.guacamole_connection_id,
                session_id=session_id,
                event_type="DISCONNECT",
                disconnect_reason="network",
            ),
        )
        assert disconnect.status_code == 200, disconnect.text
        connect_payload = _v1_event_payload(
            launch=launch,
            connection_id=instance.guacamole_connection_id,
            session_id=session_id,
            event_type="CONNECT",
        )
        with _capture_orm_selects(guacamole_db) as statements:
            late_connect = operator_client.post(
                "/api/v1/guacamole/events/connect", json=connect_payload
            )
        assert late_connect.status_code == 409, late_connect.text
        assert late_connect.json()["error"]["code"] == "REMOTE_EVENT_AFTER_TERMINAL_DISCONNECT"

    locks = [item for item in statements if item["for_update"]]
    binding_index = next(
        index
        for index, item in enumerate(locks)
        if "remote_environments" in item["tables"]
    )
    receipt_locks = [
        (index, item)
        for index, item in enumerate(locks)
        if "guacamole_event_receipts" in item["tables"]
    ]
    assert "terminal" in {item["receipt_kind"] for _, item in receipt_locks}
    assert all(binding_index < index for index, _ in receipt_locks)
    assert not any("remote_sessions" in item["tables"] for item in locks)


@pytest.mark.parametrize(
    "branch", ["connect_normal", "connect_releasing", "disconnect_normal", "disconnect_delayed"]
)
@pytest.mark.parametrize("advance_current", [False, True])
def test_first_event_response_preserves_accepted_generation(
    guacamole_db, monkeypatch, branch, advance_current
):
    from app.core.config import Settings
    from app.db.models import WorkspaceLease
    from app.guacamole import service
    from app.tasks.guacamole_revoke import run_revoke_once

    _, _, admin, environment, instance = _seed(guacamole_db)
    with _app(
        guacamole_db, user=admin, provider=FakeGuacamoleProvider(), event_authorized=True
    ) as client:
        lease = _acquire(client, environment.id)
        lease_id = UUID(lease["id"])
        launch = _launch(client, str(lease_id)).json()

        def payload(kind):
            return _v1_event_payload(
                launch=launch,
                connection_id=instance.guacamole_connection_id,
                session_id="generation-witness",
                event_type=kind,
            )

        if branch == "disconnect_normal":
            result = client.post("/api/v1/guacamole/events/connect", json=payload("CONNECT"))
            assert result.status_code == 200, result.text
        if branch != "connect_normal":
            result = client.post(
                f"/api/v1/leases/{lease_id}/force-release",
                json={"reason": "synthetic generation regression", "confirmed": True},
            )
            assert result.status_code == 200, result.text
            with guacamole_db() as session:
                run_revoke_once(
                    session,
                    FakeGuacamoleProvider(),
                    settings=Settings(database_url="sqlite:///ignored"),
                )
        with guacamole_db() as session:
            accepted = session.get(WorkspaceLease, lease_id).release_generation
        # Completion seams keep the real event path and receipt writes, but model
        # a later generation without adding a production state-machine transition.
        if advance_current and branch != "connect_releasing":
            name = "mark_in_use" if branch == "connect_normal" else "complete_release"
            original = getattr(service, name)

            def advance(session, *args, **kwargs):
                result = original(session, *args, **kwargs)
                result.release_generation = (accepted or 0) + 7
                session.commit()
                return result

            monkeypatch.setattr(service, name, advance)
        event_type = "CONNECT" if branch.startswith("connect") else "DISCONNECT"
        body = payload(event_type)
        response = client.post(f"/api/v1/guacamole/events/{event_type.lower()}", json=body)
        assert response.status_code == 200, response.text
        with guacamole_db() as session:
            receipt = session.scalar(
                select(GuacamoleEventReceipt).where(
                    GuacamoleEventReceipt.event_id == UUID(body["event_id"])
                )
            )
            current = session.get(WorkspaceLease, lease_id).release_generation
            assert receipt.accepted_release_generation == accepted
        assert response.json()["accepted_release_generation"] == accepted
        assert response.json()["current_release_generation"] == current
        replay = client.post(f"/api/v1/guacamole/events/{event_type.lower()}", json=body)
        assert replay.status_code == 200, replay.text
        assert replay.json()["replayed"] is True
        assert replay.json()["accepted_release_generation"] == accepted
        assert replay.json()["current_release_generation"] == current
