from __future__ import annotations

import os
import threading
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event, func, select, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.db.models import (
    AuditLog,
    EnvironmentType,
    FileTransferOutbox,
    FileTransferRecord,
    FileTransferSetting,
    Hospital,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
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
from app.workspaces.file_transfer import FileTransferService

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_FE012_05B_MYSQL") != "1",
    reason="the FE-012-05B concurrency proof requires the isolated MySQL harness",
)


def _engine() -> Engine:
    database_url = get_settings().database_url.get_secret_value()
    engine = create_engine(
        database_url,
        pool_size=8,
        max_overflow=0,
        pool_pre_ping=True,
        isolation_level="READ COMMITTED",
    )
    if engine.dialect.name != "mysql":
        engine.dispose()
        pytest.skip("FE-012-05B concurrency proof requires MySQL")
    return engine


def _seed_lease(session: Session) -> tuple[uuid.UUID, uuid.UUID]:
    suffix = uuid.uuid4().hex
    user = User(
        id=uuid.uuid4(),
        name="FE012-05B operator",
        role=UserRole.OPERATOR,
        status=UserStatus.ACTIVE,
    )
    hospital = Hospital(
        id=uuid.uuid4(),
        external_hospital_id=f"fe012-05b-hospital-{suffix}",
        feishu_record_id=f"fe012-05b-record-{suffix}",
        name="FE012-05B hospital",
        source_status="ACTIVE",
    )
    environment = RemoteEnvironment(
        id=uuid.uuid4(),
        hospital_id=hospital.id,
        name=f"fe012-05b-environment-{suffix}",
        environment_type=EnvironmentType.TEST,
        workspace_policy=WorkspacePolicy.DEDICATED,
        status=RemoteEnvironmentStatus.ENABLED,
        file_upload_enabled=True,
        file_download_enabled=False,
    )
    instance = WorkspaceInstance(
        id=uuid.uuid4(),
        dedicated_environment_id=environment.id,
        proxmox_node="fe012-05b-node",
        proxmox_vm_id=40_000 + int(suffix[:4], 16),
        vm_name=f"fe012-05b-vm-{suffix}",
        status=WorkspaceInstanceStatus.AVAILABLE,
    )
    started = utcnow()
    lease = WorkspaceLease(
        id=uuid.uuid4(),
        workspace_instance_id=instance.id,
        remote_environment_id=environment.id,
        user_id=user.id,
        status=WorkspaceLeaseStatus.LEASED,
        started_at=started,
        expected_end_at=started + timedelta(hours=1),
        file_upload_enabled=True,
        file_download_enabled=False,
        transfer_directory_name="fe01205bopaquelease0000000001",
    )
    session.add_all([user, hospital, environment, instance, lease])
    session.flush()
    return lease.id, user.id


def _reset_setting(session: Session, *, enabled: bool) -> None:
    setting = session.scalar(
        select(FileTransferSetting).where(FileTransferSetting.id == "global").with_for_update()
    )
    assert setting is not None
    setting.kill_switch_enabled = enabled
    setting.state_version = int(setting.state_version) + 1
    session.commit()


def _service(session: Session, tmp_path: Path) -> FileTransferService:
    transfer_root = tmp_path / "transfer"
    transfer_root.mkdir(exist_ok=True)
    return FileTransferService(
        session,
        transfer_root=transfer_root,
        host_free_bytes=30 * 1024**3,
    )


def _thread_sql_marker(
    engine: Engine,
    marker: threading.Event,
    thread_id: int,
    *,
    table_name: str = "file_transfer_settings",
) -> None:
    """Mark the worker's actual SELECT/INSERT, not merely its intent to run."""

    from sqlalchemy import event

    def before_cursor_execute(
        _connection: object,
        _cursor: object,
        statement: str,
        _parameters: object,
        _context: object,
        _executemany: bool,
    ) -> None:
        if threading.get_ident() != thread_id:
            return
        normalized = " ".join(statement.lower().split())
        if table_name in normalized and "for update" in normalized:
            marker.set()

    event.listen(engine, "before_cursor_execute", before_cursor_execute)


