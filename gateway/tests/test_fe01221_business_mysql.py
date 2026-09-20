"""FE-012-21 live Gateway MySQL business-matrix assets.

The module is deliberately opt-in.  It creates one disposable MySQL 8.4
Gateway schema, runs the production ``SqlAlchemyStore`` code, and drops only
that schema during teardown.  The tests cover the frozen predecessor identity,
browser-session race, and finite unknown-state owner contract; they do not add
defaults or change the Gateway implementation.

Matrix mapping:

* ``FE01221-GW-PRED-*`` -> FE-012-21 sections 4.2, 6.1 and 10 (R1/R2/R3/R6).
* ``FE01221-GW-RACE-01`` -> sections 4.4, 6.1 and 11.1.
* ``FE01221-GW-UNKNOWN-01`` -> section 12.4 owner-TTL/manual-hold contract.

Run only with ``RUN_FE01221_GATEWAY_MYSQL=1``,
``FE01221_GATEWAY_MYSQL_DISPOSABLE=1`` and a URL whose database name matches
``fe01221_gateway_test_<suffix>``.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from pydantic import AnyHttpUrl, SecretStr
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.adapters import FakeGuacamoleAdapter
from app.client import EventSendResult
from app.config import Settings
from app.errors import GatewayError
from app.models import Base, BrowserSessionRow, EventRow
from app.schemas import AuthorizeResponse, CommitResponse, Operation
from app.service import EventWorker, GatewayService
from app.sql_store import SqlAlchemyStore
from app.store import EventState, utcnow

CATALOG_DIGEST = "a" * 64


class _Control:
    def authorize(
        self,
        *,
        lease_id,
        launch_reference,
        redeem_attempt_id,
        operation,
    ) -> AuthorizeResponse:
        del redeem_attempt_id
        return AuthorizeResponse(
            authorization_id=uuid4(),
            lease_id=lease_id,
            launch_reference=launch_reference,
            operation=operation,
            lease_status="LEASED" if operation == Operation.INITIAL_REDEEM else "DISCONNECTED",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            connected_expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            claim_expires_at=datetime.now(timezone.utc) + timedelta(seconds=30),
        )

    def commit(
        self,
        *,
        authorization_id,
        lease_id,
        launch_reference,
        browser_session_digest,
    ) -> CommitResponse:
        del browser_session_digest
        return CommitResponse(
            authorization_id=authorization_id,
            lease_id=lease_id,
            launch_reference=launch_reference,
            status="COMMITTED",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )

    def send_event(self, *, event_type: str, payload: dict[str, object]) -> EventSendResult:
        del event_type, payload
        return EventSendResult(status_code=200)


def make_extension_service(
    store: SqlAlchemyStore | None = None, *, database_url: str
) -> tuple[GatewayService, SqlAlchemyStore]:
    settings = Settings(
        database_url=SecretStr(database_url),
        api_base_url=AnyHttpUrl("https://api.test"),
        gateway_key=SecretStr("gateway-secret-test-01"),
        control_key=SecretStr("control-secret-test-02"),
        event_key=SecretStr("event-secret-test-03"),
        extension_key=SecretStr("extension-secret-test-04"),
        browser_transport_mode="https",
        browser_allowed_origins=[AnyHttpUrl("https://ops.test")],
        handoff_allowed_paths=["/guacamole/"],
    )
    if store is None:
        store = SqlAlchemyStore(database_url)
    return GatewayService(
        settings,
        store=store,
        control=_Control(),
        adapter=FakeGuacamoleAdapter("/guacamole/"),
    ), store


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_FE01221_GATEWAY_MYSQL") != "1",
    reason="the FE-012-21 Gateway business probe requires the isolated MySQL harness",
)


@pytest.fixture
def mysql_store():
    assert os.getenv("FE01221_GATEWAY_MYSQL_DISPOSABLE") == "1", (
        "disposable Gateway schema ownership is required"
    )
    raw = os.environ["FE01221_GATEWAY_MYSQL_URL"]
    url = make_url(raw)
    assert url.get_backend_name() == "mysql"
    assert re.fullmatch(r"fe01221_gateway_test_[a-z0-9_]+", url.database or ""), (
        "isolated Gateway test schema required"
    )
    engine = create_engine(raw, pool_pre_ping=True, pool_size=8, max_overflow=4)
    store: SqlAlchemyStore | None = None
    try:
        with engine.connect() as connection:
            assert str(connection.scalar(text("SELECT VERSION()"))).startswith("8.4.")
            assert not inspect(connection).get_table_names(), (
                "Gateway test database must start empty"
            )
        store = SqlAlchemyStore(raw)
        store.initialize_schema()
        yield store
    finally:
        try:
            if store is not None:
                Base.metadata.drop_all(store.engine)
        finally:
            if store is not None:
                store.engine.dispose()
            engine.dispose()


_PENDING_WAIT_SQL = text(
    """
