"""Opt-in MySQL concurrency evidence for transfer START admission.

This module owns no database and never discovers one automatically.  The
fixture is imported explicitly from ``test_fe012_20_mysql`` and requires the
same disposable-schema, MySQL 8.4, and environment gates as that asset.
"""

from __future__ import annotations

import multiprocessing
import os
import queue
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool
from test_fe012_20_mysql import mysql_factory as _mysql_factory
from test_proxmox_adapter import _snapshot

from app.core.config import ProxmoxRefreshSettings
from app.db.models import (
    AuditLog,
    EnvironmentType,
    FileTransferOutbox,
    FileTransferRecord,
    FileTransferSetting,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    Hospital,
    ProxmoxRefreshControl,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    RemoteSession,
    TransferDirection,
    TransferStatus,
    User,
    UserRole,
    UserStatus,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
    utcnow,
)
from app.tasks.proxmox_refresh_scheduler import run_refresh_tick
from app.workspaces.file_transfer import FileTransferService, new_lease_directory_name

mysql_factory = _mysql_factory

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_FE01220_MYSQL") != "1",
    reason="PENDING: dedicated MySQL 8.4 test window not enabled",
)


def _seed_transfer(
    session: Session,
    *,
    commit: bool = True,
    lease_id: UUID | None = None,
    instance_id: UUID | None = None,
    include_guacamole: bool = True,
) -> tuple[
    WorkspaceLease,
    User,
    GuacamoleLaunchIntent | None,
    RemoteSession | None,
]:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    user = User(
        id=uuid4(), name="mysql-transfer-operator", role=UserRole.OPERATOR, status=UserStatus.ACTIVE
    )
    hospital = Hospital(
        id=uuid4(),
        external_hospital_id=f"mysql-transfer-hospital-{uuid4()}",
        feishu_record_id=f"mysql-transfer-record-{uuid4()}",
        name="mysql-transfer-hospital",
    )
    environment = RemoteEnvironment(
        id=uuid4(),
        hospital_id=hospital.id,
        name=f"mysql-transfer-environment-{uuid4()}",
        environment_type=EnvironmentType.TEST,
        workspace_policy=WorkspacePolicy.DEDICATED,
        status=RemoteEnvironmentStatus.ENABLED,
        file_upload_enabled=True,
        file_download_enabled=True,
    )
    instance = WorkspaceInstance(
        id=instance_id or uuid4(),
        dedicated_environment_id=environment.id,
        proxmox_node=f"mysql-transfer-node-{uuid4()}",
        proxmox_vm_id=uuid4().int % 2_000_000_000,
        vm_name="mysql-transfer-vm",
        status=WorkspaceInstanceStatus.AVAILABLE,
    )
    lease = WorkspaceLease(
        id=lease_id or uuid4(),
        workspace_instance_id=instance.id,
        remote_environment_id=environment.id,
        user_id=user.id,
        status=WorkspaceLeaseStatus.LEASED,
        expected_end_at=now + timedelta(hours=1),
        file_upload_enabled=True,
        file_download_enabled=True,
        transfer_directory_name=new_lease_directory_name(),
    )
    intent = (
        GuacamoleLaunchIntent(
            id=uuid4(),
            lease_id=lease.id,
            idempotency_key_hash="a" * 64,
            request_fingerprint="b" * 64,
            connection_id="mysql-transfer-connection",
            launch_reference=f"mysql-transfer-launch:{uuid4()}",
            status=GuacamoleLaunchIntentStatus.CONNECTED,
            expires_at=now + timedelta(hours=1),
        )
        if include_guacamole
        else None
    )
    remote_session = (
        RemoteSession(
            id=uuid4(),
            lease_id=lease.id,
            guacamole_session_id=f"mysql-transfer-session:{uuid4()}",
            connected_at=now,
        )
        if include_guacamole
        else None
    )
    global_setting = session.get(FileTransferSetting, "global")
    assert global_setting is not None
    rows = [user, hospital, environment, instance, lease]
    if intent is not None:
        rows.append(intent)
    if remote_session is not None:
        rows.append(remote_session)
    session.add_all(rows)
    if commit:
        session.commit()
    else:
        session.flush()
    return lease, user, intent, remote_session


def _seed_background(session: Session) -> tuple[WorkspaceInstance, WorkspaceLease, User]:
    now = datetime(2026, 9, 12)
    user = User(
        id=uuid4(),
        name="mysql-background-operator",
        role=UserRole.OPERATOR,
        status=UserStatus.ACTIVE,
    )
    hospital = Hospital(
        id=uuid4(),
        external_hospital_id=f"mysql-background-hospital-{uuid4()}",
        feishu_record_id=f"mysql-background-record-{uuid4()}",
        name="mysql-background-hospital",
    )
    environment = RemoteEnvironment(
        id=uuid4(),
        hospital_id=hospital.id,
        name=f"mysql-background-environment-{uuid4()}",
        environment_type=EnvironmentType.TEST,
        workspace_policy=WorkspacePolicy.DEDICATED,
        status=RemoteEnvironmentStatus.ENABLED,
    )
    instance = WorkspaceInstance(
        id=uuid4(),
        dedicated_environment_id=environment.id,
        proxmox_node="mysql-background-node",
        proxmox_vm_id=100,
        vm_name="mysql-background-vm",
        guacamole_connection_id="mysql-background-connection",
        status=WorkspaceInstanceStatus.AVAILABLE,
        proxmox_refresh_next_attempt_at=now - timedelta(seconds=1),
    )
    lease = WorkspaceLease(
        id=uuid4(),
        workspace_instance_id=instance.id,
        remote_environment_id=environment.id,
        user_id=user.id,
        status=WorkspaceLeaseStatus.RELEASED,
        started_at=now - timedelta(hours=2),
        expected_end_at=now - timedelta(hours=1),
        released_at=now - timedelta(hours=1),
        release_generation=1,
        file_upload_enabled=True,
        transfer_directory_name=new_lease_directory_name(),
    )
    global_setting = session.get(FileTransferSetting, "global")
    assert global_setting is not None
    refresh_control = session.get(ProxmoxRefreshControl, 1)
    assert refresh_control is not None
    refresh_control.enabled = True
    session.add_all(
        [
            user,
            hospital,
            environment,
            instance,
            lease,
        ]
    )
    session.commit()
    return instance, lease, user


def _start_worker(
    raw_url: str,
    lease_id: str,
    root: str,
    gate,
    output,
    transfer_id: str,
    ready=None,
    lock_attempted=None,
    lock_acquired=None,
    lock_observation=None,
) -> None:
    engine = create_engine(raw_url, isolation_level="READ COMMITTED", pool_pre_ping=True)

    def mark_attempt(_connection, _cursor, statement, _parameters, _context, _executemany):
        if lock_attempted is not None and _lock_binding(statement, _parameters) == (
            "L",
            UUID(lease_id),
        ):
            if lock_observation is not None:
                lock_observation[0].value = _connection_id(_connection)
                lock_observation[1].value = time.monotonic()
            lock_attempted.set()

    def mark_acquired(_connection, _cursor, statement, _parameters, _context, _executemany):
        if lock_acquired is not None and _lock_binding(statement, _parameters) == (
            "L",
            UUID(lease_id),
        ):
            lock_acquired.set()

    event.listen(engine, "before_cursor_execute", mark_attempt)
    event.listen(engine, "after_cursor_execute", mark_acquired)
    try:
        with Session(engine, expire_on_commit=False) as session:
            lease = session.get(WorkspaceLease, lease_id)
            assert lease is not None
            if ready is not None:
                ready.set()
            gate.wait(20)
            service = FileTransferService(
                session,
                transfer_root=root,
                volume_usage_ratio=0.10,
                host_free_bytes=30 * 1024**3,
            )
            try:
                service.start(
                    lease=lease,
                    operator_id=lease.user_id,
                    transfer_id=transfer_id,
                    direction=TransferDirection.UPLOAD,
                    extension="txt",
                    file_name_digest="a" * 64,
                )
            except ValueError as error:
                session.rollback()
                output.put(("REJECTED", str(error)))
            else:
                session.rollback()
                output.put(("STARTED", ""))
    finally:
        engine.dispose()


