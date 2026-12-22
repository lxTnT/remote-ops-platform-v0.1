from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import Response
from sqlalchemy import create_engine, func, select, update
from sqlalchemy.orm import Session
from test_proxmox_adapter import _seed, _snapshot
from test_proxmox_adapter import proxmox_db as _proxmox_db

from app.api import file_transfers
from app.api.errors import AppError
from app.core.config import ProxmoxRefreshSettings, get_settings
from app.db.base import Base
from app.db.models import (
    AuditLog,
    AuthSession,
    EnvironmentType,
    FileTransferOutbox,
    FileTransferRecord,
    FileTransferSetting,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    Hospital,
    HospitalAccessGrant,
    ProxmoxRefreshControl,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    RemoteSession,
    TransferDirection,
    TransferStatus,
    User,
    UserRole,
    UserStatus,
    WorkspaceCollaboration,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
)
from app.tasks.proxmox_refresh_scheduler import run_refresh_tick
from app.workspaces.file_transfer import (
    FileTransferService,
    lock_transfer_start_resources,
    new_lease_directory_name,
)

proxmox_db = _proxmox_db


@dataclass(frozen=True)
class TransferFixture:
    lease: WorkspaceLease
    intent: GuacamoleLaunchIntent
    remote_session: RemoteSession
    user: User


@pytest.fixture
def session() -> Session:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as value:
        yield value
    Base.metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture
def transfer_fixture(session: Session) -> TransferFixture:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    user = User(
        id=uuid4(), name="transfer-operator", role=UserRole.OPERATOR, status=UserStatus.ACTIVE
    )
    hospital = Hospital(
        id=uuid4(),
        external_hospital_id=f"hospital-{uuid4()}",
        feishu_record_id=f"record-{uuid4()}",
        name="transfer-test-hospital",
    )
    environment = RemoteEnvironment(
        id=uuid4(),
        hospital_id=hospital.id,
        name="transfer-test-environment",
        environment_type=EnvironmentType.TEST,
        workspace_policy=WorkspacePolicy.DEDICATED,
        status=RemoteEnvironmentStatus.ENABLED,
        file_upload_enabled=True,
        file_download_enabled=True,
    )
    instance = WorkspaceInstance(
        id=uuid4(),
        dedicated_environment_id=environment.id,
        proxmox_node="test-node",
        proxmox_vm_id=uuid4().int % 2_000_000_000,
        vm_name="transfer-test-vm",
        status=WorkspaceInstanceStatus.AVAILABLE,
    )
    lease = WorkspaceLease(
        id=uuid4(),
        workspace_instance_id=instance.id,
        remote_environment_id=environment.id,
        user_id=user.id,
        status=WorkspaceLeaseStatus.LEASED,
        expected_end_at=now + timedelta(hours=1),
        file_upload_enabled=True,
        file_download_enabled=True,
        transfer_directory_name=new_lease_directory_name(),
    )
    intent = GuacamoleLaunchIntent(
        id=uuid4(),
        lease_id=lease.id,
        idempotency_key_hash="a" * 64,
        request_fingerprint="b" * 64,
        connection_id="transfer-test-connection",
        launch_reference=f"remote-launch:{uuid4()}",
        status=GuacamoleLaunchIntentStatus.CONNECTED,
        expires_at=now + timedelta(hours=1),
    )
    remote_session = RemoteSession(
        id=uuid4(),
        lease_id=lease.id,
        guacamole_session_id=f"transfer-session:{uuid4()}",
        connected_at=now,
    )
    session.add_all(
        [
            user,
            hospital,
            environment,
            instance,
            lease,
            intent,
            remote_session,
            FileTransferSetting(id="global", kill_switch_enabled=False),
        ]
    )
    session.commit()
    return TransferFixture(lease, intent, remote_session, user)


@pytest.fixture
def tracked_transfer_fixture(
    session: Session, transfer_fixture: TransferFixture
) -> TransferFixture:
    fixture = transfer_fixture
    fixture.lease.status = WorkspaceLeaseStatus.IN_USE
    fixture.intent.collaboration_tracking = True
    fixture.remote_session.guacamole_session_id = str(uuid4())
    fixture.remote_session.launch_reference = fixture.intent.launch_reference
    fixture.remote_session.connection_id = fixture.intent.connection_id
    fixture.remote_session.connect_event_id = uuid4()
    fixture.remote_session.ticket_digest = "c" * 64
    fixture.remote_session.browser_session_digest = "d" * 64
    instance = session.get(WorkspaceInstance, fixture.lease.workspace_instance_id)
    assert instance is not None
    instance.collaboration_enabled = True
    instance.guacamole_connection_id = fixture.intent.connection_id
    session.commit()
    return fixture