SELECT wt.PROCESSLIST_ID AS waiter, bt.PROCESSLIST_ID AS blocker,
       r.OBJECT_SCHEMA AS schema_name, r.OBJECT_NAME AS table_name,
       r.INDEX_NAME AS index_name, r.LOCK_TYPE AS lock_type,
       r.LOCK_STATUS AS request_status, b.LOCK_STATUS AS blocker_status,
       r.LOCK_DATA AS lock_data
FROM performance_schema.data_lock_waits AS w
JOIN performance_schema.data_locks AS r
  ON r.ENGINE = w.ENGINE AND r.ENGINE_LOCK_ID = w.REQUESTING_ENGINE_LOCK_ID
 AND r.THREAD_ID = w.REQUESTING_THREAD_ID
JOIN performance_schema.data_locks AS b
  ON b.ENGINE = w.ENGINE AND b.ENGINE_LOCK_ID = w.BLOCKING_ENGINE_LOCK_ID
 AND b.THREAD_ID = w.BLOCKING_THREAD_ID
JOIN performance_schema.threads AS wt ON wt.THREAD_ID = w.REQUESTING_THREAD_ID
JOIN performance_schema.threads AS bt ON bt.THREAD_ID = w.BLOCKING_THREAD_ID
WHERE w.ENGINE = 'INNODB'
  AND bt.PROCESSLIST_ID = :blocker
  AND r.OBJECT_SCHEMA = :schema_name AND b.OBJECT_SCHEMA = :schema_name
  AND r.OBJECT_NAME = :table_name AND b.OBJECT_NAME = :table_name
  AND r.INDEX_NAME = 'PRIMARY' AND b.INDEX_NAME = 'PRIMARY'
  AND r.LOCK_TYPE = 'RECORD' AND b.LOCK_TYPE = 'RECORD'
  AND r.LOCK_STATUS = 'WAITING' AND b.LOCK_STATUS = 'GRANTED'
  AND LOWER(r.LOCK_DATA) = :lock_data AND LOWER(b.LOCK_DATA) = :lock_data