def _run_admin_controller(
    engine: Engine,
    marker: threading.Event,
    *,
    table_name: str = "file_transfer_settings",
    after_lock: bool = False,
    hold: threading.Event | None = None,
):
    """Run the production admin controller through its explicit test seam."""

    from app.workspaces.file_transfer_admin import _production_engine, _run_update

    owner_thread_id = threading.get_ident()
    admin_engine = _production_engine(engine.url.render_as_string(hide_password=False))

    def observe(
        _connection: object,
        _cursor: object,
        statement: str,
        _parameters: object,
        _context: object,
        _executemany: bool,
    ) -> None:
        if threading.get_ident() != owner_thread_id:
            return
        normalized = " ".join(statement.lower().split())
        if table_name in normalized and "for update" in normalized:
            marker.set()
            if hold is not None:
                assert hold.wait(5), "admin controller lock hold was not released"

    hook = "after_cursor_execute" if after_lock else "before_cursor_execute"
    event.listen(admin_engine, hook, observe)
    try:
        return _run_update(
            enabled=True,
            actor_user_id=None,
            source_ip=None,
            session_factory=sessionmaker(admin_engine, autoflush=False, expire_on_commit=False),
        )
    finally:
        event.remove(admin_engine, hook, observe)
        admin_engine.dispose()


