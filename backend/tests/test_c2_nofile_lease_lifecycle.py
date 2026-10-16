"""NO_FILE API/service closure. Gateway/PVE/event transport are explicit fakes."""

from __future__ import annotations

import os
import re
import stat
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker
from test_guacamole_adapter import _app, _connect_v1, _disconnect_v1
from test_workspace_leases import _seed

import app.api.workspaces as workspace_api
import app.guacamole.service as guacamole_service
import app.workspaces.reuse as reuse
import app.workspaces.service as service
from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.models import (
    AuditLog,
    FileTransferRecord,
    FileTransferSetting,
    GuacamoleLaunchIntent,
    GuacamoleRevokeOutbox,
    RemoteSession,
    TransferDirection,
    TransferStatus,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseAcquisition,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
    utcnow,
)
from app.guacamole import FakeGuacamoleProvider
from app.tasks.guacamole_revoke import run_revoke_once
from app.workspaces.file_transfer import FileTransferService


@pytest.fixture(name="workspace_db")
def sqlite_factory(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'nofile.db').as_posix()}")
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(engine, expire_on_commit=False)
    finally:
        engine.dispose()


def configure(monkeypatch, root, *, enabled=True):
    settings = Settings(
        database_url="sqlite:///synthetic",
        file_transfer_enabled=enabled,
        file_transfer_directory_root=str(root),
    )
    for module in (service, reuse, guacamole_service):
        monkeypatch.setattr(module, "get_settings", lambda: settings)
    return settings


def seed(factory, *, upload=False, download=False):
    operator, _admin, environment, instance, _ = _seed(factory)
    with factory() as session:
        row = session.get(type(environment), environment.id)
        row.file_upload_enabled = upload
        row.file_download_enabled = download
        session.add(FileTransferSetting(id="global", kill_switch_enabled=False, state_version=0))
        session.commit()
    return operator, environment, instance


def client_for(factory, operator, settings, provider=None):
    client = _app(
        factory, user=operator, provider=provider or FakeGuacamoleProvider(), event_authorized=True
    )
    client.app.dependency_overrides[get_settings] = lambda: settings
    client.app.dependency_overrides[workspace_api.require_guacamole_control] = lambda: None
    return client


def acquire(client, environment_id, key=None):
    payload = {
        "idempotency_key": key or uuid.uuid4().hex,
        "reason": "C2 NO_FILE acceptance",
        "duration_minutes": 30,
    }
    response = client.post(f"/api/v1/remote-environments/{environment_id}/leases", json=payload)
    return response, payload


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize(
    "upload,download", [(False, False), (True, False), (False, True), (True, True)]
)
def test_c2_direction_matrix_real_prepare_slot_replay_and_release(
    workspace_db, monkeypatch, tmp_path, enabled, upload, download
):
    root = tmp_path / "transfer"
    root.mkdir()
    settings = configure(monkeypatch, root, enabled=enabled)
    operator, environment, instance = seed(workspace_db, upload=upload, download=download)
    real_prepare = service.prepare_lease_directory
    calls = []

    def prepare(*args, **kwargs):
        calls.append((args, kwargs))
        return real_prepare(*args, **kwargs)

    monkeypatch.setattr(service, "prepare_lease_directory", prepare)
    needs_directory = enabled and (upload or download)
    with client_for(workspace_db, operator, settings) as client:
        first, payload = acquire(client, environment.id)
        assert first.status_code == 201, first.text
        replay = client.post(f"/api/v1/remote-environments/{environment.id}/leases", json=payload)
        assert replay.status_code == 201 and replay.json()["id"] == first.json()["id"]
        lease_id = uuid.UUID(first.json()["id"])
        with workspace_db() as session:
            lease = session.get(WorkspaceLease, lease_id)
            assert lease.file_upload_enabled is (enabled and upload)
            assert lease.file_download_enabled is (enabled and download)
            assert session.scalar(select(func.count()).select_from(WorkspaceLease)) == 1
            assert session.scalar(select(func.count()).select_from(WorkspaceLeaseSlot)) == 1
            if needs_directory:
                directory = root / lease.transfer_directory_name
                assert directory.is_dir() and (directory / "Download").is_dir()
                if os.name == "posix":
                    assert stat.S_IMODE(directory.stat().st_mode) == 0o770
                    assert directory.stat().st_gid == 1000
            else:
                assert lease.transfer_directory_name is None and list(root.iterdir()) == []
        assert len(calls) == int(needs_directory)
        released = client.post(f"/api/v1/leases/{lease_id}/release", json={})
        assert released.status_code == 200, released.text
        assert released.json()["status"] == "RELEASED"
    with workspace_db() as session:
        member = session.get(WorkspaceInstance, instance.id)
        assert (
            member.status == WorkspaceInstanceStatus.AVAILABLE
            and member.reuse_status.value == "READY"
        )
        assert session.scalar(select(func.count()).select_from(WorkspaceLeaseSlot)) == 0
    assert list(root.iterdir()) == []


