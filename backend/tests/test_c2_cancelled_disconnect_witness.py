"""Terminal-only v1 witness tests with real API/ORM and explicit transport seams."""

from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy import inspect, select
from test_c2_nofile_lease_lifecycle import (
    acquire,  # noqa: F401
    client_for,
    configure,
    seed,
)
from test_c2_nofile_lease_lifecycle import (
    nofile_mysql_factory as _mysql_factory,
)
from test_c2_nofile_lease_lifecycle import sqlite_factory as _sqlite_factory
from test_guacamole_adapter import _connect_v1, _v1_event_payload

import app.guacamole.service as guacamole
from app.api.auth import require_admin
from app.db.models import (
    GuacamoleEventReceipt,
    GuacamoleLaunchClaim,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    GuacamoleRevokeOutbox,
    RemoteSession,
    User,
    UserRole,
    WorkspaceInstance,
    WorkspaceLease,
    WorkspaceLeaseSlot,
    utcnow,
)
from app.guacamole import FakeGuacamoleProvider


@pytest.fixture(name="nofile_mysql_factory")
def mysql_factory(monkeypatch):
    yield from _mysql_factory.__wrapped__(monkeypatch)


@pytest.fixture(name="workspace_db")
def sqlite_database(tmp_path):
    yield from _sqlite_factory.__wrapped__(tmp_path)


@contextmanager
def connected(factory, monkeypatch, tmp_path):
    settings = configure(monkeypatch, tmp_path / "unused-no-file-root")
    operator, environment, instance = seed(factory)
    provider = FakeGuacamoleProvider()
    with client_for(factory, operator, settings, provider) as client:
        lease, _ = acquire(client, environment.id)
        assert lease.status_code == 201, lease.text
        lease_id = lease.json()["id"]
        response = client.post(
            f"/api/v1/leases/{lease_id}/launch", json={"idempotency_key": uuid.uuid4().hex}
        )
        assert response.status_code == 200, response.text
        launch = response.json()
        response = client.post(
            "/api/v1/guacamole/launch-authorizations",
            json={
                "lease_id": lease_id,
                "launch_reference": launch["launch_reference"],
                "redeem_attempt_id": str(uuid.uuid4()),
                "operation": "INITIAL_REDEEM",
            },
        )
        assert response.status_code == 200, response.text
        authorization = response.json()
        response = client.post(
            f"/api/v1/guacamole/launch-authorizations/{authorization['authorization_id']}/commit",
            json={
                "lease_id": lease_id,
                "launch_reference": launch["launch_reference"],
                "browser_session_digest": "b" * 64,
            },
        )
        assert response.status_code == 200, response.text
        tunnel = str(uuid.uuid4())
        response = _connect_v1(client, launch, instance.guacamole_connection_id, tunnel)
        assert response.status_code == 200, response.text
        requested = client.post(
            f"/api/v1/leases/{lease_id}/disconnect", json={"idempotency_key": uuid.uuid4().hex}
        )
        assert requested.status_code == 200 and requested.json()["status"] == "IN_USE"
        with factory() as session:
            claims = session.scalars(select(GuacamoleLaunchClaim)).all()
            assert claims and all(row.state == "CANCELLED" for row in claims)
            assert (
                session.scalar(select(GuacamoleLaunchIntent)).status
                == GuacamoleLaunchIntentStatus.EXPIRED
            )
        payload = _v1_event_payload(
            launch=launch,
            connection_id=instance.guacamole_connection_id,
            session_id=tunnel,
            event_type="DISCONNECT",
            disconnect_reason="client",
        )
        yield SimpleNamespace(
            client=client,
            launch=launch,
            lease_id=uuid.UUID(lease_id),
            instance_id=instance.id,
            provider=provider,
            settings=settings,
            authorization=authorization,
            payload=payload,
            tunnel=tunnel,
        )