def _service(session: Session, tmp_path: Any) -> FileTransferService:
    # Keep tests independent from the host volume.  The production threshold
    # remains 80%; this is a deliberately healthy synthetic probe result.
    return FileTransferService(
        session,
        transfer_root=tmp_path,
        volume_usage_ratio=0.10,
        host_free_bytes=30 * 1024**3,
    )


def _payload(
    fixture: TransferFixture,
    *,
    transfer_id: str = "transfer-one",
    direction: TransferDirection = TransferDirection.UPLOAD,
    status: str = "STARTED",
    byte_count: int = 0,
    reason_code: str = "TRANSFER_STARTED",
) -> file_transfers.FileTransferEventRequest:
    return file_transfers.FileTransferEventRequest(
        lease_id=fixture.lease.id,
        launch_reference=fixture.intent.launch_reference,
        guacamole_session_id=fixture.remote_session.guacamole_session_id,
        transfer_id=transfer_id,
        direction=direction,
        status=status,
        byte_count=byte_count,
        extension="txt",
        reason_code=reason_code,
        file_name_digest="a" * 64,
    )


def _receive(
    session: Session,
    payload: file_transfers.FileTransferEventRequest,
    monkeypatch: pytest.MonkeyPatch,
    service: FileTransferService,
) -> file_transfers.FileTransferRecordResponse:
    monkeypatch.setattr(file_transfers, "_service", lambda _session: service)
    return file_transfers.receive_transfer_event(
        payload,
        request=None,  # type: ignore[arg-type]
        response=Response(),
        session=session,
    )


def _counts(session: Session, lease_id: UUID) -> tuple[int, int, int]:
    return (
        int(
            session.scalar(
                select(func.count(FileTransferRecord.id)).where(
                    FileTransferRecord.lease_id == lease_id
                )
            )
            or 0
        ),
        int(
            session.scalar(
                select(func.count(FileTransferOutbox.id)).where(
                    FileTransferOutbox.transfer_id.in_(
                        select(FileTransferRecord.id).where(FileTransferRecord.lease_id == lease_id)
                    )
                )
            )
            or 0
        ),
        int(
            session.scalar(
                select(func.count(AuditLog.id)).where(
                    AuditLog.object_type == "FILE_TRANSFER",
                    AuditLog.object_id.in_(
                        select(FileTransferRecord.id).where(FileTransferRecord.lease_id == lease_id)
                    ),
                )
            )
            or 0
        ),
    )