def lifecycle(
    factory, monkeypatch, tmp_path, *, user_disconnect=True, worker_before_callback=False
):
    root = tmp_path / "unused-transfer-root"
    # Prove NO_FILE does not require even provisioning this root.
    settings = configure(monkeypatch, root)
    operator, environment, instance = seed(factory)
    provider = FakeGuacamoleProvider()

    def forbidden(*_args, **_kwargs):
        raise AssertionError("NO_FILE must not prepare a directory or use the real cleaner")

    monkeypatch.setattr(service, "prepare_lease_directory", forbidden)
    monkeypatch.setattr(
        "app.workspaces.file_transfer.LeaseTransferDirectoryCleaner.cleanup", forbidden
    )
    with client_for(factory, operator, settings, provider) as client:
        acquired, payload = acquire(client, environment.id)
        assert acquired.status_code == 201, acquired.text
        lease_id = acquired.json()["id"]
        assert acquired.json()["file_transfer_label"] == "NO_FILE"
        assert acquired.json()["file_transfer_drive_path"] is None
        replay = client.post(f"/api/v1/remote-environments/{environment.id}/leases", json=payload)
        assert replay.status_code == 201 and replay.json()["id"] == lease_id
        launched = client.post(
            f"/api/v1/leases/{lease_id}/launch", json={"idempotency_key": uuid.uuid4().hex}
        )
        assert launched.status_code == 200, launched.text
        launch = launched.json()
        authorization = client.post(
            "/api/v1/guacamole/launch-authorizations",
            json={
                "lease_id": lease_id,
                "launch_reference": launch["launch_reference"],
                "redeem_attempt_id": str(uuid.uuid4()),
                "operation": "INITIAL_REDEEM",
            },
        )
        assert authorization.status_code == 200, authorization.text
        policy = authorization.json()
        assert (
            policy["file_transfer_label"] == "NO_FILE"
            and policy["file_transfer_drive_path"] is None
        )
        assert policy["file_upload_enabled"] is False and policy["file_download_enabled"] is False
        committed = client.post(
            f"/api/v1/guacamole/launch-authorizations/{policy['authorization_id']}/commit",
            json={
                "lease_id": lease_id,
                "launch_reference": launch["launch_reference"],
                "browser_session_digest": "b" * 64,
            },
        )
        assert committed.status_code == 200, committed.text
        tunnel = str(uuid.uuid4())
        connected = _connect_v1(client, launch, instance.guacamole_connection_id, tunnel)
        assert connected.status_code == 200 and connected.json()["status"] == "IN_USE", (
            connected.text
        )
        with factory() as session:
            lease = session.get(WorkspaceLease, uuid.UUID(lease_id))
            assert lease.transfer_directory_name is None
            assert session.scalar(select(func.count()).select_from(WorkspaceLeaseSlot)) == 1
            for direction in (TransferDirection.UPLOAD, TransferDirection.DOWNLOAD):
                with pytest.raises(
                    ValueError,
                    match="TRANSFER_DIRECTORY_UNAVAILABLE|UPLOAD_DISABLED|DOWNLOAD_DISABLED",
                ):
                    FileTransferService(session, transfer_root=root).start(
                        lease=lease,
                        operator_id=operator.id,
                        transfer_id=uuid.uuid4().hex,
                        direction=direction,
                        extension="txt",
                        file_name="synthetic.txt",
                    )
                session.rollback()
            assert session.scalar(select(func.count()).select_from(FileTransferRecord)) == 0
        if user_disconnect:
            requested = client.post(
                f"/api/v1/leases/{lease_id}/disconnect",
                json={"idempotency_key": uuid.uuid4().hex},
            )
            assert requested.status_code == 200 and requested.json()["status"] == "IN_USE"
            if worker_before_callback:
                with factory() as session:
                    assert run_revoke_once(session, provider, settings=settings) is not None
        event_id = str(uuid.uuid4())
        disconnected = _disconnect_v1(
            client,
            launch,
            instance.guacamole_connection_id,
            tunnel,
            disconnect_reason="client",
            event_id=event_id,
        )
        assert (
            disconnected.status_code == 200 and disconnected.json()["status"] == "DISCONNECTED"
        ), disconnected.text
        replay = _disconnect_v1(
            client,
            launch,
            instance.guacamole_connection_id,
            tunnel,
            disconnect_reason="client",
            event_id=event_id,
        )
        assert replay.status_code == 200 and replay.json()["replayed"] is True
        conflict = _disconnect_v1(
            client,
            launch,
            instance.guacamole_connection_id,
            tunnel,
            disconnect_reason="server",
            event_id=event_id,
        )
        assert conflict.status_code == 409
        requested = client.post(
            f"/api/v1/leases/{lease_id}/disconnect", json={"idempotency_key": uuid.uuid4().hex}
        )
        assert requested.status_code == 200 and requested.json()["status"] == "DISCONNECTED", (
            requested.text
        )
        released = client.post(f"/api/v1/leases/{lease_id}/release", json={})
        assert released.status_code == 200, released.text
        for _ in range(5):
            with factory() as session:
                if run_revoke_once(session, provider, settings=settings) is None:
                    break
    with factory() as session:
        lease = session.get(WorkspaceLease, uuid.UUID(lease_id))
        member = session.get(WorkspaceInstance, instance.id)
        assert (
            lease.status == WorkspaceLeaseStatus.RELEASED and lease.transfer_directory_name is None
        )
        assert (
            member.status == WorkspaceInstanceStatus.AVAILABLE
            and member.reuse_status.value == "READY"
        )
        assert session.scalar(select(func.count()).select_from(WorkspaceLeaseSlot)) == 0
        outbox = session.scalars(
            select(GuacamoleRevokeOutbox).where(GuacamoleRevokeOutbox.lease_id == lease.id)
        ).all()
        assert outbox and all(row.status == "SUCCEEDED" for row in outbox)
        audits = session.scalars(select(AuditLog).where(AuditLog.object_id == lease.id)).all()
        assert any(
            (row.change_summary or {}).get("directory_cleanup") == reuse.DIRECTORY_NOT_REQUIRED
            for row in audits
        )
        assert session.scalar(select(func.count()).select_from(GuacamoleLaunchIntent)) == 1
    assert not root.exists()