def _kill_switch_worker(
    raw_url: str, lock_acquired, release_lock, output, connection_id=None
) -> None:
    from app.workspaces.file_transfer_admin import _production_engine, _run_update

    engine = _production_engine(raw_url)

    def mark_lease_lock(
        _connection: object,
        _cursor: object,
        statement: str,
        _parameters: object,
        _context: object,
        _executemany: bool,
    ) -> None:
        normalized = " ".join(statement.lower().split())
        if (
            "workspace_leases" in normalized
            and "for update" in normalized
            and not lock_acquired.is_set()
        ):
            # Only a returned locking SELECT proves ownership. Keep it
            # owned until the parent has released START's separate gate.
            if connection_id is not None:
                connection_id.value = _connection_id(_connection)
            lock_acquired.set()
            assert release_lock.wait(5), "admin held lease was not released"

    event.listen(engine, "after_cursor_execute", mark_lease_lock)
    try:
        result = _run_update(
            enabled=True,
            actor_user_id=None,
            source_ip=None,
            session_factory=sessionmaker(engine, autoflush=False, expire_on_commit=False),
        )
    except Exception as error:  # pragma: no cover - failure is asserted below
        output.put(("ERROR", type(error).__name__, str(error)))
    else:
        output.put(("CANCELLED", result.cancelled_count))
    finally:
        engine.dispose()


def _cli_kill_switch_worker(raw_url: str, ready, output) -> None:
    from sqlalchemy.engine import Engine

    from app.core.config import get_settings

    os.environ["APP_DATABASE_URL"] = raw_url
    get_settings.cache_clear()

    def mark_lock(_connection, _cursor, statement, _parameters, _context, _executemany):
        normalized = " ".join(statement.lower().split())
        if "workspace_leases" in normalized and "for update" in normalized:
            ready.set()

    event.listen(Engine, "before_cursor_execute", mark_lock)
    try:
        from app.cli import set_file_transfer_kill_switch

        output.put(("RESULT", set_file_transfer_kill_switch(True)))
    except Exception as error:  # pragma: no cover - failure is asserted below
        output.put(("ERROR", type(error).__name__, str(error)))
    finally:
        event.remove(Engine, "before_cursor_execute", mark_lock)


def _lock_binding(statement: str, parameters) -> tuple[str, UUID] | None:
    """Capture the actual DBAPI UUID bind of a single L/I locking SELECT."""
    normalized = " ".join(statement.lower().split())
    if "for update" not in normalized:
        return None
    kind = next(
        (
            kind
            for table, kind in (("workspace_leases", "L"), ("workspace_instances", "I"))
            if f"from {table}" in normalized
        ),
        None,
    )
    if kind is None:
        return None
    values = list(parameters.values()) if isinstance(parameters, dict) else list(parameters)
    assert len(values) == 1, "expected one synthetic resource UUID bind"
    value = values[0]
    resource_id = (
        UUID(bytes=value) if isinstance(value, bytes) and len(value) == 16 else UUID(str(value))
    )
    return kind, resource_id


# MySQL 8.4 manual: performance-schema-{data-lock-waits,data-locks,threads}-table.
# Join opaque lock IDs with ENGINE; never parse the server's internal lock ID.
_PENDING_WAIT_SQL = text("""
SELECT /*+ MAX_EXECUTION_TIME(100) */
    wt.PROCESSLIST_ID AS waiter, bt.PROCESSLIST_ID AS blocker,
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
  AND wt.PROCESSLIST_ID = :waiter AND bt.PROCESSLIST_ID = :blocker
  AND r.OBJECT_SCHEMA = :schema_name AND b.OBJECT_SCHEMA = :schema_name
  AND r.OBJECT_NAME = :table_name AND b.OBJECT_NAME = :table_name
  AND r.INDEX_NAME = 'PRIMARY' AND b.INDEX_NAME = 'PRIMARY'
  AND r.LOCK_TYPE = 'RECORD' AND b.LOCK_TYPE = 'RECORD'
  AND r.LOCK_STATUS = 'WAITING' AND b.LOCK_STATUS = 'GRANTED'
  AND LOWER(r.LOCK_DATA) = :lock_data AND LOWER(b.LOCK_DATA) = :lock_data
""")


def _connection_id(connection) -> int:
    # PyMySQL thread_id() reads the handshake ID; no SQL/commit/reconnect.
    return connection.connection.driver_connection.thread_id()


@contextmanager
def _wait_observer(raw_url: str):
    # Same gated disposable schema/server, separate test-only connection.
    # Prepare before contenders start; only observer timeouts are changed.
    engine = create_engine(
        raw_url,
        poolclass=NullPool,
        isolation_level="AUTOCOMMIT",
        connect_args={"read_timeout": 0.15, "write_timeout": 0.15},
    )
    try:
        with engine.connect() as connection:
            assert engine.url.database, "observer requires the gated test schema"
            yield connection
    finally:
        engine.dispose()


def _pending_wait_matches(rows, expected: dict) -> bool:
    return any(
        all(row[key] == expected[key] for key in ("waiter", "blocker", "schema_name", "table_name"))
        and row["index_name"] == "PRIMARY"
        and row["lock_type"] == "RECORD"
        and row["request_status"] == "WAITING"
        and row["blocker_status"] == "GRANTED"
        and isinstance(row["lock_data"], str)
        and row["lock_data"].lower() == expected["lock_data"]
        for row in rows
    )


def _assert_pending_wait(
    observer, *, waiter: int, blocker: int, resource: tuple[str, UUID], attempted_at: float
) -> None:
    assert waiter > 0 and blocker > 0 and waiter != blocker
    expected = {
        "waiter": waiter,
        "blocker": blocker,
        "schema_name": observer.engine.url.database,
        "table_name": {"L": "workspace_leases", "I": "workspace_instances"}[resource[0]],
        # UUIDBinary is BINARY(16). MySQL row_raw_format renders binary as 0x + hex.
        "lock_data": "0x" + resource[1].hex,
    }
    # Budget includes scheduling delay after before_cursor, not just polling.
    # 0.5s + bounded observer I/O stays below the controller's 1s lock wait.
    deadline = attempted_at + 0.5
    while time.monotonic() < deadline:
        rows = observer.execute(_PENDING_WAIT_SQL, expected).mappings().all()
        if time.monotonic() < deadline and _pending_wait_matches(rows, expected):
            return
        time.sleep(0.005)
    raise AssertionError("no exact server pending wait within 0.5s; holder must be released")


@dataclass
class _LockGate:
    resource: tuple[str, UUID]
    release: threading.Event | None = None
    connection_id: int = 0
    attempted_at: float = 0.0
    attempted: threading.Event = field(default_factory=threading.Event)
    acquired: threading.Event = field(default_factory=threading.Event)


def _assert_resource_lock_order(
    locks: list[tuple[str, UUID]], lease_ids: list[UUID], instance_ids: list[UUID]
) -> None:
    expected = [("L", value) for value in sorted(lease_ids, key=lambda value: value.bytes)]
    expected += [("I", value) for value in sorted(set(instance_ids), key=lambda value: value.bytes)]
    # Exact equality checks complete membership, class order, UUID.bytes
    # order within both classes, and exactly one lock per unique instance.
    assert locks == expected


def _assert_lifecycle_lock_order(locks: list[str]) -> None:
    lease_position = next(i for i, sql in enumerate(locks) if "workspace_leases" in sql)
    instance_position = next(i for i, sql in enumerate(locks) if "workspace_instances" in sql)
    setting_position = next(i for i, sql in enumerate(locks) if "file_transfer_settings" in sql)
    transfer_positions = [i for i, sql in enumerate(locks) if "file_transfer_records" in sql]
    assert lease_position < instance_position < setting_position
    assert transfer_positions, "C must issue transfer FOR UPDATE"
    assert all(setting_position < position for position in transfer_positions)