def business_snapshot(factory):
    result = {}
    with factory() as session:
        for model in (
            WorkspaceLease,
            WorkspaceInstance,
            WorkspaceLeaseSlot,
            GuacamoleLaunchClaim,
            GuacamoleLaunchIntent,
            RemoteSession,
            GuacamoleEventReceipt,
            GuacamoleRevokeOutbox,
        ):
            mapper = inspect(model)
            rows = session.scalars(select(model)).all()
            result[model.__name__] = sorted(
                [
                    tuple((column.key, getattr(row, column.key)) for column in mapper.columns)
                    for row in rows
                ],
                key=repr,
            )
    return result


NEGATIVE_CASES = [
    "request-at",
    "request-key",
    "request-key-empty",
    "revoke-missing",
    "revoke-reference",
    "revoke-lease",
    "revoke-reason",
    "session-missing",
    "session-connect-id",
    "session-ticket",
    "session-browser",
    "session-connection",
    "session-reference",
    "session-lease",
    "session-tunnel",
    "session-already-terminal",
    "receipt-missing",
    "receipt-status",
    "receipt-http",
    "receipt-result",
    "receipt-version",
    "receipt-committed",
    "receipt-type",
    "receipt-event-id",
    "receipt-remote-session",
    "receipt-lease",
    "receipt-ticket",
    "receipt-browser",
    "receipt-connection",
    "receipt-reference",
    "receipt-tunnel",
    "receipt-payload-sha",
    "claim-missing",
    "claim-browser",
    "claim-state",
    "claim-operation",
    "claim-reference",
    "intent-missing",
    "intent-connection",
    "intent-state",
    "instance-connection",
    "payload-new-session",
    "payload-ticket",
    "payload-browser",
    "payload-connection",
    "payload-reference",
]


