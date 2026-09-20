"""Owned, bounded transactions for the administrator transfer fence.

Only this controller owns retries/commit. Protocol and lease lifecycle services
retain their caller-owned transactions. The deadline is best effort, not a
wall-clock guarantee about a server or a broken network connection.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from typing import TypeVar
from uuid import UUID

from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.engine import Connection, Engine, make_url
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.db.models import (
    AuditLog,
    FileTransferRecord,
    FileTransferSetting,
    TransferStatus,
    User,
    UserRole,
    UserStatus,
    WorkspaceInstance,
    WorkspaceLease,
    utcnow,
)
from app.workspaces.file_transfer import (
    GLOBAL_SETTING_ID,
    MAX_TRANSFER_STATE_VERSION,
    FileTransferService,
    is_mysql_deadlock,
)

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 3
CAPACITY = 1000
TOTAL_SECONDS = 10.0
CLEANUP_SECONDS = 2.0
_LockedRow = TypeVar(
    "_LockedRow", WorkspaceLease, WorkspaceInstance, FileTransferSetting, FileTransferRecord
)


@dataclass(frozen=True)
class AdminTransferUpdateResult:
    kill_switch_enabled: bool
    state_version: int
    updated_by: UUID | None
    updated_by_name: str
    updated_at: datetime
    active_transfer_count: int
    cancelled_count: int


class AdminTransferUpdateError(RuntimeError):
    """Generic boundary error: never propagate SQL, credentials or driver text."""


class _SnapshotChanged(Exception):
    pass


def _production_engine(database_url: str) -> Engine:
    if make_url(database_url).drivername != "mysql+pymysql":
        raise ValueError("ADMIN_TRANSFER_DATABASE_UNSUPPORTED")
    return create_engine(
        database_url,
        poolclass=NullPool,
        isolation_level="READ COMMITTED",
        connect_args={"connect_timeout": 1, "read_timeout": 2, "write_timeout": 2},
        hide_parameters=True,
    )


def update_transfer_kill_switch(
    *, enabled: bool, actor_user_id: UUID | None = None, source_ip: str | None = None
) -> AdminTransferUpdateResult:
    started = time.monotonic()
    engine = _production_engine(get_settings().database_url.get_secret_value())
    try:
        return _run_update(
            enabled=enabled,
            actor_user_id=actor_user_id,
            source_ip=source_ip,
            session_factory=sessionmaker(engine, autoflush=False, expire_on_commit=False),
            deadline=started + TOTAL_SECONDS,
        )
    finally:
        # NullPool has no retained connection. Disposal must never cause replay
        # after a commit acknowledgement.
        try:
            engine.dispose()
        except Exception:
            logger.error("ADMIN_TRANSFER_CLEANUP_UNCONFIRMED")


def _check_budget(clock: Callable[[], float], deadline: float) -> None:
    if deadline - clock() <= CLEANUP_SECONDS:
        raise AdminTransferUpdateError("ADMIN_TRANSFER_BUDGET_EXHAUSTED")


def _prepare_session(session: Session, check: Callable[[], None], allow_sqlite: bool) -> None:
    session.autoflush = False
    if session.new or session.dirty or session.deleted:
        raise AdminTransferUpdateError("ADMIN_TRANSFER_PREWRITE_STATE_INVALID")
    check()
    connection = session.connection()
    if isinstance(connection, Connection):
        # Also cover every statement emitted inside a multi-row ORM flush.
        # This listener belongs only to this attempt's Connection object.
        def before_sql(*_args: object) -> None:
            check()

        event.listen(connection, "before_cursor_execute", before_sql)
    if connection.dialect.name == "sqlite" and allow_sqlite:
        return
    if connection.dialect.name != "mysql" or connection.dialect.driver != "pymysql":
        raise AdminTransferUpdateError("ADMIN_TRANSFER_DATABASE_UNSUPPORTED")
    check()
    # Isolation is installed by the independent engine before the transaction.
    # Do not silently repair a factory bound to a shared/RR connection.
    if connection.get_isolation_level().upper().replace("-", " ") != "READ COMMITTED":
        raise AdminTransferUpdateError("ADMIN_TRANSFER_ISOLATION_UNAVAILABLE")
    for statement in (
        "SET SESSION time_zone = '+00:00'",
        "SET SESSION innodb_lock_wait_timeout = 1",
        "SET SESSION lock_wait_timeout = 1",
        "SET SESSION max_execution_time = 1000",
    ):
        check()
        connection.execute(text(statement))


def _snapshot(session: Session, check: Callable[[], None]) -> tuple[tuple[UUID, UUID], ...]:
    check()
    rows = session.execute(
        select(FileTransferRecord.id, FileTransferRecord.lease_id)
        .where(FileTransferRecord.status == TransferStatus.STARTED)
        .order_by(FileTransferRecord.id)
        .limit(CAPACITY + 1)
    ).all()
    if len(rows) > CAPACITY:
        raise AdminTransferUpdateError("ADMIN_TRANSFER_CAPACITY_EXCEEDED")
    return tuple((row[0], row[1]) for row in rows)


def _lock_one(
    session: Session, model: type[_LockedRow], row_id: UUID | str, check: Callable[[], None]
) -> _LockedRow | None:
    check()
    return session.scalar(
        select(model)
        .where(model.id == row_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def _attempt(
    session: Session,
    *,
    enabled: bool,
    actor_user_id: UUID | None,
    source_ip: str | None,
    check: Callable[[], None],
) -> AdminTransferUpdateResult:
    actor_name = "系统"
    if actor_user_id is not None:
        check()
        actor = session.execute(
            select(User.name, User.role, User.status).where(User.id == actor_user_id)
        ).one_or_none()
        if actor is None or actor.role != UserRole.ADMIN or actor.status != UserStatus.ACTIVE:
            raise AdminTransferUpdateError("ADMIN_TRANSFER_ACTOR_UNAVAILABLE")
        actor_name = actor.name if actor.name.strip() else "未知"

    original = _snapshot(session, check) if enabled else ()
    lease_ids = sorted({lease_id for _, lease_id in original}, key=lambda value: value.bytes)
    mapping: dict[UUID, UUID] = {}
    if lease_ids:
        check()
        mapping = {
            row[0]: row[1]
            for row in session.execute(
                select(WorkspaceLease.id, WorkspaceLease.workspace_instance_id)
                .where(WorkspaceLease.id.in_(lease_ids))
                .limit(CAPACITY + 1)
            ).all()
        }
        if len(mapping) != len(lease_ids):
            raise _SnapshotChanged()
    # Complete L set before any I lock (including leases sharing an instance).
    for lease_id in lease_ids:
        lease = _lock_one(session, WorkspaceLease, lease_id, check)
        if lease is None or lease.workspace_instance_id != mapping[lease_id]:
            raise _SnapshotChanged()
    for instance_id in sorted(set(mapping.values()), key=lambda value: value.bytes):
        if _lock_one(session, WorkspaceInstance, instance_id, check) is None:
            raise _SnapshotChanged()

    setting = _lock_one(session, FileTransferSetting, GLOBAL_SETTING_ID, check)
    if setting is None or not 0 <= setting.state_version < MAX_TRANSFER_STATE_VERSION:
        raise AdminTransferUpdateError("ADMIN_TRANSFER_STATE_UNAVAILABLE")
    if enabled and _snapshot(session, check) != original:
        # S1 is a fresh RC scalar query. Never lock an unknown child/parent
        # while holding S; the next attempt discovers an entirely new set.
        raise _SnapshotChanged()
    records: list[FileTransferRecord] = []
    for record_id, lease_id in sorted(original, key=lambda pair: pair[0].bytes):
        record = _lock_one(session, FileTransferRecord, record_id, check)
        if record is None or record.status != TransferStatus.STARTED or record.lease_id != lease_id:
            raise _SnapshotChanged()
        records.append(record)
    if session.new or session.dirty or session.deleted:
        raise AdminTransferUpdateError("ADMIN_TRANSFER_PREWRITE_STATE_INVALID")

    check()
    setting.kill_switch_enabled = bool(enabled)
    setting.state_version += 1
    setting.updated_by = actor_user_id
    setting.updated_at = utcnow()
    service = FileTransferService(session, transfer_root=None)
    cancelled = service._cancel_already_locked(records)
    session.add(
        AuditLog(
            actor_user_id=actor_user_id,
            action="FILE_TRANSFER_KILL_SWITCH_UPDATED",
            object_type="FILE_TRANSFER_SETTING",
            object_id=None,
            result="SUCCESS",
            source_ip=source_ip,
            change_summary={"kill_switch_enabled": bool(enabled), "cancelled_count": cancelled},
        )
    )
    check()
    session.flush()
    active = 0
    if not enabled:
        check()
        active = int(
            session.scalar(
                select(func.count(FileTransferRecord.id)).where(
                    FileTransferRecord.status == TransferStatus.STARTED
                )
            )
            or 0
        )
    return AdminTransferUpdateResult(
        bool(enabled),
        int(setting.state_version),
        actor_user_id,
        actor_name,
        setting.updated_at,
        active,
        cancelled,
    )


def _cleanup(session: Session, *, rollback: bool) -> bool:
    try:
        if rollback:
            session.rollback()
        session.close()
        return True
    except Exception:
        logger.error("ADMIN_TRANSFER_CLEANUP_UNCONFIRMED")
        with suppress(Exception):
            session.invalidate()
        return False


def _run_update(
    *,
    enabled: bool,
    actor_user_id: UUID | None = None,
    source_ip: str | None = None,
    session_factory: Callable[[], Session],
    clock: Callable[[], float] = time.monotonic,
    allow_sqlite: bool = False,
    deadline: float | None = None,
) -> AdminTransferUpdateResult:
    """Internal factory seam for isolated tests; callers never supply a Session."""
    end = clock() + TOTAL_SECONDS if deadline is None else deadline

    def check() -> None:
        _check_budget(clock, end)

    for attempt_number in range(MAX_ATTEMPTS):
        check()
        session = session_factory()
        commit_in_flight = False
        try:
            _prepare_session(session, check, allow_sqlite)
            with session.no_autoflush:
                result = _attempt(
                    session,
                    enabled=enabled,
                    actor_user_id=actor_user_id,
                    source_ip=source_ip,
                    check=check,
                )
            check()
            commit_in_flight = True
            session.commit()
        except Exception as error:
            deadlock = is_mysql_deadlock(error)
            unknown_commit = commit_in_flight and not deadlock
            if unknown_commit:
                logger.error("ADMIN_TRANSFER_COMMIT_OUTCOME_UNKNOWN")
            clean = _cleanup(session, rollback=True)
            retryable = deadlock or (enabled and isinstance(error, _SnapshotChanged))
            if clean and not unknown_commit and retryable and attempt_number + 1 < MAX_ATTEMPTS:
                continue
            raise AdminTransferUpdateError("file-transfer kill-switch operation failed") from None
        else:
            # DTO was copied before COMMIT. Even a close failure after ACK
            # cannot change that success or trigger another business attempt.
            _cleanup(session, rollback=False)
            return result
    raise AssertionError("unreachable")