def _run_admin_with_hook(
    raw_url: str,
    marker: threading.Event,
    *,
    predicate: str,
    release: threading.Event | None = None,
    engine=None,
    trace: list[str] | None = None,
    lock_trace: list[list[tuple[str, UUID]]] | None = None,
    lock_gate: _LockGate | None = None,
):
    """Run the controller seam while exposing one real MySQL statement."""

    from app.workspaces.file_transfer_admin import _production_engine, _run_update

    owns_engine = engine is None
    if owns_engine:
        engine = _production_engine(raw_url)
    matched = False

    def begin(_connection):
        if trace is not None:
            trace.append("-- attempt --")
        if lock_trace is not None:
            lock_trace.append([])

    def before(_connection, _cursor, statement, parameters, _context, _executemany):
        if lock_gate is not None and _lock_binding(statement, parameters) == lock_gate.resource:
            lock_gate.connection_id = _connection_id(_connection)
            lock_gate.attempted_at = time.monotonic()
            lock_gate.attempted.set()

    def observe(
        _connection: object,
        _cursor: object,
        statement: str,
        _parameters: object,
        _context: object,
        _executemany: bool,
    ) -> None:
        nonlocal matched
        normalized = " ".join(statement.lower().split())
        if trace is not None:
            trace.append(normalized)
        resource = _lock_binding(statement, _parameters)
        if resource is not None and lock_trace is not None:
            lock_trace[-1].append(resource)
        if (
            lock_gate is not None
            and resource == lock_gate.resource
            and not lock_gate.acquired.is_set()
        ):
            lock_gate.acquired.set()
            if lock_gate.release is not None:
                assert lock_gate.release.wait(5), "held resource was not released"
        if not matched and predicate in normalized:
            matched = True
            marker.set()
            if release is not None:
                assert release.wait(5), "controller SQL hook was not released"

    event.listen(engine, "begin", begin)
    event.listen(engine, "before_cursor_execute", before)
    event.listen(engine, "after_cursor_execute", observe)
    try:
        return _run_update(
            enabled=True,
            actor_user_id=None,
            source_ip=None,
            session_factory=sessionmaker(engine, autoflush=False, expire_on_commit=False),
        )
    finally:
        event.remove(engine, "after_cursor_execute", observe)
        event.remove(engine, "before_cursor_execute", before)
        event.remove(engine, "begin", begin)
        if owns_engine:
            engine.dispose()


def _run_admin_two_phase(
    raw_url: str,
    *,
    s0_seen: threading.Event,
    release_s0: threading.Event,
    setting_seen: threading.Event,
    release_setting: threading.Event,
    trace: list[str],
    attempt_events: list[list[str]],
    attempt_sql: list[list[str]],
    session_ids: list[int],
):
    """Expose A's S0 and setting lock while retaining retry session traces."""

    from sqlalchemy.orm import Session as SqlAlchemySession

    from app.workspaces.file_transfer_admin import _production_engine, _run_update

    engine = _production_engine(raw_url)
    s0_observed = False
    setting_observed = False
    session_holds: list[SqlAlchemySession] = []
    connection_attempt: dict[int, int] = {}

    class TraceSession(SqlAlchemySession):
        def __init__(self, *args, attempt_trace: list[str], **kwargs):
            super().__init__(*args, **kwargs)
            self._attempt_trace = attempt_trace
            self._attempt_index = len(attempt_events) - 1
            self._begun = False
            session_ids.append(id(self))
            session_holds.append(self)

        def connection(self, *args, **kwargs):
            if not self._begun:
                self._begun = True
                self._attempt_trace.append("begin")
            connection = super().connection(*args, **kwargs)
            connection_attempt[id(connection)] = self._attempt_index
            return connection

        def commit(self):
            self._attempt_trace.append("commit")
            return super().commit()

        def rollback(self):
            self._attempt_trace.append("rollback")
            return super().rollback()

    def factory() -> TraceSession:
        current: list[str] = []
        attempt_events.append(current)
        attempt_sql.append([])
        return TraceSession(
            bind=engine,
            autoflush=False,
            expire_on_commit=False,
            attempt_trace=current,
        )

    def observe(
        _connection: object,
        _cursor: object,
        statement: str,
        _parameters: object,
        _context: object,
        _executemany: bool,
    ) -> None:
        nonlocal s0_observed, setting_observed
        normalized = " ".join(statement.lower().split())
        trace.append(normalized)
        attempt_index = connection_attempt.get(id(_connection))
        if attempt_index is not None:
            attempt_sql[attempt_index].append(normalized)
        if (
            not s0_observed
            and "from file_transfer_records" in normalized
            and "for update" not in normalized
        ):
            s0_observed = True
            s0_seen.set()
            assert release_s0.wait(5), "controller S0 hook was not released"
        if (
            not setting_observed
            and "file_transfer_settings" in normalized
            and "for update" in normalized
        ):
            setting_observed = True
            setting_seen.set()
            assert release_setting.wait(5), "controller setting hook was not released"

    event.listen(engine, "after_cursor_execute", observe)
    try:
        return _run_update(
            enabled=True,
            actor_user_id=None,
            source_ip=None,
            session_factory=factory,
        )
    finally:
        event.remove(engine, "after_cursor_execute", observe)
        engine.dispose()


def _run_late_lifecycle(
    raw_url: str,
    *,
    late_writer: str,
    lease_id: UUID,
    transfer_id: str,
    transfer_record_id: UUID,
    operator_id: UUID,
    admin_id: UUID,
    transfer_root: str,
    marker: threading.Event,
    trace: list[str],
):
    """Run a real late writer after it has reached the setting lock."""

    from app.workspaces import service as workspace_service
    from app.workspaces.file_transfer_admin import _production_engine
    from app.workspaces.reuse import NoopLeaseDirectoryCleaner

    engine = _production_engine(raw_url)
    seen = False

    def observe(
        _connection: object,
        _cursor: object,
        statement: str,
        _parameters: object,
        _context: object,
        _executemany: bool,
    ) -> None:
        nonlocal seen
        normalized = " ".join(statement.lower().split())
        trace.append(normalized)
        if not seen and "file_transfer_settings" in normalized and "for update" in normalized:
            seen = True
            marker.set()

    event.listen(engine, "before_cursor_execute", observe)
    try:
        with Session(engine, expire_on_commit=False) as session:
            lease = session.get(WorkspaceLease, lease_id)
            assert lease is not None
            cleaner = NoopLeaseDirectoryCleaner(
                file_transfer_enabled=False,
                directory_root=transfer_root,
                directory_name_for_lease=lambda _lease_id: lease.transfer_directory_name,
            )
            if late_writer == "start_replay":
                replay = _start_transfer(
                    session,
                    lease=lease,
                    operator_id=operator_id,
                    transfer_id=transfer_id,
                    transfer_root=transfer_root,
                )
                assert replay.id == transfer_record_id
                session.commit()
            elif late_writer == "terminal":
                terminal = FileTransferService(session, transfer_root=transfer_root).terminal(
                    transfer_id=transfer_record_id,
                    status=TransferStatus.COMPLETED,
                    byte_count=11,
                    reason_code="TRANSFER_COMPLETED",
                )
                assert terminal.status == TransferStatus.COMPLETED
                session.commit()
            elif late_writer == "release":
                released = workspace_service.release_lease(
                    session,
                    lease_id=lease_id,
                    user_id=operator_id,
                    directory_cleaner=cleaner,
                )
                if released.status == WorkspaceLeaseStatus.RELEASING:
                    released.last_activity_at = utcnow() - timedelta(minutes=5)
                    session.flush()
                    workspace_service.complete_release(
                        session,
                        lease_id,
                        actor_user_id=operator_id,
                        without_disconnect_witness=True,
                        no_session_established=True,
                        directory_cleaner=cleaner,
                    )
            elif late_writer == "force":
                workspace_service.release_lease(
                    session,
                    lease_id=lease_id,
                    user_id=admin_id,
                    force=True,
                    release_reason="mysql late force",
                    directory_cleaner=cleaner,
                )
            elif late_writer == "expiry":
                assert (
                    workspace_service.expire_due_leases(
                        session,
                        now=lease.expected_end_at + timedelta(seconds=1),
                        directory_cleaner=cleaner,
                    )
                    == 1
                )
            else:  # pragma: no cover - parametrization owns the values
                raise AssertionError(f"unsupported late writer {late_writer}")
    finally:
        event.remove(engine, "before_cursor_execute", observe)
        engine.dispose()