@pytest.mark.parametrize("case", NEGATIVE_CASES)
def test_c2_cancelled_terminal_requires_every_persisted_identity_and_proof(
    workspace_db, monkeypatch, tmp_path, case
):
    with connected(workspace_db, monkeypatch, tmp_path) as state:
        payload = dict(state.payload)
        with workspace_db() as session:
            lease = session.get(WorkspaceLease, state.lease_id)
            remote = session.scalar(select(RemoteSession))
            receipt = session.scalar(select(GuacamoleEventReceipt))
            claim = session.scalar(select(GuacamoleLaunchClaim))
            intent = session.scalar(select(GuacamoleLaunchIntent))
            revoke = session.scalar(select(GuacamoleRevokeOutbox))
            instance = session.get(WorkspaceInstance, state.instance_id)
            if case == "request-at":
                lease.disconnect_requested_at = None
            elif case == "request-key":
                lease.disconnect_request_key_hash = None
            elif case == "request-key-empty":
                lease.disconnect_request_key_hash = ""
            elif case == "revoke-missing":
                session.delete(revoke)
            elif case == "revoke-reference":
                revoke.launch_reference = "other-reference"
            elif case == "revoke-lease":
                revoke.lease_id = uuid.uuid4()
            elif case == "revoke-reason":
                revoke.reason = "FOREIGN"
            elif case == "session-missing":
                session.delete(remote)
            elif case == "session-connect-id":
                remote.connect_event_id = None
            elif case == "session-ticket":
                remote.ticket_digest = "c" * 64
            elif case == "session-browser":
                remote.browser_session_digest = "c" * 64
            elif case == "session-connection":
                remote.connection_id = "other-connection"
            elif case == "session-reference":
                remote.launch_reference = "other-reference"
            elif case == "session-lease":
                remote.lease_id = uuid.uuid4()
            elif case == "session-tunnel":
                remote.guacamole_session_id = str(uuid.uuid4())
            elif case == "session-already-terminal":
                remote.disconnected_at = utcnow()
            elif case == "receipt-missing":
                session.delete(receipt)
            elif case == "receipt-status":
                receipt.status = "REJECTED_FINAL"
            elif case == "receipt-http":
                receipt.result_http_status = 503
            elif case == "receipt-result":
                receipt.result_code = "WRONG_RESULT"
            elif case == "receipt-version":
                receipt.canonicalization_version = "legacy"
            elif case == "receipt-committed":
                receipt.committed_at = None
            elif case == "receipt-type":
                receipt.event_type = "DISCONNECT"
            elif case == "receipt-event-id":
                receipt.event_id = uuid.uuid4()
            elif case == "receipt-remote-session":
                receipt.remote_session_id = uuid.uuid4()
            elif case == "receipt-lease":
                receipt.lease_id = uuid.uuid4()
            elif case == "receipt-ticket":
                receipt.ticket_digest = "c" * 64
            elif case == "receipt-browser":
                receipt.browser_session_digest = "c" * 64
            elif case == "receipt-connection":
                receipt.connection_id = "other-connection"
            elif case == "receipt-reference":
                receipt.launch_reference = "other-reference"
            elif case == "receipt-tunnel":
                receipt.guacamole_session_id = str(uuid.uuid4())
            elif case == "receipt-payload-sha":
                receipt.payload_sha256 = "c" * 64
            elif case == "claim-missing":
                session.delete(claim)
            elif case == "claim-browser":
                claim.browser_session_digest = "c" * 64
            elif case == "claim-state":
                claim.state = "AUTHORIZED"
            elif case == "claim-operation":
                claim.operation = "FOREIGN"
            elif case == "claim-reference":
                claim.launch_reference = "other-reference"
            elif case == "intent-missing":
                session.delete(intent)
            elif case == "intent-connection":
                intent.connection_id = "other-connection"
            elif case == "intent-state":
                intent.status = GuacamoleLaunchIntentStatus.PENDING
            elif case == "instance-connection":
                instance.guacamole_connection_id = "other-connection"
            elif case == "payload-new-session":
                payload["guacamole_session_id"] = str(uuid.uuid4())
            elif case == "payload-ticket":
                payload["ticket_digest"] = "c" * 64
            elif case == "payload-browser":
                payload["browser_session_digest"] = "c" * 64
            elif case == "payload-connection":
                payload["connection_id"] = "other-connection"
            elif case == "payload-reference":
                payload["launch_reference"] = "other-reference"
            session.commit()
        _body, payload["payload_sha256"] = guacamole._canonical_event_payload(
            event_id=uuid.UUID(payload["event_id"]),
            event_type="DISCONNECT",
            lease_id=state.lease_id,
            connection_id=payload["connection_id"],
            launch_reference=payload["launch_reference"],
            guacamole_session_id=payload["guacamole_session_id"],
            ticket_digest=payload["ticket_digest"],
            browser_session_digest=payload["browser_session_digest"],
            disconnect_reason="client",
        )
        before = business_snapshot(workspace_db)
        response = state.client.post("/api/v1/guacamole/events/disconnect", json=payload)
        assert response.status_code in {401, 404, 409}, response.text
        assert business_snapshot(workspace_db) == before


def test_c2_cancelled_claim_still_cannot_authorize_commit_or_connect(
    workspace_db, monkeypatch, tmp_path
):
    with connected(workspace_db, monkeypatch, tmp_path) as state:
        before = business_snapshot(workspace_db)
        authorized = state.client.post(
            "/api/v1/guacamole/launch-authorizations",
            json={
                "lease_id": str(state.lease_id),
                "launch_reference": state.launch["launch_reference"],
                "redeem_attempt_id": str(uuid.uuid4()),
                "operation": "INITIAL_REDEEM",
            },
        )
        assert authorized.status_code == 409
        committed = state.client.post(
            f"/api/v1/guacamole/launch-authorizations/{state.authorization['authorization_id']}/commit",
            json={
                "lease_id": str(state.lease_id),
                "launch_reference": state.launch["launch_reference"],
                "browser_session_digest": "b" * 64,
            },
        )
        assert committed.status_code == 409
        attempt = _connect_v1(
            state.client, state.launch, state.payload["connection_id"], str(uuid.uuid4())
        )
        assert attempt.status_code in {401, 409}
        assert business_snapshot(workspace_db) == before


