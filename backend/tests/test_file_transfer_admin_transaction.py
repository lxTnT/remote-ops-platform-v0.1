"""Local controller contract tests; SQLite does not prove InnoDB locking."""

from contextlib import nullcontext
from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, event, func, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from test_fe012_file_transfer import _lease

from app.db.base import Base
from app.db.models import (
    AuditLog,
    FileTransferOutbox,
    FileTransferRecord,
    FileTransferSetting,
    TransferDirection,
    TransferStatus,
    User,
    UserRole,
    UserStatus,
    WorkspaceInstance,
    WorkspaceLease,
)
from app.workspaces import file_transfer_admin as controller


def test_production_rejects_sqlite():
    from app.workspaces.file_transfer_admin import _production_engine

    with pytest.raises(ValueError):
        _production_engine("sqlite://")


@pytest.fixture
def database():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False, autoflush=False)
    with factory() as session:
        lease = _lease(session)
        session.add(FileTransferSetting(id="global", kill_switch_enabled=False, state_version=7))
        actor = User(name="admin", role=UserRole.ADMIN, status=UserStatus.ACTIVE)
        session.add(actor)
        session.flush()
        record = FileTransferRecord(
            id=uuid4(),
            transfer_id="synthetic-active",
            lease_id=lease.id,
            operator_id=lease.user_id,
            direction=TransferDirection.UPLOAD,
            status=TransferStatus.STARTED,
            extension="txt",
            file_name_digest="a" * 64,
            byte_count=12,
            reason_code="TRANSFER_STARTED",
        )
        session.add(record)
        session.commit()
        ids = SimpleNamespace(
            lease=lease.id, instance=lease.workspace_instance_id, record=record.id, actor=actor.id
        )
    yield engine, factory, ids
    engine.dispose()


def test_admin_atomic_outbox_audit_and_dto(database):
    _, factory, ids = database
    result = controller._run_update(
        enabled=True, actor_user_id=ids.actor, session_factory=factory, allow_sqlite=True
    )
    assert result.state_version == 8
    assert result.cancelled_count == 1
    assert result.active_transfer_count == 0
    assert result.updated_by_name == "admin"
    with pytest.raises(FrozenInstanceError):
        result.state_version = 10
    with factory() as session:
        record = session.get(FileTransferRecord, ids.record)
        assert record.status == TransferStatus.CANCELLED
        assert record.byte_count == 12
        assert session.scalar(select(func.count(FileTransferOutbox.id))) == 1
        assert session.scalar(select(func.count(AuditLog.id))) == 2
        setting = session.get(FileTransferSetting, "global")
        assert setting.kill_switch_enabled and setting.state_version == 8


def test_admin_all_leases_before_shared_instance(database, monkeypatch):
    _, factory, ids = database
    second_id = UUID(int=(1 << 128) - 1)
    with factory() as session:
        lease = session.get(WorkspaceLease, ids.lease)
        second = WorkspaceLease(
            id=second_id,
            workspace_instance_id=ids.instance,
            remote_environment_id=lease.remote_environment_id,
            user_id=lease.user_id,
            status=lease.status,
            expected_end_at=lease.expected_end_at,
        )
        session.add(second)
        session.add(
            FileTransferRecord(
                transfer_id="second",
                lease_id=second_id,
                operator_id=lease.user_id,
                direction=TransferDirection.UPLOAD,
                status=TransferStatus.STARTED,
                extension="txt",
                file_name_digest="b" * 64,
                byte_count=0,
                reason_code="STARTED",
            )
        )
        session.commit()
    locks = []
    original = controller._lock_one

    def lock(session, model, row_id, check):
        locks.append((model, row_id))
        return original(session, model, row_id, check)

    monkeypatch.setattr(controller, "_lock_one", lock)
    controller._run_update(enabled=True, session_factory=factory, allow_sqlite=True)
    assert locks[:4] == [
        (WorkspaceLease, ids.lease),
        (WorkspaceLease, second_id),
        (WorkspaceInstance, ids.instance),
        (FileTransferSetting, "global"),
    ]
    assert all(model is FileTransferRecord for model, _ in locks[4:])