def _start_transfer(
    session: Session,
    *,
    lease: WorkspaceLease,
    operator_id,
    transfer_id: str,
    transfer_root: str = ".",
):
    service = FileTransferService(
        session,
        transfer_root=transfer_root,
        volume_usage_ratio=0.10,
        host_free_bytes=30 * 1024**3,
    )
    return service.start(
        lease=lease,
        operator_id=operator_id,
        transfer_id=transfer_id,
        direction=TransferDirection.UPLOAD,
        extension="txt",
        file_name_digest="a" * 64,
    )


def test_mysql_start_waits_for_lease_fence_and_rereads_release(mysql_factory) -> None:
    """A START blocked by the lease row must see the committed release state."""

    raw_url = os.environ["FE01220_MYSQL_URL"]
    with mysql_factory() as session:
        lease, _user, _intent, _remote_session = _seed_transfer(session)
        lease_id = str(lease.id)

    context = multiprocessing.get_context("spawn")
    gate = context.Barrier(2)
    output = context.Queue()
    with tempfile.TemporaryDirectory(prefix="fe01220-transfer-") as root:
        worker = context.Process(
            target=_start_worker,
            args=(raw_url, lease_id, root, gate, output, "mysql-transfer-race"),
        )
        with mysql_factory() as session:
            locked_lease = session.scalar(
                select(WorkspaceLease).where(WorkspaceLease.id == lease.id).with_for_update()
            )
            assert locked_lease is not None
            locked_lease.status = WorkspaceLeaseStatus.RELEASING
            session.flush()
            worker.start()
            gate.wait(20)
            time.sleep(0.5)
            session.commit()
        try:
            result = output.get(timeout=20)
        except queue.Empty:
            pytest.fail("transfer worker did not finish after the lease fence committed")
        finally:
            worker.join(10)
            if worker.is_alive():
                worker.kill()
                worker.join(5)
        assert worker.exitcode == 0
        assert result == ("REJECTED", "LEASE_TRANSFER_NOT_ACTIVE")

    with mysql_factory() as session:
        assert (
            session.scalar(
                select(func.count(FileTransferRecord.id)).where(
                    FileTransferRecord.lease_id == lease.id
                )
            )
            == 0
        )
        assert (
            session.scalar(
                select(func.count(FileTransferOutbox.id)).where(
                    FileTransferOutbox.transfer_id.in_(
                        select(FileTransferRecord.id).where(FileTransferRecord.lease_id == lease.id)
                    )
                )
            )
            == 0
        )
        assert (
            session.scalar(
                select(func.count(AuditLog.id)).where(AuditLog.object_type == "FILE_TRANSFER")
            )
            == 0
        )


def test_mysql_kill_switch_commit_fences_blocked_start(mysql_factory) -> None:
    """START waits on the setting lock and observes a committed kill switch."""

    raw_url = os.environ["FE01220_MYSQL_URL"]
    context = multiprocessing.get_context("spawn")
    gate = context.Barrier(2)
    output = context.Queue()
    with tempfile.TemporaryDirectory(prefix="fe01220-transfer-kill-") as root:
        with mysql_factory() as session:
            lease, _user, _intent, _remote_session = _seed_transfer(session)
            setting = session.scalar(
                select(FileTransferSetting)
                .where(FileTransferSetting.id == "global")
                .with_for_update()
            )
            assert setting is not None
            setting.kill_switch_enabled = True
            session.flush()
            worker = context.Process(
                target=_start_worker,
                args=(raw_url, str(lease.id), root, gate, output, "mysql-transfer-kill"),
            )
            worker.start()
            gate.wait(20)
            with pytest.raises(queue.Empty):
                output.get(timeout=0.3)
            assert worker.is_alive()
            session.commit()
        try:
            result = output.get(timeout=20)
        finally:
            worker.join(10)
            if worker.is_alive():
                worker.kill()
                worker.join(5)
        assert worker.exitcode == 0
        assert result == ("REJECTED", "GLOBAL_TRANSFER_DISABLED")

    with mysql_factory() as session:
        assert session.scalar(select(func.count(FileTransferRecord.id))) == 0
        assert session.scalar(select(func.count(FileTransferOutbox.id))) == 0
        assert (
            session.scalar(
                select(func.count(AuditLog.id)).where(AuditLog.object_type == "FILE_TRANSFER")
            )
            == 0
        )


def test_mysql_admin_cancel_prelocks_lease_before_start(mysql_factory) -> None:
    """Admin cancellation and START serialize through one lease-first fence."""

    raw_url = os.environ["FE01220_MYSQL_URL"]
    context = multiprocessing.get_context("spawn")
    admin_lock_acquired = context.Event()
    release_admin_lock = context.Event()
    admin_output = context.Queue()
    admin_connection_id = context.Value("q", 0)
    start_observation = (context.Value("q", 0), context.Value("d", 0))
    start_gate = context.Barrier(2)
    start_ready = context.Event()
    start_lock_attempted = context.Event()
    start_lock_acquired = context.Event()
    start_output = context.Queue()
    with (
        tempfile.TemporaryDirectory(prefix="fe01220-transfer-admin-race-") as root,
        _wait_observer(raw_url) as observer,
    ):
        with mysql_factory() as session:
            lease, user, _intent, _remote_session = _seed_transfer(session)
            service = FileTransferService(
                session,
                transfer_root=root,
                volume_usage_ratio=0.10,
                host_free_bytes=30 * 1024**3,
            )
            started = service.start(
                lease=lease,
                operator_id=user.id,
                transfer_id="mysql-transfer-admin-active",
                direction=TransferDirection.UPLOAD,
                extension="txt",
                file_name_digest="a" * 64,
            )
            session.commit()
            locked = session.scalar(
                select(WorkspaceLease).where(WorkspaceLease.id == lease.id).with_for_update()
            )
            assert locked is not None

            worker = context.Process(
                target=_start_worker,
                args=(
                    raw_url,
                    str(lease.id),
                    root,
                    start_gate,
                    start_output,
                    "mysql-transfer-admin-racing-start",
                    start_ready,
                    start_lock_attempted,
                    start_lock_acquired,
                    start_observation,
                ),
            )
            admin = None
            try:
                worker.start()
                # Finish Windows process/import startup before starting the
                # controller's 1s lock wait. START still waits at its own gate.
                assert start_ready.wait(20)
                admin = context.Process(
                    target=_kill_switch_worker,
                    args=(
                        raw_url,
                        admin_lock_acquired,
                        release_admin_lock,
                        admin_output,
                        admin_connection_id,
                    ),
                )
                admin.start()
                # First release setup; START cannot compete while its gate is
                # closed. Then wait for admin's returned SELECT and held lock.
                session.commit()
                try:
                    assert admin_lock_acquired.wait(20)
                    start_gate.wait(20)
                    assert start_lock_attempted.wait(5)
                    _assert_pending_wait(
                        observer,
                        waiter=start_observation[0].value,
                        blocker=admin_connection_id.value,
                        resource=("L", lease.id),
                        attempted_at=start_observation[1].value,
                    )
                    assert not start_lock_acquired.is_set()
                    with pytest.raises(queue.Empty):
                        start_output.get_nowait()
                finally:
                    release_admin_lock.set()
                admin_result = admin_output.get(timeout=20)
                start_result = start_output.get(timeout=20)
            finally:
                release_admin_lock.set()
                start_gate.abort()
                for process in (admin, worker):
                    if process is not None and process.pid is not None:
                        process.join(5)
                        if process.is_alive():
                            process.kill()
                            process.join(5)
        assert admin.exitcode == 0
        assert worker.exitcode == 0
        assert start_lock_acquired.is_set()
        assert admin_result == ("CANCELLED", 1)
        assert start_result == ("REJECTED", "GLOBAL_TRANSFER_DISABLED")

    with mysql_factory() as session:
        rows = list(
            session.scalars(
                select(FileTransferRecord)
                .where(FileTransferRecord.lease_id == lease.id)
                .order_by(FileTransferRecord.started_at, FileTransferRecord.id)
            )
        )
        assert [row.status for row in rows] == [TransferStatus.CANCELLED]
        assert (
            session.scalar(
                select(FileTransferSetting.kill_switch_enabled).where(
                    FileTransferSetting.id == "global"
                )
            )
            is True
        )
        assert (
            session.scalar(
                select(func.count(FileTransferOutbox.id)).where(
                    FileTransferOutbox.transfer_id == started.id
                )
            )
            == 2
        )
        assert (
            session.scalar(
                select(func.count(AuditLog.id)).where(
                    AuditLog.object_type == "FILE_TRANSFER",
                    AuditLog.object_id == started.id,
                )
            )
            == 2
        )