@pytest.mark.parametrize("worker_before_callback", [False, True])
def test_c2_nofile_normal_api_launch_disconnect_revoke_release_reuse(
    workspace_db, monkeypatch, tmp_path, worker_before_callback
):
    lifecycle(workspace_db, monkeypatch, tmp_path, worker_before_callback=worker_before_callback)


def test_c2_nofile_natural_v1_disconnect_branch_preserved(workspace_db, monkeypatch, tmp_path):
    lifecycle(workspace_db, monkeypatch, tmp_path, user_disconnect=False)


@pytest.mark.parametrize("kind", ["missing", "file", "collision", "missing-name"])
def test_c2_enabled_direction_bad_root_or_collision_still_refuses(
    workspace_db, monkeypatch, tmp_path, kind
):
    root = tmp_path / "transfer"
    if kind == "file":
        root.write_text("synthetic sentinel")
    elif kind == "collision":
        root.mkdir()
        name = "a" * 32
        (root / name).mkdir()
        (root / name / "sentinel").write_text("keep")
        monkeypatch.setattr(service, "new_lease_directory_name", lambda: name)
    elif kind == "missing-name":
        root.mkdir()
        monkeypatch.setattr(service, "new_lease_directory_name", lambda: None)
    settings = configure(monkeypatch, root)
    operator, environment, _instance = seed(workspace_db, upload=True)
    with client_for(workspace_db, operator, settings) as client:
        response, _ = acquire(client, environment.id)
        assert (
            response.status_code == 503
            and response.json()["error"]["code"] == "TRANSFER_DIRECTORY_UNAVAILABLE"
        )
    with workspace_db() as session:
        assert session.scalar(select(func.count()).select_from(WorkspaceLease)) == 0
        assert session.scalar(select(func.count()).select_from(WorkspaceLeaseSlot)) == 0
    if kind == "collision":
        assert (root / name / "sentinel").read_text() == "keep"


