from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session

import app.workspaces.file_transfer as file_transfer_module
from app.core.config import Settings
from app.db.base import Base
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
)
from app.tasks.file_transfer import (
    DEAD_LETTER,
    DELIVERED,
    RETRYABLE,
    drain_file_transfer_outbox,
    run_file_transfer_outbox_once,
)
from app.workspaces.file_transfer import (
    FileTransferService,
    derive_policy_label,
    lease_directory_path,
    new_lease_directory_name,
    prepare_lease_directory,
    validate_transfer_path,
)


@pytest.fixture
def session() -> Session:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as value:
        yield value
    Base.metadata.drop_all(engine)
    engine.dispose()


def _lease(session: Session, *, upload: bool = True, download: bool = False) -> WorkspaceLease:
    user = User(id=uuid.uuid4(), name="operator", role=UserRole.OPERATOR, status=UserStatus.ACTIVE)
    hospital = Hospital(
        id=uuid.uuid4(),
        external_hospital_id="hospital-external",
        feishu_record_id="record",
        name="hospital",
    )
    environment = RemoteEnvironment(
        id=uuid.uuid4(),
        hospital_id=hospital.id,
        name="environment",
        environment_type=EnvironmentType.TEST,
        workspace_policy=WorkspacePolicy.DEDICATED,
        status=RemoteEnvironmentStatus.ENABLED,
        file_upload_enabled=upload,
        file_download_enabled=download,
    )
    instance = WorkspaceInstance(
        id=uuid.uuid4(),
        dedicated_environment_id=environment.id,
        proxmox_node="test-node",
        proxmox_vm_id=uuid.uuid4().int % 2_000_000_000,
        vm_name="test-vm",
        status=WorkspaceInstanceStatus.AVAILABLE,
    )
    lease = WorkspaceLease(
        id=uuid.uuid4(),
        workspace_instance_id=instance.id,
        remote_environment_id=environment.id,
        user_id=user.id,
        status=WorkspaceLeaseStatus.LEASED,
        expected_end_at=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=1),
        file_upload_enabled=upload,
        file_download_enabled=download,
        transfer_directory_name=new_lease_directory_name(),
    )
    # The model helper is intentionally only a test convenience; the service
    # path supplies a real future expiry when acquiring a lease.
    session.add_all([user, hospital, environment, instance, lease])
    session.commit()
    return lease


def test_policy_label_is_derived_from_two_flags() -> None:
    assert derive_policy_label(False, False) == "NO_FILE"
    assert derive_policy_label(True, False) == "UPLOAD_ONLY"
    assert derive_policy_label(False, True) == "DOWNLOAD_ONLY"
    assert derive_policy_label(True, True) == "BOTH"


def test_lease_directory_name_and_path_are_opaque_and_contained(tmp_path: Path) -> None:
    root = tmp_path / "transfer"
    root.mkdir()
    name = new_lease_directory_name()
    path = lease_directory_path(root, name)
    assert path.parent == root.resolve()
    assert path.name == name
    with pytest.raises(ValueError):
        lease_directory_path(root, "../escape")


@pytest.mark.parametrize("value", ["../secret.txt", r"a\\b.txt", "CON.txt", "a\x00.txt", "/tmp/x"])
def test_transfer_path_rejects_escape_and_windows_dangerous_names(value: str) -> None:
    with pytest.raises(ValueError):
        validate_transfer_path(value, Path("/transfer/opaque-lease"))


def test_start_and_terminal_events_are_persisted_idempotently(
    session: Session, tmp_path: Path
) -> None:
    lease = _lease(session, upload=True)
    setting = FileTransferSetting(id="global", kill_switch_enabled=False)
    session.add(setting)
    session.commit()
    service = FileTransferService(
        session,
        transfer_root=tmp_path,
        volume_usage_ratio=0.10,
        host_free_bytes=30 * 1024**3,
    )
    record = service.start(
        lease=lease,
        operator_id=lease.user_id,
        transfer_id="transfer-1",
        direction=TransferDirection.UPLOAD,
        file_name="safe.txt",
        extension="txt",
    )
    assert record.status == TransferStatus.STARTED
    completed = service.terminal(
        transfer_id=record.id,
        status=TransferStatus.COMPLETED,
        byte_count=25,
        reason_code="TRANSFER_COMPLETED",
    )
    replay = service.terminal(
        transfer_id=record.id,
        status=TransferStatus.FAILED,
        byte_count=99,
        reason_code="LATE_FRAME",
    )
    assert completed.id == replay.id
    assert replay.status == TransferStatus.COMPLETED
    assert replay.byte_count == 25
    assert len(record.outbox_events) == 2