"""
)


def _connection_id(connection) -> int:
    return connection.connection.driver_connection.thread_id()


def _assert_pending_wait(*, raw_url: str, blocker: int, table_name: str, row_id: UUID) -> None:
    observer_engine = create_engine(
        raw_url,
        poolclass=NullPool,
        isolation_level="AUTOCOMMIT",
        connect_args={"read_timeout": 0.15, "write_timeout": 0.15},
    )
    try:
        with observer_engine.connect() as observer:
            params = {
                "blocker": blocker,
                "schema_name": observer_engine.url.database,
                "table_name": table_name,
                "lock_data": "0x" + row_id.hex,
            }
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                rows = observer.execute(_PENDING_WAIT_SQL, params).mappings().all()
                if any(
                    row["index_name"] == "PRIMARY"
                    and row["lock_type"] == "RECORD"
                    and row["request_status"] == "WAITING"
                    and row["blocker_status"] == "GRANTED"
                    and isinstance(row["lock_data"], str)
                    and row["lock_data"].lower() == params["lock_data"]
                    for row in rows
                ):
                    return
                time.sleep(0.01)
    finally:
        observer_engine.dispose()
    raise AssertionError(f"no exact performance_schema wait for {table_name}/{row_id}")


def _issued_mysql_service(store: SqlAlchemyStore, raw_url: str):
    service, _ = make_extension_service(store, database_url=raw_url)
    lease_id = uuid4()
    launch_reference = f"remote-launch:fe01221-{uuid4()}"
    service.issue_launch(
        connection_id="fe01221-gateway-connection",
        lease_id=lease_id,
        launch_reference=launch_reference,
        expires_at=utcnow() + timedelta(minutes=5),
        catalog_digest=CATALOG_DIGEST,
    )
    redirect = service.redeem(
        launch_reference=launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)
    return service, lease_id, launch_reference, redirect


def _dead_letter_predecessor(store: SqlAlchemyStore, service, lease_id, launch_reference, redirect):
    tunnel = f"fe01221-predecessor-{uuid4()}"
    connect = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="connect",
        guacamole_session_id=tunnel,
    )
    claimed = store.claim_event(
        owner="fe01221-connect-owner",
        now=utcnow(),
        lease_seconds=10,
    )
    assert claimed is not None and claimed.event_id == connect.event_id
    assert store.mark_dead_letter(
        connect.event_id,
        error_class="GUACAMOLE_LAUNCH_EXPIRED",
        owner="fe01221-connect-owner",
    )
    service.revoke_launch(
        launch_reference=launch_reference,
        lease_id=lease_id,
        reason="LEASE_RELEASED",
    )
    disconnect = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="disconnect",
        guacamole_session_id=tunnel,
        disconnect_reason="server",
    )
    return connect, disconnect


def test_mysql_explicit_dead_letter_predecessor_requires_exact_identity_and_hash(
    mysql_store,
) -> None:
    """FE01221-GW-PRED-01: exact v1 predecessor is claimable after a revoke."""

    raw_url = os.environ["FE01221_GATEWAY_MYSQL_URL"]
    service, lease_id, launch_reference, redirect = _issued_mysql_service(mysql_store, raw_url)
    connect, disconnect = _dead_letter_predecessor(
        mysql_store, service, lease_id, launch_reference, redirect
    )
    claimed = mysql_store.claim_event(
        owner="fe01221-disconnect-owner",
        now=utcnow(),
        lease_seconds=10,
    )
    assert claimed is not None
    assert claimed.event_id == disconnect.event_id
    assert claimed.status == EventState.IN_FLIGHT
    assert claimed.predecessor_key == connect.event_key
    assert claimed.ticket_digest == connect.ticket_digest
    assert claimed.browser_session_digest == connect.browser_session_digest
    mysql_store.mark_delivered(claimed.event_id, now=utcnow(), owner="fe01221-disconnect-owner")


@pytest.mark.parametrize(
    "mutation",
    ["identity", "hash", "error", "terminal", "predecessor-key"],
    ids=[
        "FE01221-GW-PRED-IDENTITY",
        "FE01221-GW-PRED-HASH",
        "FE01221-GW-PRED-ERROR",
        "FE01221-GW-PRED-TERMINAL",
        "FE01221-GW-PRED-KEY",
    ],
)
def test_mysql_explicit_dead_letter_predecessor_rejects_mutated_context(
    mysql_store, mutation
) -> None:
    """FE01221-GW-PRED-02: mutated contexts keep the dependent close fail closed."""

    raw_url = os.environ["FE01221_GATEWAY_MYSQL_URL"]
    service, lease_id, launch_reference, redirect = _issued_mysql_service(mysql_store, raw_url)
    connect, disconnect = _dead_letter_predecessor(
        mysql_store, service, lease_id, launch_reference, redirect
    )
    with mysql_store.sessions() as session:
        predecessor = session.get(EventRow, connect.event_id)
        terminal = session.get(EventRow, disconnect.event_id)
        assert predecessor is not None and terminal is not None
        if mutation == "identity":
            predecessor.ticket_digest = "f" * 64
        elif mutation == "hash":
            predecessor.body_sha256 = "e" * 64
        elif mutation == "error":
            predecessor.last_error_class = "CONTROL_API_UNAVAILABLE"
        elif mutation == "terminal":
            predecessor.status = EventState.RETRYABLE.value
        else:
            terminal.predecessor_key = "connect|wrong-predecessor"
        session.commit()

    claimed = mysql_store.claim_event(
        owner="fe01221-negative-owner",
        now=utcnow(),
        lease_seconds=10,
        deadline_seconds=3600,
    )
    if mutation == "terminal":
        # RETRYABLE is a valid queue state for the predecessor itself.  The
        # contract under test is that this must not make the dependent
        # disconnect claimable; claim_event may legitimately return the
        # predecessor before it evaluates the blocked dependent.
        assert claimed is not None
        assert claimed.event_id == connect.event_id
        assert claimed.event_type == "connect"
        assert claimed.status == EventState.IN_FLIGHT
        with mysql_store.sessions() as check:
            persisted_predecessor = check.get(EventRow, connect.event_id)
            persisted_disconnect = check.get(EventRow, disconnect.event_id)
            assert persisted_predecessor is not None and persisted_disconnect is not None
            assert persisted_predecessor.status == EventState.IN_FLIGHT.value
            assert persisted_predecessor.lease_owner == "fe01221-negative-owner"
            assert persisted_disconnect.status == EventState.READY.value
        assert (
            mysql_store.claim_event(
                owner="fe01221-dependent-owner",
                now=utcnow(),
                lease_seconds=10,
                deadline_seconds=3600,
            )
            is None
        )
    else:
        assert claimed is None
    with mysql_store.sessions() as check:
        persisted = check.get(EventRow, disconnect.event_id)
        assert persisted is not None
        assert persisted.status == EventState.READY.value


def test_mysql_browser_session_deactivation_race_has_visible_innodb_wait(mysql_store) -> None:
    """FE01221-GW-RACE-01: session deactivation wins before outbox insert."""

    raw_url = os.environ["FE01221_GATEWAY_MYSQL_URL"]
    service, lease_id, _launch_reference, redirect = _issued_mysql_service(mysql_store, raw_url)
    with mysql_store.sessions() as lookup:
        browser = lookup.scalar(
            select(BrowserSessionRow).where(BrowserSessionRow.lease_id == lease_id)
        )
        assert browser is not None
        browser_id = browser.id

    holder_connection = mysql_store.engine.connect()
    holder = Session(bind=holder_connection, expire_on_commit=False)
    locked_browser = holder.scalar(
        select(BrowserSessionRow).where(BrowserSessionRow.id == browser_id).with_for_update()
    )
    assert locked_browser is not None
    locked_browser.active = 0
    holder.flush()
    blocker = _connection_id(holder_connection)
    ready = threading.Event()
    outcome: list[object] = []

    def contend() -> None:
        ready.set()
        try:
            service.extension_event(
                raw_ticket=redirect.ticket,
                browser_session=redirect.browser_session,
                event_type="connect",
                guacamole_session_id=f"fe01221-session-race-{uuid4()}",
            )
        except GatewayError as error:
            outcome.append((error.code, error.diagnostic_reason))

    thread = threading.Thread(target=contend)
    thread.start()
    try:
        assert ready.wait(5)
        _assert_pending_wait(
            raw_url=raw_url,
            blocker=blocker,
            table_name="gateway_browser_sessions",
            row_id=browser_id,
        )
        holder.commit()
    finally:
        if holder.in_transaction():
            holder.rollback()
        thread.join(timeout=10)
        holder.close()
        holder_connection.close()
    assert not thread.is_alive(), "Gateway event contender did not settle"
    assert outcome == [("GUACAMOLE_SESSION_CONFLICT", "BROWSER_SESSION_CONTEXT_MISMATCH")]
    with mysql_store.sessions() as check:
        assert check.scalar(select(EventRow)) is None


class _UnknownControl:
    def send_event(self, *, event_type: str, payload: dict[str, object]):
        del event_type, payload
        raise GatewayError("EVENT_STATE_UNKNOWN", "synthetic ACK/commit result boundary", 503)


def test_mysql_unknown_state_reaches_manual_hold_and_stale_owner_cannot_overwrite(
    mysql_store,
) -> None:
    """FE01221-GW-UNKNOWN-01: finite unknown ownership becomes a manual hold."""

    raw_url = os.environ["FE01221_GATEWAY_MYSQL_URL"]
    service, lease_id, _launch_reference, redirect = _issued_mysql_service(mysql_store, raw_url)
    event = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="connect",
        guacamole_session_id=f"fe01221-unknown-{uuid4()}",
    )
    original_body = dict(event.body)
    original_hash = event.body_sha256
    with mysql_store.sessions() as age:
        row = age.get(EventRow, event.event_id)
        assert row is not None
        row.created_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=2)
        age.commit()

    worker = EventWorker(service.settings, mysql_store, _UnknownControl())
    worker_result = worker.run_once(now=utcnow())
    assert worker_result is not None
    with mysql_store.sessions() as held:
        row = held.get(EventRow, event.event_id)
        assert row is not None
        assert row.status == EventState.MANUAL_HOLD.value
        assert row.last_error_class == "MANUAL_REVIEW_REQUIRED"
        assert row.last_error_code == "EVENT_STATE_UNKNOWN"
        assert row.lease_owner is None and row.lease_expires_at is None
        assert row.body_sha256 == original_hash
        assert row.body == json.dumps(
            original_body, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
    assert mysql_store.claim_event(owner="new-owner", now=utcnow(), lease_seconds=10) is None, (
        "MANUAL_HOLD must stay excluded from automatic claims"
    )

    second = service.extension_event(
        raw_ticket=redirect.ticket,
        browser_session=redirect.browser_session,
        event_type="connect",
        guacamole_session_id=f"fe01221-stale-owner-{uuid4()}",
    )
    first_now = utcnow()
    old = mysql_store.claim_event(owner="old-owner", now=first_now, lease_seconds=1)
    assert old is not None and old.event_id == second.event_id
    fresh = mysql_store.claim_event(
        owner="fresh-owner", now=first_now + timedelta(seconds=2), lease_seconds=10
    )
    assert fresh is not None and fresh.event_id == second.event_id
    mysql_store.mark_delivered(second.event_id, now=utcnow(), owner="fresh-owner")
    assert (
        mysql_store.mark_manual_hold(
            second.event_id,
            error_code="COMMIT_RESULT_UNKNOWN",
            error_http_status=503,
            owner="old-owner",
            now=utcnow(),
        )
        is False
    )
    with mysql_store.sessions() as check:
        row = check.get(EventRow, second.event_id)
        assert row is not None
        assert row.status == EventState.DELIVERED.value
        assert row.body_sha256 == second.body_sha256
