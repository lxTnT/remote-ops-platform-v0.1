"""FE-012-21 live MySQL business-matrix assets.

These tests are opt-in and own one initially empty disposable MySQL 8.4
schema.  They exercise the already-frozen v1 receipt and release-fence
contracts through the API/service code.  No production endpoint, credential,
or default setting is changed by this module.

The fixed task-matrix references used below are:

* ``FE01221-BE-RECEIPT-*`` -> task-book sections 6.1 and 10 (R2/R3/R6).
* ``FE01221-BE-FENCE-*`` -> sections 6.1, 10 (R2), and 11.1/11.2.
* ``FE01221-BE-CONCURRENCY-*`` -> sections 4.4, 10 (R2), and 11.1.

Run only with ``RUN_FE01221_BACKEND_MYSQL=1``,
``FE01221_BACKEND_MYSQL_DISPOSABLE=1`` and a URL whose database name matches
``fe01221_test_<suffix>``.  The fixture migrates and drops only that schema.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool
from test_guacamole_adapter import (
    _acquire,
    _app,
    _connect_v1,
    _launch,
    _v1_event_payload,
    _with_browser_session_digest,
)

from alembic import command
from app.api.errors import AppError
from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.models import (
    EnvironmentType,
    GuacamoleEventReceipt,
    GuacamoleLaunchClaim,
    GuacamoleRevokeOutbox,
    Hospital,
    ProxmoxStatus,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    RemoteSession,
    User,
    UserRole,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
    utcnow,
)
from app.guacamole import FakeGuacamoleProvider
from app.guacamole.service import record_connect_event
from app.tasks.guacamole_revoke import run_revoke_once

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_FE01221_BACKEND_MYSQL") != "1",
    reason="the FE-012-21 backend business probe requires the isolated MySQL harness",
)


def _assert_empty_mysql_schema(connection) -> None:
    """Validate the MySQL version and empty-schema ownership precondition."""

    assert str(connection.scalar(text("SELECT VERSION()"))).startswith("8.4.")
    assert not inspect(connection).get_table_names(), "test database must start empty"


def _cleanup_mysql_schema(engine, *, schema_ownership_confirmed: bool) -> None:
    """Drop only a schema whose empty-database ownership was already confirmed."""

    if not schema_ownership_confirmed:
        return
    Base.metadata.drop_all(engine)
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE IF EXISTS alembic_version"))


@pytest.fixture
def mysql_factory(monkeypatch):
    assert os.getenv("FE01221_BACKEND_MYSQL_DISPOSABLE") == "1", (
        "disposable schema ownership is required"
    )
    raw = os.environ["FE01221_BACKEND_MYSQL_URL"]
    url = make_url(raw)
    assert url.get_backend_name() == "mysql"
    assert re.fullmatch(r"fe01221_test_[a-z0-9_]+", url.database or ""), (
        "isolated FE-012-21 test schema required"
    )
    engine = create_engine(
        raw,
        isolation_level="READ COMMITTED",
        pool_pre_ping=True,
        pool_size=8,
        max_overflow=4,
    )
    schema_ownership_confirmed = False
    try:
        with engine.connect() as connection:
            _assert_empty_mysql_schema(connection)
        schema_ownership_confirmed = True

        monkeypatch.setenv("APP_DATABASE_URL", raw)
        get_settings.cache_clear()
        root = Path(__file__).resolve().parents[1]
        config = Config(str(root / "alembic.ini"))
        config.set_main_option("script_location", str(root / "alembic"))
        historical_head = "20260913_0023"
        assert ScriptDirectory.from_config(config).get_revision(historical_head) is not None
        # This suite validates the FE-012-21 binary against its frozen source
        # contract; do not silently upgrade its disposable schema to FE-013D.
        command.upgrade(config, historical_head)
        factory = sessionmaker(engine, class_=Session, expire_on_commit=False)
        yield factory
    finally:
        try:
            _cleanup_mysql_schema(engine, schema_ownership_confirmed=schema_ownership_confirmed)
        finally:
            engine.dispose()
            get_settings.cache_clear()


def _seed_mysql(factory):
    """Seed one scenario with a unique synthetic Proxmox identity."""

    suffix = uuid4().hex
    proxmox_vm_id = 50_000 + int(suffix[:8], 16) % 1_000_000
    with factory() as session:
        operator = User(feishu_user_id=f"operator-{suffix}", name="脱敏操作员")
        other = User(feishu_user_id=f"other-{suffix}", name="脱敏同事")
        admin = User(feishu_user_id=f"admin-{suffix}", name="脱敏管理员", role=UserRole.ADMIN)
        hospital = Hospital(
            external_hospital_id=f"hospital-{suffix}",
            feishu_record_id=f"record-{suffix}",
            name="脱敏医院",
        )
        session.add_all([operator, other, admin, hospital])
        session.flush()
        environment = RemoteEnvironment(
            hospital_id=hospital.id,
            name=f"脱敏生产环境-{suffix}",
            environment_type=EnvironmentType.PRODUCTION,
            workspace_policy=WorkspacePolicy.DEDICATED,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        session.add(environment)
        session.flush()
        instance = WorkspaceInstance(
            dedicated_environment_id=environment.id,
            proxmox_node=f"fe01221-node-{suffix}",
            proxmox_vm_id=proxmox_vm_id,
            vm_name=f"fe01221-workspace-{suffix}",
            guacamole_connection_id=f"fe01221-guac-{suffix}",
            status=WorkspaceInstanceStatus.AVAILABLE,
            proxmox_status=ProxmoxStatus.RUNNING,
            proxmox_last_synced_at=utcnow(),
        )
        session.add(instance)
        session.commit()
    return operator, other, admin, environment, instance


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
    """Require an exact server-side InnoDB row wait before releasing the holder."""

    observer_engine = create_engine(
        raw_url,
        poolclass=NullPool,
        isolation_level="AUTOCOMMIT",
        connect_args={"read_timeout": 0.15, "write_timeout": 0.15},
    )
    try:
        with observer_engine.connect() as observer:
            expected = {
                "blocker": blocker,
                "schema_name": observer_engine.url.database,
                "table_name": table_name,
                "lock_data": "0x" + row_id.hex,
            }
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                rows = observer.execute(_PENDING_WAIT_SQL, expected).mappings().all()
                if any(
                    row["index_name"] == "PRIMARY"
                    and row["lock_type"] == "RECORD"
                    and row["request_status"] == "WAITING"
                    and row["blocker_status"] == "GRANTED"
                    and isinstance(row["lock_data"], str)
                    and row["lock_data"].lower() == expected["lock_data"]
                    for row in rows
                ):
                    return
                time.sleep(0.01)
    finally:
        observer_engine.dispose()
    raise AssertionError(
        f"no exact performance_schema wait for {table_name}/{row_id} before holder release"
    )


def _error_code(response) -> str:
    body = response.json()
    return str(body["error"]["code"])


def test_mysql_v1_receipt_replay_conflict_and_cross_type_identity(mysql_factory) -> None:
    """FE01221-BE-RECEIPT-01..03: replay is side-effect free and conflicts fail closed."""

    operator, _other, _admin, environment, instance = _seed_mysql(mysql_factory)
    with _app(
        mysql_factory,
        user=operator,
        provider=FakeGuacamoleProvider(),
        event_authorized=True,
    ) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"])).json()
        payload = _v1_event_payload(
            launch=launch,
            connection_id=instance.guacamole_connection_id,
            session_id="mysql-receipt-replay",
            event_type="CONNECT",
        )
        first = client.post("/api/v1/guacamole/events/connect", json=payload)
        assert first.status_code == 200, first.text
        with mysql_factory() as before:
            snapshot = (
                before.scalar(
                    select(WorkspaceLease.version).where(
                        WorkspaceLease.id == UUID(str(lease["id"]))
                    )
                ),
                before.scalar(
                    select(WorkspaceLease.status).where(WorkspaceLease.id == UUID(str(lease["id"])))
                ),
                len(before.scalars(select(RemoteSession)).all()),
                len(before.scalars(select(GuacamoleEventReceipt)).all()),
            )

        replay = client.post("/api/v1/guacamole/events/connect", json=payload)
        assert replay.status_code == 200, replay.text
        assert replay.json()["replayed"] is True
        with mysql_factory() as after:
            assert (
                after.scalar(
                    select(WorkspaceLease.version).where(
                        WorkspaceLease.id == UUID(str(lease["id"]))
                    )
                ),
                after.scalar(
                    select(WorkspaceLease.status).where(WorkspaceLease.id == UUID(str(lease["id"])))
                ),
                len(after.scalars(select(RemoteSession)).all()),
                len(after.scalars(select(GuacamoleEventReceipt)).all()),
            ) == snapshot

        changed = dict(payload)
        changed["connection_id"] = "mysql-receipt-different-body"
        changed.pop("payload_sha256", None)
        changed["payload_sha256"] = hashlib.sha256(
            json.dumps(changed, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
                "utf-8"
            )
        ).hexdigest()
        conflict = client.post("/api/v1/guacamole/events/connect", json=changed)
        assert conflict.status_code == 409, conflict.text
        assert _error_code(conflict) == "EVENT_PAYLOAD_CONFLICT"

        cross_type = dict(payload)
        cross_type["event_type"] = "DISCONNECT"
        cross_type["disconnect_reason"] = "network"
        cross_type.pop("payload_sha256", None)
        cross_type["payload_sha256"] = hashlib.sha256(
            json.dumps(
                cross_type, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
        ).hexdigest()
        cross_type_response = client.post("/api/v1/guacamole/events/disconnect", json=cross_type)
        assert cross_type_response.status_code == 409, cross_type_response.text
        assert _error_code(cross_type_response) == "EVENT_PAYLOAD_CONFLICT"


def test_mysql_v1_legacy_null_and_wrong_digest_have_no_business_side_effects(mysql_factory) -> None:
    """FE01221-BE-IDENTITY-01/02: null legacy and wrong digests reject before insert."""

    operator, _other, _admin, environment, instance = _seed_mysql(mysql_factory)
    with _app(
        mysql_factory,
        user=operator,
        provider=FakeGuacamoleProvider(),
        event_authorized=True,
    ) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"])).json()
        with mysql_factory() as mutate:
            claim = mutate.scalar(select(GuacamoleLaunchClaim))
            assert claim is not None
            claim.browser_session_digest = None
            mutate.commit()
        legacy_null = _connect_v1(
            client, launch, instance.guacamole_connection_id, "mysql-legacy-null"
        )
        assert legacy_null.status_code == 401, legacy_null.text
        assert _error_code(legacy_null) == "REMOTE_EVENT_UNAUTHORIZED"

    operator, _other, _admin, environment, instance = _seed_mysql(mysql_factory)
    with _app(
        mysql_factory,
        user=operator,
        provider=FakeGuacamoleProvider(),
        event_authorized=True,
    ) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"])).json()
        wrong_digest = _with_browser_session_digest(
            _v1_event_payload(
                launch=launch,
                connection_id=instance.guacamole_connection_id,
                session_id="mysql-wrong-digest",
                event_type="CONNECT",
            ),
            "c" * 64,
        )
        rejected = client.post("/api/v1/guacamole/events/connect", json=wrong_digest)
        assert rejected.status_code == 401, rejected.text
        assert _error_code(rejected) == "REMOTE_EVENT_UNAUTHORIZED"

    with mysql_factory() as check:
        assert check.scalar(select(RemoteSession)) is None
        assert check.scalar(select(GuacamoleEventReceipt)) is None


def test_mysql_required_revoke_fence_and_late_connect_terminal(mysql_factory) -> None:
    """FE01221-BE-FENCE-01: required revoke precedes disconnect and fences late connect."""

    operator, _other, admin, environment, instance = _seed_mysql(mysql_factory)
    provider = FakeGuacamoleProvider()
    with _app(mysql_factory, user=operator, provider=provider, event_authorized=True) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"])).json()
        connect = _connect_v1(client, launch, instance.guacamole_connection_id, "mysql-fence")
        assert connect.status_code == 200, connect.text

    with _app(mysql_factory, user=admin, provider=provider, event_authorized=True) as admin_client:
        releasing = admin_client.post(
            f"/api/v1/leases/{lease['id']}/force-release",
            json={"reason": "FE01221 synthetic fence", "confirmed": True},
        )
        assert releasing.status_code == 200, releasing.text
        with mysql_factory() as pending:
            revoke = pending.scalar(select(GuacamoleRevokeOutbox))
            assert revoke is not None
            assert revoke.required_for_release is True
            assert revoke.release_generation == pending.scalar(
                select(WorkspaceLease.release_generation).where(
                    WorkspaceLease.id == UUID(str(lease["id"]))
                )
            )

        disconnect_payload = _v1_event_payload(
            launch=launch,
            connection_id=instance.guacamole_connection_id,
            session_id="mysql-fence",
            event_type="DISCONNECT",
            disconnect_reason="server",
        )
        pending_disconnect = admin_client.post(
            "/api/v1/guacamole/events/disconnect", json=disconnect_payload
        )
        assert pending_disconnect.status_code == 409, pending_disconnect.text
        assert _error_code(pending_disconnect) == "GUACAMOLE_REVOKE_PENDING"

        with mysql_factory() as worker_session:
            delivered = run_revoke_once(
                worker_session,
                provider,
                settings=Settings(database_url=os.environ["FE01221_BACKEND_MYSQL_URL"]),
            )
            assert delivered is not None

        disconnected = admin_client.post(
            "/api/v1/guacamole/events/disconnect", json=disconnect_payload
        )
        assert disconnected.status_code == 200, disconnected.text

        late_connect = _v1_event_payload(
            launch=launch,
            connection_id=instance.guacamole_connection_id,
            session_id="mysql-fence",
            event_type="CONNECT",
        )
        late = admin_client.post("/api/v1/guacamole/events/connect", json=late_connect)
        assert late.status_code == 409, late.text
        # The semantic CONNECT receipt is checked before the terminal fence,
        # so an already-delivered CONNECT identity may surface as the stable
        # EVENT_ID_CONFLICT while still returning the required 409 fence.
        assert _error_code(late) == "EVENT_ID_CONFLICT"

    with mysql_factory() as check:
        assert len(check.scalars(select(RemoteSession)).all()) == 1
        assert len(check.scalars(select(GuacamoleEventReceipt)).all()) == 2


def test_mysql_late_connect_waits_on_terminal_commit_with_visible_lock(mysql_factory) -> None:
    """FE01221-BE-CONCURRENCY-01: two real connections serialize a late connect."""

    operator, _other, _admin, environment, instance = _seed_mysql(mysql_factory)
    with _app(
        mysql_factory,
        user=operator,
        provider=FakeGuacamoleProvider(),
        event_authorized=True,
    ) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"])).json()

    engine = mysql_factory.kw["bind"]
    raw_url = engine.url.render_as_string(hide_password=False)
    holder_connection = engine.connect()
    holder = Session(bind=holder_connection, expire_on_commit=False)
    holder_lease = holder.scalar(
        select(WorkspaceLease).where(WorkspaceLease.id == UUID(str(lease["id"]))).with_for_update()
    )
    assert holder_lease is not None
    holder_lease.status = WorkspaceLeaseStatus.DISCONNECTED
    terminal_event_id = uuid4()
    now = utcnow()
    terminal_session = RemoteSession(
        id=uuid4(),
        lease_id=holder_lease.id,
        guacamole_session_id="mysql-interleaved-terminal",
        disconnect_event_id=terminal_event_id,
        connection_id=instance.guacamole_connection_id,
        launch_reference=launch["launch_reference"],
        ticket_digest="a" * 64,
        browser_session_digest="b" * 64,
        connected_at=now,
        disconnected_at=now,
        disconnect_reason="server",
    )
    holder.add(terminal_session)
    holder.flush()
    holder.add(
        GuacamoleEventReceipt(
            event_id=terminal_event_id,
            event_type="DISCONNECT",
            lease_id=holder_lease.id,
            connection_id=instance.guacamole_connection_id,
            launch_reference=launch["launch_reference"],
            guacamole_session_id="mysql-interleaved-terminal",
            ticket_digest="a" * 64,
            browser_session_digest="b" * 64,
            canonicalization_version="v1",
            payload_sha256="d" * 64,
            status="COMMITTED",
            result_http_status=200,
            result_code="GUACAMOLE_DISCONNECT_RECORDED",
            remote_session_id=terminal_session.id,
            committed_at=now,
            witness_recorded_at=now,
        )
    )
    holder.flush()
    blocker = _connection_id(holder_connection)
    outcome: list[object] = []
    contender_ready = threading.Event()

    payload = _v1_event_payload(
        launch=launch,
        connection_id=instance.guacamole_connection_id,
        session_id="mysql-interleaved-terminal",
        event_type="CONNECT",
    )

    def contend() -> None:
        with mysql_factory() as contender:
            connection = contender.connection()
            contender.execute(text("SET SESSION innodb_lock_wait_timeout = 5"))
            contender_ready.set()
            try:
                record_connect_event(
                    contender,
                    lease_id=UUID(str(launch["lease_id"])),
                    connection_id=instance.guacamole_connection_id,
                    launch_reference=str(launch["launch_reference"]),
                    guacamole_session_id="mysql-interleaved-terminal",
                    event_id=UUID(str(payload["event_id"])),
                    ticket_digest=str(payload["ticket_digest"]),
                    browser_session_digest=str(payload["browser_session_digest"]),
                    canonicalization_version="v1",
                    payload_sha256=str(payload["payload_sha256"]),
                )
            except AppError as error:
                outcome.append(error.code)
            finally:
                del connection

    thread = threading.Thread(target=contend)
    thread.start()
    try:
        assert contender_ready.wait(5)
        _assert_pending_wait(
            raw_url=raw_url,
            blocker=blocker,
            table_name="workspace_leases",
            row_id=holder_lease.id,
        )
        holder.commit()
    finally:
        if holder.in_transaction():
            holder.rollback()
        thread.join(timeout=10)
        holder.close()
        holder_connection.close()
    assert not thread.is_alive(), "contender did not settle after holder commit"
    assert outcome == ["REMOTE_EVENT_AFTER_TERMINAL_DISCONNECT"]