def test_mysql_start_and_kill_switch_commit_orders_have_no_active_escape(tmp_path: Path) -> None:
    """Both database commit orders leave no STARTED row after global disable."""

    engine = _engine()
    try:
        with Session(engine) as setup:
            setup.execute(text("SET SESSION innodb_lock_wait_timeout = 15"))
            setting = setup.scalar(
                select(FileTransferSetting).where(FileTransferSetting.id == "global")
            )
            assert setting is not None
            setup.execute(
                update(FileTransferRecord)
                .where(FileTransferRecord.status == TransferStatus.STARTED)
                .values(
                    status=TransferStatus.CANCELLED,
                    reason_code="FE01205B_TEST_RESET",
                    finished_at=utcnow(),
                )
            )
            setting.kill_switch_enabled = False
            setting.state_version = 10
            lease_id, operator_id = _seed_lease(setup)
            setup.commit()

        # The production controller obtains the global row first.  Keep its
        # lock held after the actual FOR UPDATE returned so START must block on
        # that same row and, after the controller commits, reject admission.
        admin_lock_seen = threading.Event()
        release_admin = threading.Event()
        admin_result: list[object] = []
        admin_error: list[str] = []

        def run_admin_first() -> None:
            try:
                admin_result.append(
                    _run_admin_controller(
                        engine,
                        admin_lock_seen,
                        after_lock=True,
                        hold=release_admin,
                    )
                )
            except Exception as error:  # pragma: no cover - failure is asserted below
                admin_error.append(str(error))

        admin_thread = threading.Thread(target=run_admin_first)
        admin_thread.start()
        assert admin_lock_seen.wait(5), "admin did not acquire the setting FOR UPDATE lock"
        worker_lock_seen = threading.Event()
        worker_ready = threading.Event()
        worker_done = threading.Event()
        worker_result: list[str] = []

        def start_after_admin_lock() -> None:
            _thread_sql_marker(engine, worker_lock_seen, threading.get_ident())
            worker_ready.set()
            with Session(engine) as worker:
                try:
                    lease = worker.get(WorkspaceLease, lease_id)
                    assert lease is not None
                    _service(worker, tmp_path).start(
                        lease=lease,
                        operator_id=operator_id,
                        transfer_id=f"fe012-05b-admin-first-{uuid.uuid4().hex}",
                        direction=TransferDirection.UPLOAD,
                        file_name_digest="a" * 64,
                        extension="txt",
                    )
                    worker_result.append("STARTED")
                except ValueError as error:
                    worker_result.append(str(error))
                    worker.rollback()
                finally:
                    worker_done.set()

        worker_thread = threading.Thread(target=start_after_admin_lock)
        worker_thread.start()
        assert worker_ready.wait(5)
        assert worker_lock_seen.wait(5), "START did not attempt the global FOR UPDATE lock"
        assert not worker_done.wait(0.3)
        release_admin.set()
        admin_thread.join(timeout=15)
        assert worker_done.wait(15)
        worker_thread.join(timeout=1)
        assert not admin_thread.is_alive()
        assert admin_error == []
        assert len(admin_result) == 1
        assert admin_result[0].cancelled_count == 0
        assert worker_result == ["GLOBAL_TRANSFER_DISABLED"]
        with Session(engine) as verify:
            assert (
                verify.scalar(
                    select(func.count(FileTransferRecord.id)).where(
                        FileTransferRecord.status == TransferStatus.STARTED
                    )
                )
                == 0
            )
            _reset_setting(verify, enabled=False)
            lease_id, operator_id = _seed_lease(verify)
            verify.commit()

        # START obtains the global row and inserts its durable record first.
        # The administrator then waits on the same row; after START commits,
        # the administrator must observe and cancel that record in one txn.
        start_inserted = threading.Event()
        start_setting_seen = threading.Event()
        release_start = threading.Event()
        start_error: list[str] = []
        start_thread_id: list[int] = []
        start_transfer_id = f"fe012-05b-start-first-{uuid.uuid4().hex}"

        def start_first() -> None:
            start_thread_id.append(threading.get_ident())
            _thread_sql_marker(
                engine,
                start_setting_seen,
                start_thread_id[0],
                table_name="file_transfer_settings",
            )
            with Session(engine) as worker:
                try:
                    lease = worker.get(WorkspaceLease, lease_id)
                    assert lease is not None
                    _service(worker, tmp_path).start(
                        lease=lease,
                        operator_id=operator_id,
                        transfer_id=start_transfer_id,
                        direction=TransferDirection.UPLOAD,
                        file_name_digest="b" * 64,
                        extension="txt",
                    )
                    assert start_setting_seen.wait(5), "START did not reach the setting lock"
                    start_inserted.set()
                    assert release_start.wait(15)
                    worker.commit()
                except Exception as error:  # pragma: no cover - failure is asserted below
                    start_error.append(str(error))
                    worker.rollback()

        start_thread = threading.Thread(target=start_first)
        start_thread.start()
        assert start_inserted.wait(15)

        admin_lock_seen = threading.Event()
        admin_result: list[object] = []
        admin_error: list[str] = []

        def kill_after_start() -> None:
            try:
                # S0 must omit the uncommitted START; the marker proves the
                # controller then reached the real setting lock attempt.
                admin_result.append(_run_admin_controller(engine, admin_lock_seen))
            except Exception as error:  # pragma: no cover - failure is asserted below
                admin_error.append(str(error))

        admin_thread = threading.Thread(target=kill_after_start)
        admin_thread.start()
        assert admin_lock_seen.wait(5), "kill switch did not attempt the setting FOR UPDATE lock"
        release_start.set()
        start_thread.join(timeout=20)
        admin_thread.join(timeout=20)
        assert not start_thread.is_alive() and not admin_thread.is_alive()
        assert start_error == []
        assert admin_error == []
        assert len(admin_result) == 1
        assert admin_result[0].cancelled_count == 1
        with Session(engine) as verify:
            assert (
                verify.scalar(
                    select(func.count(FileTransferRecord.id)).where(
                        FileTransferRecord.status == TransferStatus.STARTED
                    )
                )
                == 0
            )
            assert (
                verify.scalar(
                    select(FileTransferRecord.status).where(
                        FileTransferRecord.transfer_id == start_transfer_id
                    )
                )
                == TransferStatus.CANCELLED
            )
            record_id = verify.scalar(
                select(FileTransferRecord.id).where(
                    FileTransferRecord.transfer_id == start_transfer_id
                )
            )
            assert (
                verify.scalar(
                    select(func.count(FileTransferOutbox.id)).where(
                        FileTransferOutbox.transfer_id == record_id,
                        FileTransferOutbox.event_kind == "CANCELLED",
                    )
                )
                == 1
            )
            assert (
                verify.scalar(
                    select(func.count(AuditLog.id)).where(
                        AuditLog.object_id == record_id,
                        AuditLog.action == "FILE_TRANSFER_CANCELLED",
                    )
                )
                == 1
            )
    finally:
        engine.dispose()