def test_mysql_cli_kill_switch_uses_common_lease_first_plan(mysql_factory) -> None:
    """The host CLI uses the same bounded service transaction as HTTP admin."""

    raw_url = os.environ["FE01220_MYSQL_URL"]
    context = multiprocessing.get_context("spawn")
    ready = context.Event()
    output = context.Queue()
    with mysql_factory() as session:
        lease, user, _intent, _remote_session = _seed_transfer(session)
        service = FileTransferService(
            session,
            transfer_root=".",
            volume_usage_ratio=0.10,
            host_free_bytes=30 * 1024**3,
        )
        started = service.start(
            lease=lease,
            operator_id=user.id,
            transfer_id="mysql-transfer-cli-active",
            direction=TransferDirection.UPLOAD,
            extension="txt",
            file_name_digest="a" * 64,
        )
        session.commit()
        locked = session.scalar(
            select(WorkspaceLease).where(WorkspaceLease.id == lease.id).with_for_update()
        )
        assert locked is not None
        cli = context.Process(target=_cli_kill_switch_worker, args=(raw_url, ready, output))
        cli.start()
        assert ready.wait(20)
        with pytest.raises(queue.Empty):
            output.get(timeout=0.1)
        session.commit()
    try:
        result = output.get(timeout=20)
    finally:
        cli.join(10)
        if cli.is_alive():
            cli.kill()
            cli.join(5)
    assert cli.exitcode == 0
    assert result == ("RESULT", 0)

    with mysql_factory() as session:
        row = session.scalar(select(FileTransferRecord).where(FileTransferRecord.id == started.id))
        assert row is not None and row.status == TransferStatus.CANCELLED
        assert (
            session.scalar(
                select(FileTransferSetting.kill_switch_enabled).where(
                    FileTransferSetting.id == "global"
                )
            )
            is True
        )
        assert (
            session.scalar(
                select(func.count(FileTransferOutbox.id)).where(
                    FileTransferOutbox.transfer_id == started.id
                )
            )
            == 2
        )


def test_mysql_terminal_completion_fences_replayed_start(mysql_factory) -> None:
    """A START blocked on its lease fence must see the committed terminal state."""

    raw_url = os.environ["FE01220_MYSQL_URL"]
    context = multiprocessing.get_context("spawn")
    gate = context.Barrier(2)
    output = context.Queue()
    transfer_id = "mysql-transfer-complete-race"
    with tempfile.TemporaryDirectory(prefix="fe01220-transfer-terminal-") as root:
        with mysql_factory() as session:
            lease, user, _intent, _remote_session = _seed_transfer(session)
            service = FileTransferService(
                session,
                transfer_root=root,
                volume_usage_ratio=0.10,
                host_free_bytes=30 * 1024**3,
            )
            started = service.start(
                lease=lease,
                operator_id=user.id,
                transfer_id=transfer_id,
                direction=TransferDirection.UPLOAD,
                extension="txt",
                file_name_digest="a" * 64,
            )
            session.commit()
            locked = session.scalar(
                select(WorkspaceLease).where(WorkspaceLease.id == lease.id).with_for_update()
            )
            assert locked is not None
            worker = context.Process(
                target=_start_worker,
                args=(raw_url, str(lease.id), root, gate, output, transfer_id),
            )
            worker.start()
            gate.wait(20)
            completed = service.terminal(
                transfer_id=started.id,
                status=TransferStatus.COMPLETED,
                byte_count=7,
                reason_code="TRANSFER_COMPLETED",
            )
            assert completed.status == TransferStatus.COMPLETED
            session.flush()
            with pytest.raises(queue.Empty):
                output.get(timeout=0.3)
            assert worker.is_alive()
            session.commit()
        try:
            result = output.get(timeout=20)
        finally:
            worker.join(10)
            if worker.is_alive():
                worker.kill()
                worker.join(5)
        assert worker.exitcode == 0
        assert result == ("REJECTED", "TRANSFER_ID_REUSED")

    with mysql_factory() as session:
        assert session.scalar(select(func.count(FileTransferRecord.id))) == 1
        assert session.scalar(select(func.count(FileTransferOutbox.id))) == 2
        assert (
            session.scalar(
                select(func.count(AuditLog.id)).where(AuditLog.object_type == "FILE_TRANSFER")
            )
            == 2
        )


def test_mysql_background_completion_rechecks_activity_added_by_provider(mysql_factory) -> None:
    """A second MySQL connection may acquire/start while the provider is out of lock."""

    raw_url = os.environ["FE01220_MYSQL_URL"]
    factory = mysql_factory
    observation_time = datetime(2026, 9, 12)
    with factory() as setup:
        instance, lease, operator = _seed_background(setup)

    config = ProxmoxRefreshSettings(
        database_url=raw_url,
        proxmox_background_refresh_enabled=True,
    )

    with tempfile.TemporaryDirectory(prefix="fe01220-transfer-background-") as root:

        class Provider:
            def get_vm_status(self, **kwargs: object):
                del kwargs
                # This transaction is a separate MySQL connection from the
                # scheduler session. It models an authorized acquire reaching the
                # active lease state and recording START before provider return.
                with factory() as concurrent:
                    current_lease = concurrent.scalar(
                        select(WorkspaceLease)
                        .where(WorkspaceLease.id == lease.id)
                        .with_for_update()
                    )
                    assert current_lease is not None
                    current_instance = concurrent.scalar(
                        select(WorkspaceInstance)
                        .where(WorkspaceInstance.id == current_lease.workspace_instance_id)
                        .with_for_update()
                    )
                    assert current_instance is not None
                    current_lease.status = WorkspaceLeaseStatus.LEASED
                    current_lease.started_at = datetime.now(timezone.utc).replace(tzinfo=None)
                    current_lease.expected_end_at = current_lease.started_at + timedelta(hours=1)
                    current_lease.released_at = None
                    current_lease.release_reason = None
                    current_lease.release_generation = None
                    current_lease.version += 1
                    service = FileTransferService(
                        concurrent,
                        transfer_root=root,
                        volume_usage_ratio=0.10,
                        host_free_bytes=30 * 1024**3,
                    )
                    started = service.start(
                        lease=current_lease,
                        operator_id=operator.id,
                        transfer_id="mysql-background-interleaved-start",
                        direction=TransferDirection.UPLOAD,
                        extension="txt",
                        file_name_digest="a" * 64,
                    )
                    assert started.status == TransferStatus.STARTED
                    concurrent.commit()
                return replace(
                    _snapshot(),
                    node=instance.proxmox_node,
                    vm_id=instance.proxmox_vm_id,
                    collected_at=observation_time,
                )

        with factory() as session:
            result = run_refresh_tick(
                session,
                Provider(),
                settings=config,
                clock=lambda _session: observation_time,
                monotonic=lambda: 100.0,
                sleep=lambda _seconds: None,
            )
            assert result.attempted == 1
            assert result.discarded == 1
            assert result.succeeded == 0
            assert result.failed == 0

        with factory() as session:
            current_instance = session.get(WorkspaceInstance, instance.id)
            assert current_instance is not None
            assert current_instance.status == WorkspaceInstanceStatus.AVAILABLE
            assert current_instance.proxmox_status is None
            assert current_instance.proxmox_last_synced_at is None
            assert current_instance.observation_result is None
            current_lease = session.get(WorkspaceLease, lease.id)
            assert current_lease is not None
            assert current_lease.status == WorkspaceLeaseStatus.LEASED
            transfer = session.scalar(
                select(FileTransferRecord).where(
                    FileTransferRecord.transfer_id == "mysql-background-interleaved-start"
                )
            )
            assert transfer is not None and transfer.status == TransferStatus.STARTED
            audit_rows = list(
                session.scalars(
                    select(AuditLog)
                    .where(
                        AuditLog.object_type == "WORKSPACE_INSTANCE",
                        AuditLog.object_id == instance.id,
                    )
                    .order_by(AuditLog.occurred_at, AuditLog.id)
                )
            )
            assert not any(row.action == "PROXMOX_STATUS_REFRESHED" for row in audit_rows)
            assert any(
                row.result == "DISCARDED"
                and row.change_summary is not None
                and row.change_summary.get("reason") == "ELIGIBILITY_CHANGED"
                for row in audit_rows
            )