@pytest.mark.parametrize("bad_fence", ["pending", "old-generation"])
def test_c2_cancelled_terminal_does_not_bypass_releasing_fence(
    workspace_db, monkeypatch, tmp_path, bad_fence
):
    with connected(workspace_db, monkeypatch, tmp_path) as state:
        with workspace_db() as session:
            admin = session.scalar(select(User).where(User.role == UserRole.ADMIN))
        state.client.app.dependency_overrides[require_admin] = lambda: admin
        response = state.client.post(
            f"/api/v1/leases/{state.lease_id}/force-release",
            json={"confirmed": True, "reason": "synthetic fence check"},
        )
        assert response.status_code == 200, response.text
        with workspace_db() as session:
            lease = session.get(WorkspaceLease, state.lease_id)
            revoke = session.scalar(select(GuacamoleRevokeOutbox))
            assert lease.status.value == "RELEASING"
            # Pin the release-consumer fence explicitly. This negative fixture
            # does not claim that the prior housekeeping row was promoted by
            # the user-disconnect producer after its facts were cancelled.
            revoke.required_for_release = True
            revoke.release_generation = lease.release_generation
            if bad_fence == "old-generation":
                revoke.release_generation = (lease.release_generation or 1) - 1
                revoke.status = "SUCCEEDED"
            session.commit()
        response = state.client.post("/api/v1/guacamole/events/disconnect", json=state.payload)
        assert response.status_code == 409, response.text
        with workspace_db() as session:
            assert session.scalar(select(RemoteSession)).disconnected_at is None
            assert (
                session.scalar(
                    select(GuacamoleEventReceipt).where(
                        GuacamoleEventReceipt.event_type == "DISCONNECT"
                    )
                )
                is None
            )


def test_c2_mysql_duplicate_cancelled_terminal_serializes_on_lease(
    nofile_mysql_factory, monkeypatch, tmp_path
):
    factory = nofile_mysql_factory
    with connected(factory, monkeypatch, tmp_path) as state:
        real_locked = guacamole._locked_lease
        first_locked = threading.Event()
        second_entered = threading.Event()
        second_locked = threading.Event()
        release_first = threading.Event()
        lock = threading.Lock()
        ordinal = 0

        def locked(session, lease_id):
            nonlocal ordinal
            with lock:
                ordinal += 1
                number = ordinal
            if number == 2:
                second_entered.set()
            row = real_locked(session, lease_id)
            if number == 1:
                first_locked.set()
                assert release_first.wait(10)
            else:
                second_locked.set()
            return row

        monkeypatch.setattr(guacamole, "_locked_lease", locked)

        def deliver():
            payload = state.payload
            with factory() as session:
                return guacamole.record_disconnect_event(
                    session,
                    lease_id=state.lease_id,
                    guacamole_session_id=payload["guacamole_session_id"],
                    disconnect_reason="client",
                    event_id=uuid.UUID(payload["event_id"]),
                    connection_id=payload["connection_id"],
                    launch_reference=payload["launch_reference"],
                    ticket_digest=payload["ticket_digest"],
                    browser_session_digest=payload["browser_session_digest"],
                    canonicalization_version="v1",
                    payload_sha256=payload["payload_sha256"],
                ).replayed

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(deliver)
            assert first_locked.wait(5)
            second = pool.submit(deliver)
            assert second_entered.wait(5)
            assert not second_locked.wait(0.2)
            release_first.set()
            assert sorted([first.result(10), second.result(10)]) == [False, True]
        with factory() as session:
            receipts = session.scalars(
                select(GuacamoleEventReceipt).where(
                    GuacamoleEventReceipt.event_type == "DISCONNECT"
                )
            ).all()
            assert len(receipts) == 1 and receipts[0].event_id == uuid.UUID(
                state.payload["event_id"]
            )
            assert session.scalar(select(RemoteSession)).disconnect_event_id == receipts[0].event_id
            assert session.scalar(select(GuacamoleLaunchClaim)).state == "CANCELLED"