@pytest.mark.parametrize("direction", [TransferDirection.UPLOAD, TransferDirection.DOWNLOAD])
def test_shared_collaboration_files_preserve_actual_actor_and_historical_audit(
    session: Session,
    direction: TransferDirection,
    tracked_transfer_fixture: TransferFixture,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = tracked_transfer_fixture
    settings = get_settings()
    monkeypatch.setattr(settings, "collaboration_enabled", True)
    monkeypatch.setattr(settings, "collaboration_file_transfer_enabled", True)
    monkeypatch.setattr(settings, "browser_transport_mode", "https")
    service = _service(session, tmp_path)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    guest = User(name="transfer-guest", role=UserRole.OPERATOR, status=UserStatus.ACTIVE)
    monkeypatch.setattr(settings, "hospital_access_enforced", True)
    environment = session.get(RemoteEnvironment, fixture.lease.remote_environment_id)
    session.add(HospitalAccessGrant(hospital_id=environment.hospital_id, user_id=fixture.user.id))
    session.add(guest)
    session.flush()
    owner_auth = AuthSession(
        user_id=fixture.user.id, token_hash="e" * 64, expires_at=now + timedelta(minutes=5)
    )
    guest_auth = AuthSession(
        user_id=guest.id, token_hash="f" * 64, expires_at=now + timedelta(minutes=5)
    )
    session.add_all([owner_auth, guest_auth])
    session.flush()
    collaboration = WorkspaceCollaboration(
        lease_id=fixture.lease.id,
        instance_id=fixture.lease.workspace_instance_id,
        remote_session_id=fixture.remote_session.id,
        active_parent_id=fixture.remote_session.id,
        launch_reference=fixture.intent.launch_reference,
        original_tunnel_id=fixture.remote_session.guacamole_session_id,
        owner_user_id=fixture.user.id,
        owner_auth_session_id=owner_auth.id,
        guest_user_id=guest.id,
        guest_auth_session_id=guest_auth.id,
        invitation_expires_at=now + timedelta(minutes=3),
        state="active",
        # The app's snapshot can lag the Gateway's transport epoch.
        epoch=1,
    )
    session.add(collaboration)
    session.commit()
    context = file_transfers.CollaborationTransferContext(
        id=collaboration.id, actor="guest", epoch=2, transport_id=uuid4()
    )
    payload = _payload(fixture).model_copy(
        update={"collaboration": context, "direction": direction}
    )
    monkeypatch.setattr(settings, "collaboration_file_transfer_enabled", False)
    with pytest.raises(AppError) as refused:
        _receive(session, payload, monkeypatch, service)
    assert refused.value.code == "REMOTE_EVENT_UNAUTHORIZED"
    monkeypatch.setattr(settings, "collaboration_file_transfer_enabled", True)
    assert _counts(session, fixture.lease.id) == (0, 0, 0)

    owner_payload = payload.model_copy(
        update={
            "collaboration": context.model_copy(update={"actor": "owner", "transport_id": uuid4()}),
            "transfer_id": "shared-owner-transfer",
        }
    )
    owned = _receive(session, owner_payload, monkeypatch, service)
    assert owned.operator_id == fixture.user.id and owned.status == TransferStatus.STARTED
    assert _receive(session, owner_payload, monkeypatch, service).id == owned.id
    _receive(
        session,
        owner_payload.model_copy(
            update={
                "status": "COMPLETED",
                "reason_code": "TRANSFER_COMPLETED",
            }
        ),
        monkeypatch,
        service,
    )

    historical = _receive(session, payload, monkeypatch, service)
    assert historical.operator_id == guest.id

    terminal = payload.model_copy(
        update={
            "status": "CANCELLED",
            "reason_code": "COLLABORATION_TRANSPORT_CLOSED",
        }
    )
    for tampering in (
        {"collaboration": context.model_copy(update={"actor": "owner"})},
        {"file_name_digest": "b" * 64},
        {"extension": "pdf"},
        {
            "direction": TransferDirection.DOWNLOAD
            if direction == TransferDirection.UPLOAD
            else TransferDirection.UPLOAD
        },
    ):
        with pytest.raises(AppError, match="does not match") as error:
            _receive(session, terminal.model_copy(update=tampering), monkeypatch, service)
        assert error.value.code == "TRANSFER_EVENT_MISMATCH"
    assert _counts(session, fixture.lease.id) == (2, 3, 3)

    guest_auth.revoked_at = now
    session.commit()
    with pytest.raises(AppError) as error:
        _receive(
            session,
            payload.model_copy(
                update={
                    "transfer_id": "guest-after-revocation",
                    "direction": TransferDirection.DOWNLOAD,
                }
            ),
            monkeypatch,
            service,
        )
    assert error.value.code == "REMOTE_EVENT_UNAUTHORIZED"
    fixture.lease.status = WorkspaceLeaseStatus.RELEASED
    fixture.remote_session.disconnected_at = now
    collaboration.state = "closed"
    collaboration.active_parent_id = None
    session.commit()

    with pytest.raises(AppError) as exact:
        _receive(session, payload, monkeypatch, service)
    assert (exact.value.code, exact.value.status_code) == (
        "COLLABORATION_TRANSFER_START_PRESENT",
        409,
    )
    with pytest.raises(AppError) as wrong_actor:
        _receive(
            session,
            payload.model_copy(
                update={"collaboration": context.model_copy(update={"actor": "owner"})}
            ),
            monkeypatch,
            service,
        )
    assert wrong_actor.value.code == "REMOTE_EVENT_UNAUTHORIZED"
    assert _counts(session, fixture.lease.id) == (2, 3, 3)
    settled = _receive(session, terminal, monkeypatch, service)
    assert settled.id == historical.id and settled.operator_id == guest.id
    assert settled.status == TransferStatus.CANCELLED
    assert _receive(session, terminal, monkeypatch, service).id == settled.id
    assert _counts(session, fixture.lease.id) == (2, 4, 4)
    assert session.scalars(
        select(AuditLog.actor_user_id).where(AuditLog.object_id == settled.id)
    ).all() == [guest.id, guest.id]


def test_tracked_original_settles_only_its_exact_historical_session(
    session: Session,
    tracked_transfer_fixture: TransferFixture,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = tracked_transfer_fixture
    service = _service(session, tmp_path)
    payload = _payload(fixture)
    started = _receive(session, payload, monkeypatch, service)
    assert started.operator_id == fixture.lease.user_id
    fixture.lease.status = WorkspaceLeaseStatus.EXPIRED
    fixture.remote_session.disconnected_at = datetime.now(timezone.utc).replace(tzinfo=None)
    fixture.intent.status = GuacamoleLaunchIntentStatus.EXPIRED
    session.commit()

    with pytest.raises(AppError) as exact:
        _receive(session, payload, monkeypatch, service)
    assert (exact.value.code, exact.value.status_code) == (
        "COLLABORATION_TRANSFER_START_PRESENT",
        409,
    )
    for tampering in (
        {"transfer_id": "unknown-transfer"},
        {"file_name_digest": "b" * 64},
        {"guacamole_session_id": str(uuid4())},
    ):
        with pytest.raises(AppError) as mismatch:
            _receive(session, payload.model_copy(update=tampering), monkeypatch, service)
        assert mismatch.value.code == "REMOTE_EVENT_UNAUTHORIZED"
    assert _counts(session, fixture.lease.id) == (1, 1, 1)

    terminal = payload.model_copy(
        update={"status": "CANCELLED", "reason_code": "COLLABORATION_TRANSPORT_CLOSED"}
    )
    with pytest.raises(AppError) as error:
        _receive(
            session,
            terminal.model_copy(update={"guacamole_session_id": str(uuid4())}),
            monkeypatch,
            service,
        )
    assert error.value.code == "REMOTE_EVENT_UNAUTHORIZED"
    with pytest.raises(AppError) as error:
        _receive(
            session,
            terminal.model_copy(update={"transfer_id": "untouched-transfer"}),
            monkeypatch,
            service,
        )
    assert error.value.code == "TRANSFER_NOT_FOUND"
    settled = _receive(session, terminal, monkeypatch, service)
    assert settled.status == TransferStatus.CANCELLED
    assert _receive(session, terminal, monkeypatch, service).id == started.id
    assert _counts(session, fixture.lease.id) == (1, 2, 2)


def test_tracked_start_replay_reports_terminal_record_without_readmission(
    session: Session,
    tracked_transfer_fixture: TransferFixture,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = tracked_transfer_fixture
    service = _service(session, tmp_path)
    payload = _payload(fixture)
    _receive(session, payload, monkeypatch, service)
    _receive(
        session,
        payload.model_copy(update={"status": "COMPLETED", "reason_code": "TRANSFER_COMPLETED"}),
        monkeypatch,
        service,
    )

    with pytest.raises(AppError) as exact:
        _receive(session, payload, monkeypatch, service)
    assert (exact.value.code, exact.value.status_code) == (
        "COLLABORATION_TRANSFER_START_PRESENT",
        409,
    )
    with pytest.raises(AppError) as mismatch:
        _receive(
            session,
            payload.model_copy(update={"extension": "pdf"}),
            monkeypatch,
            service,
        )
    assert mismatch.value.code == "TRANSFER_ID_REUSED"
    assert _counts(session, fixture.lease.id) == (1, 2, 2)


def test_valid_start_replay_completion_and_late_terminal_are_idempotent(
    session: Session,
    transfer_fixture: TransferFixture,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _service(session, tmp_path)
    payload = _payload(transfer_fixture)

    started = _receive(session, payload, monkeypatch, service)
    assert started.status == TransferStatus.STARTED
    first_counts = _counts(session, transfer_fixture.lease.id)
    assert first_counts == (1, 1, 1)

    replay = _receive(session, payload, monkeypatch, service)
    assert replay.id == started.id
    assert _counts(session, transfer_fixture.lease.id) == first_counts

    completed = _receive(
        session,
        payload.model_copy(
            update={
                "status": "COMPLETED",
                "byte_count": 17,
                "reason_code": "TRANSFER_COMPLETED",
            }
        ),
        monkeypatch,
        service,
    )
    assert completed.status == TransferStatus.COMPLETED
    late = _receive(
        session,
        payload.model_copy(update={"status": "FAILED", "reason_code": "LATE_FRAME"}),
        monkeypatch,
        service,
    )
    assert late.id == completed.id
    assert late.status == TransferStatus.COMPLETED
    assert _counts(session, transfer_fixture.lease.id) == (1, 2, 2)


def test_scoped_transfer_revocation_blocks_start_but_settles_exact_ordinary_transfer(
    session: Session,
    transfer_fixture: TransferFixture,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = transfer_fixture
    monkeypatch.setattr(get_settings(), "hospital_access_enforced", True)
    environment = session.get(RemoteEnvironment, fixture.lease.remote_environment_id)
    assert environment is not None
    assert not fixture.intent.collaboration_tracking
    fixture.remote_session.launch_reference = fixture.intent.launch_reference
    fixture.remote_session.connection_id = fixture.intent.connection_id
    grant = HospitalAccessGrant(hospital_id=environment.hospital_id, user_id=fixture.user.id)
    session.add(grant)
    session.commit()

    service = _service(session, tmp_path)
    payload = _payload(fixture)
    started = _receive(session, payload, monkeypatch, service)
    listed = file_transfers.list_file_transfers(fixture.lease.id, Response(), session, fixture.user)
    assert [record.id for record in listed] == [started.id]
    terminal = payload.model_copy(update={"status": "CANCELLED", "reason_code": "LEASE_RELEASED"})
    other_session = RemoteSession(
        lease_id=fixture.lease.id,
        guacamole_session_id=f"other-session:{uuid4()}",
        launch_reference="other-launch",
        connection_id=fixture.intent.connection_id,
    )
    session.add(other_session)
    session.commit()
    mismatched_terminal = terminal.model_copy(
        update={"guacamole_session_id": other_session.guacamole_session_id}
    )
    with pytest.raises(AppError) as mismatched:
        _receive(session, mismatched_terminal, monkeypatch, service)
    assert mismatched.value.code == "REMOTE_EVENT_UNAUTHORIZED"
    assert _counts(session, fixture.lease.id) == (1, 1, 1)

    session.delete(grant)
    session.commit()
    with pytest.raises(AppError) as denied:
        _receive(
            session, _payload(fixture, transfer_id="new-after-revocation"), monkeypatch, service
        )
    assert (denied.value.code, denied.value.status_code) == ("REMOTE_EVENT_UNAUTHORIZED", 401)
    with pytest.raises(AppError) as missing:
        file_transfers.list_file_transfers(fixture.lease.id, Response(), session, fixture.user)
    assert (missing.value.code, missing.value.status_code) == ("LEASE_NOT_FOUND", 404)

    fixture.lease.status = WorkspaceLeaseStatus.RELEASING
    fixture.remote_session.disconnected_at = datetime.now(timezone.utc).replace(tzinfo=None)
    fixture.intent.status = GuacamoleLaunchIntentStatus.EXPIRED
    session.commit()
    with pytest.raises(AppError) as mismatched:
        _receive(
            session,
            terminal.model_copy(update={"guacamole_session_id": "unrelated-session"}),
            monkeypatch,
            service,
        )
    assert mismatched.value.code == "REMOTE_EVENT_UNAUTHORIZED"
    settled = _receive(session, terminal, monkeypatch, service)
    assert (settled.id, settled.status) == (started.id, TransferStatus.CANCELLED)
    assert _receive(session, terminal, monkeypatch, service).id == settled.id
    assert _counts(session, fixture.lease.id) == (1, 2, 2)


def test_start_rejects_same_direction_and_transfer_id_conflicts_without_drift(
    session: Session,
    transfer_fixture: TransferFixture,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _service(session, tmp_path)
    first = _payload(transfer_fixture)
    _receive(session, first, monkeypatch, service)

    with pytest.raises(AppError) as same_direction:
        _receive(
            session,
            _payload(transfer_fixture, transfer_id="transfer-two"),
            monkeypatch,
            service,
        )
    assert same_direction.value.code == "DIRECTION_CONCURRENCY_LIMIT"
    session.rollback()

    with pytest.raises(AppError) as reused_id:
        _receive(
            session,
            _payload(
                transfer_fixture,
                direction=TransferDirection.DOWNLOAD,
            ),
            monkeypatch,
            service,
        )
    assert reused_id.value.code == "TRANSFER_ID_REUSED"
    session.rollback()
    assert _counts(session, transfer_fixture.lease.id) == (1, 1, 1)


@pytest.mark.parametrize("mutation", ["release", "disconnect", "expiry", "intent"])
def test_started_event_rechecks_current_facts_after_initial_resolution(
    session: Session,
    transfer_fixture: TransferFixture,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    mutation: str,
) -> None:
    service = _service(session, tmp_path)
    original_resolver = file_transfers.resolve_transfer_launch_context

    def resolved_then_changed(*args: Any, **kwargs: Any) -> Any:
        context = original_resolver(*args, **kwargs)
        if mutation == "release":
            session.execute(
                update(WorkspaceLease)
                .where(WorkspaceLease.id == transfer_fixture.lease.id)
                .values(status=WorkspaceLeaseStatus.RELEASING)
                .execution_options(synchronize_session=False)
            )
        elif mutation == "disconnect":
            session.execute(
                update(RemoteSession)
                .where(RemoteSession.id == transfer_fixture.remote_session.id)
                .values(disconnected_at=datetime.now(timezone.utc).replace(tzinfo=None))
                .execution_options(synchronize_session=False)
            )
        elif mutation == "expiry":
            expired_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=1)
            session.execute(
                update(WorkspaceLease)
                .where(WorkspaceLease.id == transfer_fixture.lease.id)
                .values(
                    started_at=expired_at - timedelta(hours=1),
                    expected_end_at=expired_at,
                )
                .execution_options(synchronize_session=False)
            )
        else:
            session.execute(
                update(GuacamoleLaunchIntent)
                .where(GuacamoleLaunchIntent.id == transfer_fixture.intent.id)
                .values(status=GuacamoleLaunchIntentStatus.FAILED)
                .execution_options(synchronize_session=False)
            )
        session.flush()
        return context

    monkeypatch.setattr(file_transfers, "resolve_transfer_launch_context", resolved_then_changed)
    with pytest.raises(AppError) as rejected:
        _receive(session, _payload(transfer_fixture), monkeypatch, service)

    assert rejected.value.code == "REMOTE_EVENT_UNAUTHORIZED"
    session.rollback()
    assert _counts(session, transfer_fixture.lease.id) == (0, 0, 0)


def test_locked_start_resources_refreshes_stale_orm_and_rejects_missing_instance(
    session: Session,
    transfer_fixture: TransferFixture,
) -> None:
    stale_lease = session.get(WorkspaceLease, transfer_fixture.lease.id)
    assert stale_lease is not None
    session.execute(
        update(WorkspaceLease)
        .where(WorkspaceLease.id == stale_lease.id)
        .values(status=WorkspaceLeaseStatus.RELEASING)
        .execution_options(synchronize_session=False)
    )
    session.flush()
    refreshed, instance = lock_transfer_start_resources(session, stale_lease.id)
    assert refreshed.status == WorkspaceLeaseStatus.RELEASING
    assert instance.id == refreshed.workspace_instance_id

    session.execute(
        update(WorkspaceLease)
        .where(WorkspaceLease.id == stale_lease.id)
        .values(workspace_instance_id=uuid4())
        .execution_options(synchronize_session=False)
    )
    session.flush()
    with pytest.raises(ValueError, match="WORKSPACE_INSTANCE_NOT_FOUND"):
        lock_transfer_start_resources(session, stale_lease.id)


def test_start_refreshes_cached_kill_switch_before_admission(
    session: Session,
    transfer_fixture: TransferFixture,
    tmp_path: Any,
) -> None:
    setting = session.get(FileTransferSetting, "global")
    assert setting is not None and setting.kill_switch_enabled is False
    session.execute(
        update(FileTransferSetting)
        .where(FileTransferSetting.id == "global")
        .values(kill_switch_enabled=True)
        .execution_options(synchronize_session=False)
    )
    session.flush()

    with pytest.raises(ValueError, match="GLOBAL_TRANSFER_DISABLED"):
        _service(session, tmp_path).start(
            lease=transfer_fixture.lease,
            operator_id=transfer_fixture.user.id,
            transfer_id="kill-switch-race",
            direction=TransferDirection.UPLOAD,
            extension="txt",
            file_name_digest="a" * 64,
        )
    assert _counts(session, transfer_fixture.lease.id) == (0, 0, 0)


def test_background_completion_discards_activity_added_during_provider_call(proxmox_db) -> None:
    """A lease and STARTED transfer added outside the provider call fence win."""

    operator, _admin, seeded_instance = _seed(proxmox_db)
    instance_id = seeded_instance.id
    observation_time = datetime(2026, 9, 12)
    with proxmox_db() as session:
        instance = session.get(WorkspaceInstance, instance_id)
        assert instance is not None
        instance.guacamole_connection_id = "redacted-connection"
        instance.proxmox_refresh_next_attempt_at = observation_time - timedelta(seconds=1)
        session.add(ProxmoxRefreshControl(id=1, enabled=True))
        terminal_lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=instance.dedicated_environment_id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASED,
            started_at=observation_time - timedelta(hours=2),
            expected_end_at=observation_time - timedelta(hours=1),
            released_at=observation_time - timedelta(hours=1),
            release_generation=1,
        )
        session.add(terminal_lease)
        session.commit()
        terminal_lease_id = terminal_lease.id

    clock = SimpleNamespace(db=observation_time, elapsed=100.0)
    config = ProxmoxRefreshSettings(
        database_url="sqlite://",
        proxmox_background_refresh_enabled=True,
    )

    class Provider:
        calls = 0

        def get_vm_status(self, **kwargs: object):
            del kwargs
            self.calls += 1
            # This is a separate connection, after the reservation transaction
            # has committed and while the provider call is outside DB locks.
            with proxmox_db() as concurrent:
                lease = concurrent.scalar(
                    select(WorkspaceLease)
                    .where(WorkspaceLease.id == terminal_lease_id)
                    .with_for_update()
                )
                assert lease is not None
                instance = concurrent.scalar(
                    select(WorkspaceInstance)
                    .where(WorkspaceInstance.id == lease.workspace_instance_id)
                    .with_for_update()
                )
                assert instance is not None
                lease.status = WorkspaceLeaseStatus.LEASED
                lease.started_at = observation_time
                lease.expected_end_at = observation_time + timedelta(hours=1)
                lease.released_at = None
                lease.release_reason = None
                lease.release_generation = None
                lease.version += 1
                concurrent.add(
                    FileTransferRecord(
                        lease_id=lease.id,
                        operator_id=operator.id,
                        transfer_id="background-interleaved-start",
                        direction=TransferDirection.UPLOAD,
                        status=TransferStatus.STARTED,
                        extension="txt",
                        file_name_digest="a" * 64,
                        reason_code="TRANSFER_STARTED",
                    )
                )
                concurrent.commit()
            return replace(_snapshot(), collected_at=clock.db)

    provider = Provider()
    with proxmox_db() as session:
        result = run_refresh_tick(
            session,
            provider,
            settings=config,
            clock=lambda _session: clock.db,
            monotonic=lambda: clock.elapsed,
            sleep=lambda _seconds: None,
        )
        assert result.attempted == 1
        assert result.discarded == 1
        assert result.succeeded == 0
        assert result.failed == 0

    with proxmox_db() as session:
        instance = session.get(WorkspaceInstance, instance_id)
        assert instance is not None
        assert instance.status == WorkspaceInstanceStatus.AVAILABLE
        assert instance.proxmox_status is None
        assert instance.proxmox_last_synced_at is None
        assert instance.observation_result is None
        transfer = session.scalar(
            select(FileTransferRecord).where(
                FileTransferRecord.transfer_id == "background-interleaved-start"
            )
        )
        assert transfer is not None and transfer.status == TransferStatus.STARTED
        audit_rows = list(
            session.scalars(
                select(AuditLog)
                .where(
                    AuditLog.object_type == "WORKSPACE_INSTANCE",
                    AuditLog.object_id == instance_id,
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