def test_mysql_admin_s1_observes_committed_insert(mysql_factory) -> None:
    """S1 must discover a START committed after the controller's S0."""

    raw_url = os.environ["FE01220_MYSQL_URL"]
    marker = threading.Event()
    release = threading.Event()
    result: list[object] = []
    errors: list[str] = []
    trace: list[str] = []
    with tempfile.TemporaryDirectory(prefix="fe01220-transfer-s1-insert-") as root:
        with mysql_factory() as setup:
            lease, user, _intent, _remote_session = _seed_transfer(setup)
            lease_id, operator_id = lease.id, user.id

        def run_admin() -> None:
            try:
                result.append(
                    _run_admin_with_hook(
                        raw_url,
                        marker,
                        predicate="from file_transfer_records",
                        release=release,
                        trace=trace,
                    )
                )
            except Exception as error:  # pragma: no cover - failure is asserted below
                errors.append(str(error))

        admin_thread = threading.Thread(target=run_admin)
        admin_thread.start()
        assert marker.wait(10), "admin did not complete the non-locking S0"
        with mysql_factory() as writer:
            current_lease = writer.get(WorkspaceLease, lease_id)
            assert current_lease is not None
            started = _start_transfer(
                writer,
                lease=current_lease,
                operator_id=operator_id,
                transfer_id=f"mysql-transfer-s1-insert-{uuid4()}",
                transfer_root=root,
            )
            writer.commit()
            started_id = started.id
        release.set()
        admin_thread.join(20)

    assert not admin_thread.is_alive()
    assert errors == []
    assert len(result) == 1
    assert result[0].cancelled_count == 1
    assert trace.count("-- attempt --") == 2
    with mysql_factory() as verify:
        row = verify.get(FileTransferRecord, started_id)
        assert row is not None and row.status == TransferStatus.CANCELLED
        assert (
            verify.scalar(
                select(func.count(FileTransferRecord.id)).where(
                    FileTransferRecord.status == TransferStatus.STARTED
                )
            )
            == 0
        )


def test_mysql_admin_snapshot_removal(mysql_factory) -> None:
    """S1 must tolerate a terminal event committed after S0."""

    raw_url = os.environ["FE01220_MYSQL_URL"]
    marker = threading.Event()
    release = threading.Event()
    result: list[object] = []
    errors: list[str] = []
    trace: list[str] = []
    with tempfile.TemporaryDirectory(prefix="fe01220-transfer-s1-remove-") as root:
        with mysql_factory() as setup:
            lease, user, _intent, _remote_session = _seed_transfer(setup)
            started = _start_transfer(
                setup,
                lease=lease,
                operator_id=user.id,
                transfer_id=f"mysql-transfer-s1-remove-{uuid4()}",
                transfer_root=root,
            )
            setup.commit()
            transfer_id, lease_id = started.id, lease.id

        def run_admin() -> None:
            try:
                result.append(
                    _run_admin_with_hook(
                        raw_url,
                        marker,
                        predicate="from file_transfer_records",
                        release=release,
                        trace=trace,
                    )
                )
            except Exception as error:  # pragma: no cover - failure is asserted below
                errors.append(str(error))

        admin_thread = threading.Thread(target=run_admin)
        admin_thread.start()
        assert marker.wait(10), "admin did not complete the non-locking S0"
        with mysql_factory() as writer:
            current_lease = writer.get(WorkspaceLease, lease_id)
            assert current_lease is not None
            completed = FileTransferService(writer, transfer_root=root).terminal(
                transfer_id=transfer_id,
                status=TransferStatus.COMPLETED,
                byte_count=7,
                reason_code="TRANSFER_COMPLETED",
            )
            assert completed.status == TransferStatus.COMPLETED
            writer.commit()
        release.set()
        admin_thread.join(20)

    assert not admin_thread.is_alive()
    assert errors == []
    assert len(result) == 1
    assert result[0].cancelled_count == 0
    assert trace.count("-- attempt --") == 2
    with mysql_factory() as verify:
        row = verify.get(FileTransferRecord, transfer_id)
        assert row is not None and row.status == TransferStatus.COMPLETED
        assert (
            verify.scalar(
                select(func.count(FileTransferOutbox.id)).where(
                    FileTransferOutbox.transfer_id == transfer_id
                )
            )
            == 2
        )