def historical_failure(factory, monkeypatch, tmp_path):
    settings = configure(monkeypatch, tmp_path / "not-required")
    operator, environment, _instance = seed(factory)
    key = uuid.uuid4().hex
    payload = {"idempotency_key": key, "reason": "C2 NO_FILE acceptance", "duration_minutes": 30}
    with factory() as session:
        historical = WorkspaceLeaseAcquisition(
            user_id=operator.id,
            idempotency_key_hash=service._hash_idempotency_key(key),
            request_fingerprint=service._acquisition_fingerprint(
                environment_id=environment.id,
                duration_minutes=30,
                reason=payload["reason"],
                ticket_no=None,
            ),
            result_error_code="TRANSFER_DIRECTORY_UNAVAILABLE",
            result_status_code=503,
            lease_id=None,
        )
        session.add(historical)
        session.commit()
        historical_id = historical.id
    with client_for(factory, operator, settings) as client:
        replay = client.post(f"/api/v1/remote-environments/{environment.id}/leases", json=payload)
        assert (
            replay.status_code == 503
            and replay.json()["error"]["code"] == "TRANSFER_DIRECTORY_UNAVAILABLE"
        )
        with factory() as session:
            assert session.scalar(select(func.count()).select_from(WorkspaceLease)) == 0
            assert session.scalar(select(func.count()).select_from(WorkspaceLeaseSlot)) == 0
        fresh, _ = acquire(client, environment.id)
        assert fresh.status_code == 201, fresh.text
    with factory() as session:
        historical = session.get(WorkspaceLeaseAcquisition, historical_id)
        assert historical.result_error_code == "TRANSFER_DIRECTORY_UNAVAILABLE"
        assert historical.result_status_code == 503 and historical.lease_id is None


def test_c2_historical_503_first_outcome_remains_failed(workspace_db, monkeypatch, tmp_path):
    historical_failure(workspace_db, monkeypatch, tmp_path)


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "unknown-flag",
        "upload-null",
        "download-null",
        "both-null",
        "empty-name",
        "invalid-name",
        "legacy-directory",
        "legacy-missing-root",
        "explicit-cleaner",
    ],
)
@pytest.mark.parametrize("enabled", [False, True])
def test_c2_nofile_default_reuse_requires_exact_persisted_metadata(
    workspace_db, monkeypatch, tmp_path, case, enabled
):
    root = tmp_path / "transfer"
    root.mkdir()
    sentinel = root / "unrelated-sentinel"
    sentinel.write_text("keep")
    configure(monkeypatch, root, enabled=enabled)
    operator, environment, instance = seed(workspace_db)
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASING,
            expected_end_at=utcnow() + timedelta(minutes=30),
            release_generation=1,
            release_binding_fingerprint=reuse.binding_fingerprint(environment, instance, None),
            file_upload_enabled=case in {"upload-null", "both-null"},
            file_download_enabled=case in {"download-null", "both-null"},
        )
        if case == "empty-name":
            lease.transfer_directory_name = ""
        elif case == "invalid-name":
            lease.transfer_directory_name = "../outside"
        elif case in {"legacy-directory", "legacy-missing-root"}:
            lease.transfer_directory_name = "a" * 32
            if case == "legacy-directory":
                (root / lease.transfer_directory_name).mkdir()
                (root / lease.transfer_directory_name / "synthetic").write_text("only this lease")
            else:
                monkeypatch.setattr(
                    reuse,
                    "get_settings",
                    lambda: Settings(
                        database_url="sqlite:///synthetic",
                        file_transfer_enabled=enabled,
                        file_transfer_directory_root=str(tmp_path / "missing-root"),
                    ),
                )
        session.add(lease)
        session.commit()
        if case in {"missing", "unknown-flag"}:
            original_get = session.get
            replacement = (
                None
                if case == "missing"
                else SimpleNamespace(
                    file_upload_enabled=None,
                    file_download_enabled=False,
                    transfer_directory_name=None,
                )
            )
            monkeypatch.setattr(
                session,
                "get",
                lambda entity, key, **kw: (
                    replacement
                    if entity is WorkspaceLease and key == lease.id
                    else original_get(entity, key, **kw)
                ),
            )
        explicit = None
        if case == "explicit-cleaner":

            class RefusingCleaner:
                calls = 0

                def cleanup(self, lease_id):
                    self.calls += 1
                    assert lease_id == lease.id
                    return reuse.LeaseDirectoryCleanupResult(False, reuse.DIRECTORY_CLEANUP_FAILED)

            explicit = RefusingCleaner()
        decision = reuse.evaluate_reuse(
            session, lease, instance, environment, None, directory_cleaner=explicit
        )
        if case == "legacy-directory" and enabled:
            assert decision.ready and decision.cleanup_reason_code == "DIRECTORY_CLEANED"
            assert not (root / lease.transfer_directory_name).exists()
        else:
            assert not decision.ready and reuse.DIRECTORY_CLEANUP_FAILED in decision.reason_codes
        if explicit:
            assert explicit.calls == 1
    assert sentinel.read_text() == "keep"