def test_terminal_retains_caller_owned_lease_setting_lock_prefix(
    session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lease = _lease(session, upload=True)
    session.add(FileTransferSetting(id="global", kill_switch_enabled=False))
    session.commit()
    service = FileTransferService(
        session,
        transfer_root=tmp_path,
        volume_usage_ratio=0.10,
        host_free_bytes=30 * 1024**3,
    )
    record = service.start(
        lease=lease,
        operator_id=lease.user_id,
        transfer_id="lock-plan-1",
        direction=TransferDirection.UPLOAD,
        extension="txt",
        file_name_digest="a" * 64,
    )
    session.commit()

    events: list[str] = []
    original_lock = file_transfer_module.lock_transfer_start_resources
    original_setting = FileTransferService._locked_setting

    def lock_resources(*args: object, **kwargs: object):
        events.append("lease")
        return original_lock(*args, **kwargs)

    def lock_setting(self: FileTransferService):
        events.append("setting")
        return original_setting(self)

    monkeypatch.setattr(file_transfer_module, "lock_transfer_start_resources", lock_resources)
    monkeypatch.setattr(FileTransferService, "_locked_setting", lock_setting)

    service.terminal(
        transfer_id=record.id,
        status=TransferStatus.CANCELLED,
        byte_count=0,
        reason_code="TEST_CANCELLED",
    )
    assert events == ["lease", "setting"]
    assert session.in_transaction()


def test_start_accepts_opaque_filename_digest_from_gateway(
    session: Session, tmp_path: Path
) -> None:
    lease = _lease(session, upload=True)
    session.add(FileTransferSetting(id="global", kill_switch_enabled=False))
    session.commit()
    service = FileTransferService(
        session,
        transfer_root=tmp_path,
        volume_usage_ratio=0.10,
        host_free_bytes=30 * 1024**3,
    )

    record = service.start(
        lease=lease,
        operator_id=lease.user_id,
        transfer_id="gateway-digest-1",
        direction=TransferDirection.UPLOAD,
        file_name_digest="a" * 64,
        extension="txt",
    )

    assert record.file_name_digest == "a" * 64


def test_transfer_id_replay_requires_same_payload_and_distinct_ids_can_reuse_stream(
    session: Session, tmp_path: Path
) -> None:
    lease = _lease(session, upload=True)
    session.add(FileTransferSetting(id="global", kill_switch_enabled=False))
    session.commit()
    service = FileTransferService(
        session,
        transfer_root=tmp_path,
        volume_usage_ratio=0.10,
        host_free_bytes=30 * 1024**3,
    )
    first_id = "11111111-1111-4111-8111-111111111111"
    second_id = "22222222-2222-4222-8222-222222222222"

    first = service.start(
        lease=lease,
        operator_id=lease.user_id,
        transfer_id=first_id,
        direction=TransferDirection.UPLOAD,
        file_name_digest="a" * 64,
        extension="txt",
    )
    replay = service.start(
        lease=lease,
        operator_id=lease.user_id,
        transfer_id=first_id,
        direction=TransferDirection.UPLOAD,
        file_name_digest="a" * 64,
        extension="txt",
    )
    assert replay.id == first.id

    with pytest.raises(ValueError, match="TRANSFER_ID_REUSED"):
        service.start(
            lease=lease,
            operator_id=lease.user_id,
            transfer_id=first_id,
            direction=TransferDirection.UPLOAD,
            file_name_digest="b" * 64,
            extension="txt",
        )

    first_completed = service.terminal_by_transfer_id(
        transfer_id=first_id,
        status=TransferStatus.COMPLETED,
        byte_count=1,
        reason_code="TRANSFER_COMPLETED",
    )
    second = service.start(
        lease=lease,
        operator_id=lease.user_id,
        transfer_id=second_id,
        direction=TransferDirection.UPLOAD,
        file_name_digest="b" * 64,
        extension="txt",
    )
    assert second.id != first.id
    assert second.transfer_id != first.transfer_id

    second_completed = service.terminal_by_transfer_id(
        transfer_id=second_id,
        status=TransferStatus.COMPLETED,
        byte_count=2,
        reason_code="TRANSFER_COMPLETED",
    )
    assert first_completed.status == TransferStatus.COMPLETED
    assert second_completed.status == TransferStatus.COMPLETED

    outbox = list(
        session.scalars(
            select(FileTransferOutbox)
            .where(FileTransferOutbox.transfer_id.in_((first.id, second.id)))
            .order_by(FileTransferOutbox.transfer_id, FileTransferOutbox.event_kind)
        ).all()
    )
    assert {(item.transfer_id, item.event_kind) for item in outbox} == {
        (first.id, "START"),
        (first.id, "COMPLETED"),
        (second.id, "START"),
        (second.id, "COMPLETED"),
    }
    assert {item.payload["transfer_id"] for item in outbox} == {first_id, second_id}

    records_by_business_id = {
        item.transfer_id: item
        for item in session.scalars(
            select(FileTransferRecord).where(
                FileTransferRecord.transfer_id.in_((first_id, second_id))
            )
        ).all()
    }
    assert set(records_by_business_id) == {first_id, second_id}

    audit_rows = list(
        session.scalars(
            select(AuditLog)
            .where(
                AuditLog.object_type == "FILE_TRANSFER",
                AuditLog.object_id.in_((first.id, second.id)),
            )
            .order_by(AuditLog.object_id, AuditLog.action)
        ).all()
    )
    assert {(item.object_id, item.action) for item in audit_rows} == {
        (first.id, "FILE_TRANSFER_START"),
        (first.id, "FILE_TRANSFER_COMPLETED"),
        (second.id, "FILE_TRANSFER_START"),
        (second.id, "FILE_TRANSFER_COMPLETED"),
    }
    assert {
        item.change_summary["transfer_id"] for item in audit_rows if item.change_summary is not None
    } == {first_id, second_id}
    for business_id in (first_id, second_id):
        record = records_by_business_id[business_id]
        assert record.status == TransferStatus.COMPLETED
        assert record.transfer_id == business_id
        record_outbox = {item.event_kind: item for item in record.outbox_events}
        assert set(record_outbox) == {"START", "COMPLETED"}
        assert {item.payload["transfer_id"] for item in record_outbox.values()} == {business_id}
        record_audit = [item for item in audit_rows if item.object_id == record.id]
        assert {item.action for item in record_audit} == {
            "FILE_TRANSFER_START",
            "FILE_TRANSFER_COMPLETED",
        }
        assert {
            item.change_summary["transfer_id"]
            for item in record_audit
            if item.change_summary is not None
        } == {business_id}


def test_direction_and_kill_switch_are_fail_closed_without_touching_rdp(
    session: Session, tmp_path: Path
) -> None:
    lease = _lease(session, upload=False, download=False)
    session.add(FileTransferSetting(id="global", kill_switch_enabled=True))
    session.commit()
    service = FileTransferService(
        session,
        transfer_root=tmp_path,
        volume_usage_ratio=0.10,
        host_free_bytes=30 * 1024**3,
    )
    with pytest.raises(ValueError, match="GLOBAL_TRANSFER_DISABLED"):
        service.start(
            lease=lease,
            operator_id=lease.user_id,
            transfer_id="blocked",
            direction=TransferDirection.UPLOAD,
            file_name="safe.txt",
            extension="txt",
        )


def test_prepare_lease_directory_is_private_and_group_writable(tmp_path: Path) -> None:
    root = tmp_path / "transfer"
    root.mkdir()
    directory = prepare_lease_directory(root, new_lease_directory_name())
    assert directory.parent == root.resolve()
    mode = directory.stat().st_mode & 0o777
    assert mode & 0o700 == 0o700
    if os.name != "nt":
        assert mode == 0o770
    download = directory / "Download"
    assert download.is_dir()
    assert not download.is_symlink()
    if os.name != "nt":
        assert download.stat().st_mode & 0o777 == 0o770
    download.rmdir()
    directory.rmdir()


def _started_transfer(session: Session, tmp_path: Path):
    lease = _lease(session, upload=True)
    session.add(FileTransferSetting(id="global", kill_switch_enabled=False))
    session.commit()
    service = FileTransferService(
        session,
        transfer_root=tmp_path,
        volume_usage_ratio=0.10,
        host_free_bytes=30 * 1024**3,
    )
    record = service.start(
        lease=lease,
        operator_id=lease.user_id,
        transfer_id=f"outbox-{uuid.uuid4().hex}",
        direction=TransferDirection.UPLOAD,
        file_name_digest="b" * 64,
        extension="txt",
    )
    event_id = record.outbox_events[0].id
    session.commit()
    return record, event_id


def test_outbox_delivery_is_bounded_and_idempotent(session: Session, tmp_path: Path) -> None:
    _record, event_id = _started_transfer(session, tmp_path)
    settings = Settings(database_url="sqlite:///ignored")
    seen: list[dict[str, object]] = []
    row = run_file_transfer_outbox_once(
        session,
        settings=settings,
        consumer=lambda payload: seen.append(dict(payload)),
    )
    assert row is not None
    assert row.__dict__.get("_last_delivery_status") == DELIVERED
    session.rollback()
    delivered = session.get(FileTransferOutbox, event_id)
    assert delivered is not None and delivered.status == DELIVERED
    assert len(seen) == 1
    session.rollback()
    assert drain_file_transfer_outbox(session, settings=settings) == 0


@pytest.mark.parametrize("stop_check", [1, 2, 3])
def test_transfer_stop_before_claim_commit_rolls_back(session, tmp_path, stop_check) -> None:
    _record, event_id = _started_transfer(session, tmp_path)
    checks = 0

    def stopping():
        nonlocal checks
        checks += 1
        return checks >= stop_check

    assert run_file_transfer_outbox_once(
        session, settings=Settings(database_url="sqlite:///ignored"), stop_requested=stopping
    ) is None
    row = session.get(FileTransferOutbox, event_id)
    assert row.status == "READY" and row.attempts == 0 and row.lease_owner is None


@pytest.mark.parametrize("during_commit", [False, True])
def test_transfer_stop_finishes_durable_claim_and_ends_drain(session, tmp_path, during_commit):
    import threading

    from sqlalchemy import event

    record, first = _started_transfer(session, tmp_path)
    other = FileTransferOutbox(
        transfer_id=record.id, event_kind="COMPLETED", payload={"event_kind": "COMPLETED"}
    )
    session.add(other)
    session.flush()
    second = other.id
    session.commit()
    stopping = threading.Event()
    seen = []

    def consumer(payload):
        seen.append(payload)
        stopping.set()

    if during_commit:
        event.listen(session, "before_commit", lambda _session: stopping.set(), once=True)
    assert drain_file_transfer_outbox(
        session, settings=Settings(database_url="sqlite:///ignored"), consumer=consumer,
        limit=20, stop_requested=stopping.is_set,
    ) == 1
    session.rollback()
    rows = [session.get(FileTransferOutbox, key) for key in (first, second)]
    assert sorted(row.status for row in rows) == ["DELIVERED", "READY"]
    assert len(seen) == 1 and all(row.lease_owner is None for row in rows)


def test_outbox_delivery_retries_then_dead_letters(session: Session, tmp_path: Path) -> None:
    _record, event_id = _started_transfer(session, tmp_path)
    settings = Settings(
        database_url="sqlite:///ignored",
        file_transfer_outbox_max_attempts=2,
        file_transfer_outbox_retry_seconds=1,
    )
    row = run_file_transfer_outbox_once(
        session,
        settings=settings,
        consumer=lambda _payload: (_ for _ in ()).throw(RuntimeError("sink")),
    )
    assert row is not None and row.__dict__.get("_last_delivery_status") == RETRYABLE
    session.rollback()
    retryable = session.get(FileTransferOutbox, event_id)
    assert retryable is not None and retryable.status == RETRYABLE
    retry_at = retryable.next_attempt_at
    session.rollback()
    row = run_file_transfer_outbox_once(
        session,
        settings=settings,
        consumer=lambda _payload: (_ for _ in ()).throw(RuntimeError("sink")),
        now=retry_at + timedelta(seconds=1),
    )
    assert row is not None and row.__dict__.get("_last_delivery_status") == DEAD_LETTER
    session.rollback()
    dead = session.get(FileTransferOutbox, event_id)
    assert dead is not None and dead.status == DEAD_LETTER and dead.attempts == 2


def test_outbox_expired_claim_is_recovered(session: Session, tmp_path: Path) -> None:
    _record, event_id = _started_transfer(session, tmp_path)
    session.execute(
        update(FileTransferOutbox)
        .where(FileTransferOutbox.id == event_id)
        .values(
            status="IN_FLIGHT",
            lease_owner="crashed-worker",
            lease_expires_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=1),
        )
    )
    session.commit()
    row = run_file_transfer_outbox_once(
        session,
        settings=Settings(database_url="sqlite:///ignored"),
        now=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    assert row is not None and row.__dict__.get("_last_delivery_status") == DELIVERED