@pytest.mark.parametrize(
    "late_writer",
    ["start_replay", "terminal", "release", "force", "expiry"],
)
def test_mysql_admin_three_transaction_late_lease(mysql_factory, late_writer: str) -> None:
    """A late lifecycle writer completes before A's S1 retry."""

    raw_url = os.environ["FE01220_MYSQL_URL"]
    a_s0_seen = threading.Event()
    release_a_s0 = threading.Event()
    a_setting_seen = threading.Event()
    release_a_setting = threading.Event()
    c_setting_seen = threading.Event()
    a_trace: list[str] = []
    c_trace: list[str] = []
    a_attempt_events: list[list[str]] = []
    a_attempt_sql: list[list[str]] = []
    a_session_ids: list[int] = []
    a_result: list[object] = []
    a_errors: list[str] = []
    c_errors: list[str] = []

    with tempfile.TemporaryDirectory(prefix="fe01220-transfer-three-tx-") as root:
        # Keep B's complete START transaction open while A proves an empty S0.
        with mysql_factory() as writer:
            lease, user, _intent, _remote_session = _seed_transfer(
                writer,
                commit=False,
                include_guacamole=False,
            )
            admin = User(
                id=uuid4(),
                name="mysql-transfer-admin",
                role=UserRole.ADMIN,
                status=UserStatus.ACTIVE,
            )
            writer.add(admin)
            business_transfer_id = f"mysql-transfer-three-{late_writer}-{uuid4()}"
            started = _start_transfer(
                writer,
                lease=lease,
                operator_id=user.id,
                transfer_id=business_transfer_id,
                transfer_root=root,
            )
            lease_id, operator_id, admin_id = lease.id, user.id, admin.id
            transfer_record_id = started.id

            def run_a() -> None:
                try:
                    a_result.append(
                        _run_admin_two_phase(
                            raw_url,
                            s0_seen=a_s0_seen,
                            release_s0=release_a_s0,
                            setting_seen=a_setting_seen,
                            release_setting=release_a_setting,
                            trace=a_trace,
                            attempt_events=a_attempt_events,
                            attempt_sql=a_attempt_sql,
                            session_ids=a_session_ids,
                        )
                    )
                except Exception as error:  # pragma: no cover - failure is asserted below
                    a_errors.append(f"{type(error).__name__}: {error}")

            admin_thread = threading.Thread(target=run_a)
            admin_thread.start()
            assert a_s0_seen.wait(5), "A did not expose the empty S0"
            writer.commit()  # B commits the new START lease after A's S0.

        release_a_s0.set()
        assert a_setting_seen.wait(5), "A did not acquire S before S1"

        def run_c() -> None:
            try:
                _run_late_lifecycle(
                    raw_url,
                    late_writer=late_writer,
                    lease_id=lease_id,
                    transfer_id=business_transfer_id,
                    transfer_record_id=transfer_record_id,
                    operator_id=operator_id,
                    admin_id=admin_id,
                    transfer_root=root,
                    marker=c_setting_seen,
                    trace=c_trace,
                )
            except Exception as error:  # pragma: no cover - failure is asserted below
                c_errors.append(f"{type(error).__name__}: {error}")

        lifecycle_thread = threading.Thread(target=run_c)
        lifecycle_thread.start()
        assert c_setting_seen.wait(5), "C did not reach the setting lock after L/I"
        # C's setting statement is now blocked by A's S.  A must roll back on
        # S1, then C completes its real lifecycle operation and A retries.
        release_a_setting.set()
        admin_thread.join(timeout=8)
        lifecycle_thread.join(timeout=8)

    assert not admin_thread.is_alive()
    assert not lifecycle_thread.is_alive()
    assert a_errors == []
    assert c_errors == []
    assert len(a_result) == 1
    assert len(a_attempt_events) >= 2
    assert len(a_attempt_sql) >= 2
    assert len(set(a_session_ids)) >= 2
    assert "rollback" in a_attempt_events[0]
    assert any("commit" in events for events in a_attempt_events[1:])

    # A's first attempt held S while C waited, but it never owned an unknown
    # lease/transfer lock from the late transaction's snapshot.
    first_attempt_sql = a_attempt_sql[0]
    first_setting = next(
        index
        for index, statement in enumerate(first_attempt_sql)
        if "file_transfer_settings" in statement and "for update" in statement
    )
    assert all(
        "workspace_leases" not in statement for statement in first_attempt_sql[:first_setting]
    )
    assert all(
        not (
            "for update" in statement
            and any(table in statement for table in ("workspace_leases", "file_transfer_records"))
        )
        for statement in first_attempt_sql[first_setting:]
    )
    assert first_setting < len(first_attempt_sql)
    assert "rollback" in a_attempt_events[0]

    c_locks = [
        statement
        for statement in c_trace
        if "for update" in statement
        and any(
            table in statement
            for table in (
                "workspace_leases",
                "workspace_instances",
                "file_transfer_settings",
                "file_transfer_records",
            )
        )
    ]
    _assert_lifecycle_lock_order(c_locks)

    expected_cancelled = 1 if late_writer == "start_replay" else 0
    assert a_result[0].cancelled_count == expected_cancelled
    with mysql_factory() as verify:
        row = verify.get(FileTransferRecord, transfer_record_id)
        assert row is not None
        assert row.status == (
            TransferStatus.COMPLETED if late_writer == "terminal" else TransferStatus.CANCELLED
        )
        assert (
            verify.scalar(
                select(func.count(FileTransferOutbox.id)).where(
                    FileTransferOutbox.transfer_id == transfer_record_id
                )
            )
            == 2
        )
        assert (
            verify.scalar(
                select(func.count(AuditLog.id)).where(
                    AuditLog.object_type == "FILE_TRANSFER",
                    AuditLog.object_id == transfer_record_id,
                )
            )
            == 2
        )
        assert (
            verify.scalar(
                select(func.count(FileTransferRecord.id)).where(
                    FileTransferRecord.status == TransferStatus.STARTED
                )
            )
            == 0
        )
        final_lease = verify.get(WorkspaceLease, lease_id)
        assert final_lease is not None
        assert (
            final_lease.status
            == {
                "start_replay": WorkspaceLeaseStatus.LEASED,
                "terminal": WorkspaceLeaseStatus.LEASED,
                "release": WorkspaceLeaseStatus.RELEASED,
                "force": WorkspaceLeaseStatus.FORCE_RELEASED,
                "expiry": WorkspaceLeaseStatus.EXPIRED,
            }[late_writer]
        )


def test_mysql_admin_shared_instance_lock_order(mysql_factory) -> None:
    """All lease locks precede the shared instance lock."""

    raw_url = os.environ["FE01220_MYSQL_URL"]
    low, high, shared = UUID(int=1), UUID(int=2), UUID(int=3)
    with tempfile.TemporaryDirectory(prefix="fe01220-transfer-shared-instance-") as root:
        with mysql_factory() as setup:
            lease, user, _intent, _remote_session = _seed_transfer(
                setup, lease_id=high, instance_id=shared
            )
            other_lease = WorkspaceLease(
                id=low,
                workspace_instance_id=lease.workspace_instance_id,
                remote_environment_id=lease.remote_environment_id,
                user_id=user.id,
                status=WorkspaceLeaseStatus.LEASED,
                expected_end_at=lease.expected_end_at,
                file_upload_enabled=True,
                file_download_enabled=True,
                transfer_directory_name=new_lease_directory_name(),
            )
            setup.add(other_lease)
            setup.flush()
            _start_transfer(
                setup,
                lease=lease,
                operator_id=user.id,
                transfer_id=f"mysql-transfer-shared-a-{uuid4()}",
                transfer_root=root,
            )
            _start_transfer(
                setup,
                lease=other_lease,
                operator_id=user.id,
                transfer_id=f"mysql-transfer-shared-b-{uuid4()}",
                transfer_root=root,
            )
            setup.commit()

        trace: list[str] = []
        bound_locks: list[list[tuple[str, UUID]]] = []
        waiting = _LockGate(("I", shared))
        with (
            _wait_observer(raw_url) as observer,
            mysql_factory() as holder,
            ThreadPoolExecutor(max_workers=1) as pool,
        ):
            holder_connection = holder.connection()
            holder_connection_id = _connection_id(holder_connection)
            held = threading.Event()

            def mark_held(_conn, _cursor, statement, parameters, _context, _many):
                if _lock_binding(statement, parameters) == ("I", shared):
                    held.set()

            event.listen(holder_connection, "after_cursor_execute", mark_held)
            try:
                locked = holder.scalar(
                    select(WorkspaceInstance)
                    .where(WorkspaceInstance.id == shared)
                    .with_for_update()
                )
                assert locked is not None and locked.id == shared and held.is_set()
            finally:
                event.remove(holder_connection, "after_cursor_execute", mark_held)
            future = pool.submit(
                _run_admin_with_hook,
                raw_url,
                threading.Event(),
                predicate="__never__",
                trace=trace,
                lock_trace=bound_locks,
                lock_gate=waiting,
            )
            try:
                assert waiting.attempted.wait(5)
                _assert_pending_wait(
                    observer,
                    waiter=waiting.connection_id,
                    blocker=holder_connection_id,
                    resource=waiting.resource,
                    attempted_at=waiting.attempted_at,
                )
                assert not waiting.acquired.is_set()
                assert not future.done()
            finally:
                holder.rollback()
            result = future.result(timeout=8)
        assert waiting.acquired.is_set()
        assert result.cancelled_count == 2
        assert len(bound_locks) == 1
        _assert_resource_lock_order(bound_locks[0], [high, low], [shared, shared])