@pytest.mark.parametrize("gate", ["binding", "pve", "session", "revoke"])
def test_c2_nofile_directory_not_required_does_not_bypass_reuse_gates(
    workspace_db, monkeypatch, tmp_path, gate
):
    configure(monkeypatch, tmp_path / "unused-root")
    operator, environment, instance = seed(workspace_db)
    with workspace_db() as session:
        member = session.get(WorkspaceInstance, instance.id)
        lease = WorkspaceLease(
            workspace_instance_id=member.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASING,
            expected_end_at=utcnow() + timedelta(minutes=30),
            release_generation=1,
            release_binding_fingerprint=reuse.binding_fingerprint(environment, member, None),
            file_upload_enabled=False,
            file_download_enabled=False,
            transfer_directory_name=None,
        )
        session.add(lease)
        session.flush()
        if gate == "binding":
            lease.release_binding_fingerprint = "0" * 64
        elif gate == "pve":
            member.proxmox_last_synced_at = utcnow() - timedelta(hours=1)
        elif gate == "session":
            session.add(RemoteSession(lease_id=lease.id, guacamole_session_id="synthetic-active"))
        elif gate == "revoke":
            session.add(
                GuacamoleRevokeOutbox(
                    lease_id=lease.id,
                    launch_reference="synthetic-launch",
                    reason="LEASE_RELEASED",
                    status="PENDING",
                    required_for_release=True,
                    release_generation=1,
                    next_attempt_at=utcnow(),
                )
            )
        session.commit()
        decision = reuse.evaluate_reuse(session, lease, member, environment, None)
        assert not decision.ready and decision.cleanup_reason_code == reuse.DIRECTORY_NOT_REQUIRED
        assert {
            "binding": reuse.BINDING_DRIFT,
            "pve": reuse.PROXMOX_UNSAFE,
            "session": reuse.ACTIVE_SESSION,
            "revoke": reuse.REVOKE_PENDING,
        }[gate] in decision.reason_codes


def test_c2_nofile_does_not_bypass_persisted_unfinished_transfer(
    workspace_db, monkeypatch, tmp_path
):
    settings = configure(monkeypatch, tmp_path / "unused-root")
    operator, environment, instance = seed(workspace_db)
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASING,
            expected_end_at=utcnow() + timedelta(minutes=30),
            last_activity_at=utcnow(),
            release_generation=1,
            release_binding_fingerprint=reuse.binding_fingerprint(environment, instance, None),
            file_upload_enabled=False,
            file_download_enabled=False,
            transfer_directory_name=None,
        )
        session.add(lease)
        session.flush()
        session.add(
            FileTransferRecord(
                transfer_id=uuid.uuid4().hex,
                lease_id=lease.id,
                operator_id=operator.id,
                direction=TransferDirection.UPLOAD,
                status=TransferStatus.STARTED,
                extension="txt",
                file_name_digest="a" * 64,
                reason_code="STARTED",
            )
        )
        session.commit()
        from app.api.errors import AppError

        with pytest.raises(AppError) as caught:
            service.complete_release(
                session,
                lease.id,
                no_session_established=True,
                without_disconnect_witness=True,
                settings=settings,
            )
        assert caught.value.code == "FILE_TRANSFER_PENDING"
        assert session.get(WorkspaceLease, lease.id).status == WorkspaceLeaseStatus.RELEASING


@pytest.fixture
def nofile_mysql_factory(monkeypatch):
    raw = os.getenv("C2_NOFILE_MYSQL_URL")
    if not raw:
        pytest.skip("PENDING: dedicated synthetic MySQL transaction window")
    assert os.getenv("C2_NOFILE_MYSQL_DISPOSABLE") == "1"
    url = make_url(raw)
    assert url.get_backend_name() == "mysql" and re.fullmatch(
        r"c2_nofile_test_[a-z0-9_]+", url.database or ""
    )
    engine = create_engine(raw, isolation_level="READ COMMITTED", pool_pre_ping=True)
    with engine.connect() as connection:
        assert str(connection.scalar(text("SELECT VERSION()"))).startswith("8.4.")
        assert not inspect(connection).get_table_names()
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        Base.metadata.drop_all(engine)
        with engine.connect() as connection:
            assert not inspect(connection).get_table_names()
        engine.dispose()


@pytest.mark.parametrize("worker_before_callback", [False, True])
def test_c2_nofile_mysql_normal_api_transaction_lifecycle(
    nofile_mysql_factory, monkeypatch, tmp_path, worker_before_callback
):
    lifecycle(
        nofile_mysql_factory, monkeypatch, tmp_path, worker_before_callback=worker_before_callback
    )


def test_c2_nofile_mysql_historical_first_failure_replay(
    nofile_mysql_factory, monkeypatch, tmp_path
):
    historical_failure(nofile_mysql_factory, monkeypatch, tmp_path)