def test_admin_s1_ignores_identity_map(database):
    _, factory, ids = database
    with factory() as session:
        stale = session.get(FileTransferRecord, ids.record)
        before = controller._snapshot(session, lambda: None)
        session.execute(
            update(FileTransferRecord)
            .where(FileTransferRecord.id == ids.record)
            .values(status=TransferStatus.COMPLETED)
            .execution_options(synchronize_session=False)
        )
        assert stale.status == TransferStatus.STARTED
        assert before == ((ids.record, ids.lease),)
        assert controller._snapshot(session, lambda: None) == ()


def test_admin_snapshot_retry_before_writes(database, monkeypatch):
    engine, factory, _ = database
    snapshots = []
    statements = []
    sessions = []
    original = controller._snapshot

    def snapshot(session, check):
        value = original(session, check)
        snapshots.append(value)
        if len(snapshots) == 2:
            return ()
        return value

    def fresh():
        value = factory()
        sessions.append(value)
        return value

    def sql(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")):
            statements.append(len(snapshots))

    monkeypatch.setattr(controller, "_snapshot", snapshot)
    event.listen(engine, "before_cursor_execute", sql)
    try:
        result = controller._run_update(enabled=True, session_factory=fresh, allow_sqlite=True)
    finally:
        event.remove(engine, "before_cursor_execute", sql)
    assert len(sessions) == 2 and sessions[0] is not sessions[1]
    assert result.state_version == 8
    assert statements and all(value == 4 for value in statements)


@pytest.mark.parametrize("enabled", [False, True])
def test_admin_missing_singleton_fails_closed(database, enabled):
    _, factory, _ = database
    with factory() as session:
        session.delete(session.get(FileTransferSetting, "global"))
        session.commit()
    with pytest.raises(controller.AdminTransferUpdateError):
        controller._run_update(enabled=enabled, session_factory=factory, allow_sqlite=True)
    with factory() as session:
        assert session.get(FileTransferSetting, "global") is None
        assert session.scalar(select(func.count(AuditLog.id))) == 0


@pytest.mark.parametrize("state", ["missing", "operator", "disabled"])
def test_admin_actor_checked_each_attempt(database, monkeypatch, state):
    _, factory, ids = database
    with factory() as session:
        actor = session.get(User, ids.actor)
        if state == "missing":
            session.delete(actor)
        elif state == "operator":
            actor.role = UserRole.OPERATOR
        else:
            actor.status = UserStatus.DISABLED
        session.commit()
    with pytest.raises(controller.AdminTransferUpdateError):
        controller._run_update(
            enabled=True, actor_user_id=ids.actor, session_factory=factory, allow_sqlite=True
        )
    with factory() as session:
        assert session.get(FileTransferSetting, "global").state_version == 7


def test_admin_restore_skips_active_scan(database, monkeypatch):
    _, factory, _ = database

    def forbidden(*args):
        raise AssertionError("restore does not scan cancellation set")

    monkeypatch.setattr(controller, "_snapshot", forbidden)
    result = controller._run_update(enabled=False, session_factory=factory, allow_sqlite=True)
    assert result.cancelled_count == 0 and result.active_transfer_count == 1


def test_admin_capacity_sentinel():
    queries = []

    class Scan:
        def execute(self, query):
            queries.append(query)
            return SimpleNamespace(all=lambda: [(uuid4(), uuid4())] * 1001)

    with pytest.raises(controller.AdminTransferUpdateError):
        controller._snapshot(Scan(), lambda: None)
    assert queries[0]._limit_clause.value == 1001


class FakeSession:
    no_autoflush = nullcontext()

    def __init__(self, *, commit_error=None, rollback_error=False, close_error=False):
        self.commit_error = commit_error
        self.rollback_error = rollback_error
        self.close_error = close_error
        self.events = []

    def commit(self):
        self.events.append("commit")
        if self.commit_error:
            raise self.commit_error

    def rollback(self):
        self.events.append("rollback")
        if self.rollback_error:
            raise RuntimeError("rollback not acknowledged")

    def close(self):
        self.events.append("close")
        if self.close_error:
            raise RuntimeError("close failed")

    def invalidate(self):
        self.events.append("invalidate")


def driver_error(code):
    return OperationalError("sanitized", {}, Exception(code, "sanitized"))


@pytest.mark.parametrize(
    "enabled,error,expected",
    [
        (True, controller._SnapshotChanged(), 3),
        (False, controller._SnapshotChanged(), 1),
        (True, driver_error(1213), 3),
        (False, driver_error(1213), 3),
        (True, driver_error(1205), 1),
        (False, driver_error(1205), 1),
        (True, ValueError("ordinary"), 1),
    ],
)
def test_admin_error_retry_matrix(monkeypatch, enabled, error, expected):
    sessions = []

    def factory():
        assert not sessions or sessions[-1].events == ["rollback", "close"]
        value = FakeSession()
        sessions.append(value)
        return value

    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(controller, "_prepare_session", lambda *args: None)
    monkeypatch.setattr(controller, "_attempt", fail)
    with pytest.raises(controller.AdminTransferUpdateError):
        controller._run_update(enabled=enabled, session_factory=factory)
    assert len(sessions) == expected
    assert all(s.events == ["rollback", "close"] for s in sessions)


@pytest.mark.parametrize(
    "commit_error,rollback_error,close_error,success,events",
    [
        (driver_error(2013), False, False, False, ["commit", "rollback", "close"]),
        (None, False, True, True, ["commit", "close", "invalidate"]),
        (None, True, False, False, ["rollback", "invalidate"]),
        (None, False, True, False, ["rollback", "close", "invalidate"]),
    ],
)
def test_admin_commit_and_cleanup_no_replay(
    monkeypatch, caplog, commit_error, rollback_error, close_error, success, events
):
    calls = []
    value = FakeSession(
        commit_error=commit_error, rollback_error=rollback_error, close_error=close_error
    )

    def factory():
        calls.append(1)
        return value

    def body(*args, **kwargs):
        if events[0] == "rollback":
            raise controller._SnapshotChanged()
        return "copied DTO"

    monkeypatch.setattr(controller, "_prepare_session", lambda *args: None)
    monkeypatch.setattr(controller, "_attempt", body)
    if success:
        assert controller._run_update(enabled=True, session_factory=factory) == "copied DTO"
    else:
        with pytest.raises(controller.AdminTransferUpdateError):
            controller._run_update(enabled=True, session_factory=factory)
    assert len(calls) == 1 and value.events == events
    assert (
        "COMMIT_OUTCOME_UNKNOWN" in caplog.text
        if commit_error
        else "CLEANUP_UNCONFIRMED" in caplog.text
    )


def test_admin_budget_stops_new_work(monkeypatch):
    value = FakeSession()
    ticks = iter([0, 0, 9])
    monkeypatch.setattr(controller, "_prepare_session", lambda *args: None)
    monkeypatch.setattr(controller, "_attempt", lambda *args, **kwargs: "DTO")
    with pytest.raises(controller.AdminTransferUpdateError):
        controller._run_update(
            enabled=True, session_factory=lambda: value, clock=lambda: next(ticks)
        )
    assert value.events == ["rollback", "close"]


@pytest.mark.parametrize("isolation", ["READ COMMITTED", "REPEATABLE READ"])
def test_admin_rc_before_first_query(isolation):
    events = []

    class Connection:
        dialect = SimpleNamespace(name="mysql", driver="pymysql")

        def get_isolation_level(self):
            events.append("isolation")
            return isolation

        def execute(self, query):
            events.append(str(query))

    session = SimpleNamespace(connection=lambda: Connection(), new=(), dirty=(), deleted=())
    if isolation == "READ COMMITTED":
        controller._prepare_session(session, lambda: None, False)
        assert events[0] == "isolation" and len(events) == 5
        assert events[-1] == "SET SESSION max_execution_time = 1000"
    else:
        with pytest.raises(controller.AdminTransferUpdateError):
            controller._prepare_session(session, lambda: None, False)
        assert events == ["isolation"]


def test_admin_production_engine_is_independent():
    engine = controller._production_engine("mysql+pymysql://test:test@localhost/test")
    from sqlalchemy.pool import NullPool

    assert isinstance(engine.pool, NullPool)
    assert engine.dialect._on_connect_isolation_level == "READ COMMITTED"
    engine.dispose()


@pytest.mark.parametrize("count", [1000, 1001])
def test_admin_capacity_full_processing_or_no_write(database, count):
    _, factory, ids = database
    with factory() as session:
        first = session.get(FileTransferRecord, ids.record)
        for index in range(count - 1):
            session.add(
                FileTransferRecord(
                    transfer_id=f"capacity-{index}",
                    lease_id=ids.lease,
                    operator_id=first.operator_id,
                    direction=TransferDirection.UPLOAD,
                    status=TransferStatus.STARTED,
                    extension="txt",
                    file_name_digest="a" * 64,
                    byte_count=0,
                    reason_code="STARTED",
                )
            )
        session.commit()
    if count == 1001:
        with pytest.raises(controller.AdminTransferUpdateError):
            controller._run_update(enabled=True, session_factory=factory, allow_sqlite=True)
    else:
        result = controller._run_update(enabled=True, session_factory=factory, allow_sqlite=True)
        assert result.cancelled_count == 1000
    with factory() as session:
        setting = session.get(FileTransferSetting, "global")
        active = session.scalar(
            select(func.count(FileTransferRecord.id)).where(
                FileTransferRecord.status == TransferStatus.STARTED
            )
        )
        audits = session.scalar(select(func.count(AuditLog.id)))
        outbox = session.scalar(select(func.count(FileTransferOutbox.id)))
        assert (setting.state_version, active, audits, outbox) == (
            (8, 0, 1001, 1000) if count == 1000 else (7, 1001, 0, 0)
        )


def test_admin_flush_failure_rolls_back_every_write(database):
    engine, factory, ids = database

    def fail(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("UPDATE file_transfer_settings"):
            raise RuntimeError("synthetic write failure")

    event.listen(engine, "after_cursor_execute", fail)
    try:
        with pytest.raises(controller.AdminTransferUpdateError):
            controller._run_update(enabled=True, session_factory=factory, allow_sqlite=True)
    finally:
        event.remove(engine, "after_cursor_execute", fail)
    with factory() as session:
        assert session.get(FileTransferSetting, "global").state_version == 7
        assert session.get(FileTransferRecord, ids.record).status == TransferStatus.STARTED
        assert session.scalar(select(func.count(AuditLog.id))) == 0
        assert session.scalar(select(func.count(FileTransferOutbox.id))) == 0


def test_admin_rechecks_actor_after_retry(database, monkeypatch):
    _, factory, ids = database
    snapshots = 0
    attempts = 0
    original = controller._snapshot

    def snapshot(session, check):
        nonlocal snapshots
        snapshots += 1
        return () if snapshots == 2 else original(session, check)

    def fresh():
        nonlocal attempts
        attempts += 1
        if attempts == 2:
            with factory() as session:
                session.get(User, ids.actor).role = UserRole.OPERATOR
                session.commit()
        return factory()

    monkeypatch.setattr(controller, "_snapshot", snapshot)
    with pytest.raises(controller.AdminTransferUpdateError):
        controller._run_update(
            enabled=True, actor_user_id=ids.actor, session_factory=fresh, allow_sqlite=True
        )
    assert attempts == 2 and snapshots == 2
    with factory() as session:
        assert session.get(FileTransferSetting, "global").state_version == 7


def test_admin_confirmed_commit_deadlock_can_retry_after_cleanup(monkeypatch):
    sessions = []

    def factory():
        if sessions:
            assert sessions[-1].events == ["commit", "rollback", "close"]
        value = FakeSession(commit_error=driver_error(1213) if not sessions else None)
        sessions.append(value)
        return value

    monkeypatch.setattr(controller, "_prepare_session", lambda *args: None)
    monkeypatch.setattr(controller, "_attempt", lambda *args, **kwargs: "DTO")
    assert controller._run_update(enabled=False, session_factory=factory) == "DTO"
    assert len(sessions) == 2
    assert sessions[1].events == ["commit", "close"]


def test_admin_socket_and_pool_configuration(monkeypatch):
    from sqlalchemy.pool import NullPool

    calls = []

    def build(url, **kwargs):
        calls.append(kwargs)
        return "engine"

    monkeypatch.setattr(controller, "create_engine", build)
    assert controller._production_engine("mysql+pymysql://localhost/test") == "engine"
    assert calls == [
        {
            "poolclass": NullPool,
            "isolation_level": "READ COMMITTED",
            "connect_args": {"connect_timeout": 1, "read_timeout": 2, "write_timeout": 2},
            "hide_parameters": True,
        }
    ]


def test_admin_rejects_dirty_factory_before_first_sql(database):
    _, factory, _ = database
    with factory() as session:
        session.add(FileTransferSetting(id="unexpected", kill_switch_enabled=True))
        with pytest.raises(controller.AdminTransferUpdateError):
            controller._prepare_session(session, lambda: None, True)
        assert session.new