def test_mysql_two_admin_crossed_instances(mysql_factory) -> None:
    """Concurrent administrators use one stable L-then-I order."""

    raw_url = os.environ["FE01220_MYSQL_URL"]
    with (
        tempfile.TemporaryDirectory(prefix="fe01220-transfer-crossed-admin-") as root,
        mysql_factory() as setup,
    ):
        low = UUID(int=1)
        high = UUID(int=2)
        # Insert high L first and map it to low I: both class order and
        # insertion order are intentionally different from UUID.bytes order.
        first_lease, first_user, *_ = _seed_transfer(setup, lease_id=high, instance_id=low)
        second_lease, second_user, *_ = _seed_transfer(setup, lease_id=low, instance_id=high)
        assert first_lease.id.bytes > second_lease.id.bytes
        assert first_lease.workspace_instance_id.bytes < second_lease.workspace_instance_id.bytes
        _start_transfer(
            setup,
            lease=first_lease,
            operator_id=first_user.id,
            transfer_id=f"mysql-transfer-crossed-a-{uuid4()}",
            transfer_root=root,
        )
        _start_transfer(
            setup,
            lease=second_lease,
            operator_id=second_user.id,
            transfer_id=f"mysql-transfer-crossed-b-{uuid4()}",
            transfer_root=root,
        )
        setup.commit()

    traces: list[list[str]] = [[], []]
    bound_locks: list[list[list[tuple[str, UUID]]]] = [[], []]
    holder = _LockGate(("L", low), release=threading.Event())
    waiter = _LockGate(("L", low))

    def run_one(index: int):
        return _run_admin_with_hook(
            raw_url,
            threading.Event(),
            predicate="__never__",
            trace=traces[index],
            lock_trace=bound_locks[index],
            lock_gate=holder if index == 0 else waiter,
        )

    with _wait_observer(raw_url) as observer, ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(run_one, 0)
        try:
            assert holder.acquired.wait(5), "first admin must own low L before second starts"
            second = pool.submit(run_one, 1)
            assert waiter.attempted.wait(5)
            _assert_pending_wait(
                observer,
                waiter=waiter.connection_id,
                blocker=holder.connection_id,
                resource=waiter.resource,
                attempted_at=waiter.attempted_at,
            )
            assert not waiter.acquired.is_set()
            assert not second.done()
        finally:
            holder.release.set()
        results = [first.result(timeout=8), second.result(timeout=8)]
    assert waiter.acquired.is_set()
    assert sum(item.cancelled_count for item in results) == 2
    for attempts in bound_locks:
        assert attempts
        _assert_resource_lock_order(attempts[0], [high, low], [high, low])
        # Second admin's S1 mismatch may retry with an empty set; any other
        # nonempty attempt still has to obey the complete UUID lock plan.
        for locks in attempts[1:]:
            if locks:
                _assert_resource_lock_order(locks, [high, low], [high, low])
    with mysql_factory() as verify:
        assert (
            verify.scalar(
                select(func.count(FileTransferRecord.id)).where(
                    FileTransferRecord.status == TransferStatus.STARTED
                )
            )
            == 0
        )
        setting = verify.get(FileTransferSetting, "global")
        assert setting is not None and setting.kill_switch_enabled is True
        assert setting.state_version == 2


def test_mysql_admin_atomic_outbox_audit(mysql_factory) -> None:
    """Rollback before COMMIT leaves no partial cancel, then success is atomic."""

    raw_url = os.environ["FE01220_MYSQL_URL"]
    with tempfile.TemporaryDirectory(prefix="fe01220-transfer-atomic-") as root:
        with mysql_factory() as setup:
            lease, user, _intent, _remote_session = _seed_transfer(setup)
            original_setting = setup.get(FileTransferSetting, "global")
            assert original_setting is not None
            # Make actor/time differ from the attempted system update so
            # rollback assertions cannot pass because both values were null.
            original_setting.updated_by = user.id
            original_setting.updated_at = datetime(2020, 1, 1)
            setup.commit()
            started = _start_transfer(
                setup,
                lease=lease,
                operator_id=user.id,
                transfer_id=f"mysql-transfer-atomic-{uuid4()}",
                transfer_root=root,
            )
            setup.commit()
            before_setting = setup.get(FileTransferSetting, "global")
            assert before_setting is not None
            before_version = before_setting.state_version
            before_enabled = before_setting.kill_switch_enabled
            before_updated_by = before_setting.updated_by
            before_updated_at = before_setting.updated_at
            transfer_id = started.id

        from app.workspaces.file_transfer_admin import AdminTransferUpdateError, _production_engine

        rollback_seen = threading.Event()
        commit_called = threading.Event()
        injected_engine = _production_engine(raw_url)

        class InjectedFlushSession(Session):
            def flush(self, *args, **kwargs):
                super().flush(*args, **kwargs)
                raise RuntimeError("FE01220 injected pre-commit failure")

            def rollback(self, *args, **kwargs):
                rollback_seen.set()
                return super().rollback(*args, **kwargs)

            def commit(self, *args, **kwargs):
                commit_called.set()
                return super().commit(*args, **kwargs)

        try:
            with pytest.raises(AdminTransferUpdateError):
                from app.workspaces.file_transfer_admin import _run_update

                _run_update(
                    enabled=True,
                    session_factory=sessionmaker(
                        injected_engine,
                        class_=InjectedFlushSession,
                        autoflush=False,
                        expire_on_commit=False,
                    ),
                )
        finally:
            injected_engine.dispose()

        assert rollback_seen.is_set()
        assert not commit_called.is_set()
        with mysql_factory() as rolled_back:
            rolled_setting = rolled_back.get(FileTransferSetting, "global")
            assert rolled_setting is not None
            assert rolled_setting.state_version == before_version
            assert rolled_setting.kill_switch_enabled == before_enabled
            assert rolled_setting.updated_by == before_updated_by
            assert rolled_setting.updated_at == before_updated_at
            rolled_row = rolled_back.get(FileTransferRecord, transfer_id)
            assert rolled_row is not None and rolled_row.status == TransferStatus.STARTED
            assert (
                rolled_back.scalar(
                    select(func.count(FileTransferOutbox.id)).where(
                        FileTransferOutbox.transfer_id == transfer_id
                    )
                )
                == 1
            )
            assert (
                rolled_back.scalar(
                    select(func.count(AuditLog.id)).where(
                        AuditLog.object_type == "FILE_TRANSFER", AuditLog.object_id == transfer_id
                    )
                )
                == 1
            )
            assert (
                rolled_back.scalar(
                    select(func.count(AuditLog.id)).where(
                        AuditLog.action == "FILE_TRANSFER_KILL_SWITCH_UPDATED"
                    )
                )
                == 0
            )

        result = _run_admin_with_hook(raw_url, threading.Event(), predicate="__never__")

    assert result.cancelled_count == 1
    with mysql_factory() as verify:
        setting = verify.get(FileTransferSetting, "global")
        assert setting is not None
        assert setting.kill_switch_enabled is True
        assert setting.state_version == before_version + 1
        row = verify.get(FileTransferRecord, transfer_id)
        assert row is not None and row.status == TransferStatus.CANCELLED
        assert (
            verify.scalar(
                select(func.count(FileTransferOutbox.id)).where(
                    FileTransferOutbox.transfer_id == transfer_id
                )
            )
            == 2
        )
        assert (
            verify.scalar(
                select(func.count(AuditLog.id)).where(
                    AuditLog.object_type == "FILE_TRANSFER",
                    AuditLog.object_id == transfer_id,
                )
            )
            == 2
        )
        assert (
            verify.scalar(
                select(func.count(AuditLog.id)).where(
                    AuditLog.object_type == "FILE_TRANSFER_SETTING",
                    AuditLog.action == "FILE_TRANSFER_KILL_SWITCH_UPDATED",
                )
            )
            == 1
        )
