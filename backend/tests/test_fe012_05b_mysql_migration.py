from __future__ import annotations

import os
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import Session

from alembic import command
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

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_FE012_05B_MYSQL") != "1",
    reason="the FE-012-05B migration proof requires the isolated MySQL harness",
)


def _config(database_url: str) -> Config:
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def _seed_transfer_state(session: Session) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    suffix = uuid.uuid4().hex
    user = User(
        id=uuid.uuid4(),
        name="FE012-05B migration operator",
        role=UserRole.OPERATOR,
        status=UserStatus.ACTIVE,
    )
    hospital = Hospital(
        id=uuid.uuid4(),
        external_hospital_id=f"fe012-05b-migration-hospital-{suffix}",
        feishu_record_id=f"fe012-05b-migration-record-{suffix}",
        name="FE012-05B migration hospital",
        source_status="ACTIVE",
    )
    environment = RemoteEnvironment(
        id=uuid.uuid4(),
        hospital_id=hospital.id,
        name=f"fe012-05b-migration-environment-{suffix}",
        environment_type=EnvironmentType.TEST,
        workspace_policy=WorkspacePolicy.DEDICATED,
        status=RemoteEnvironmentStatus.ENABLED,
        file_upload_enabled=True,
        file_download_enabled=True,
    )
    instance = WorkspaceInstance(
        id=uuid.uuid4(),
        dedicated_environment_id=environment.id,
        proxmox_node="fe012-05b-migration-node",
        proxmox_vm_id=45_000 + int(suffix[:4], 16),
        vm_name=f"fe012-05b-migration-vm-{suffix}",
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
        file_download_enabled=True,
        transfer_directory_name="fe01205bretainedopaque000000001",
    )
    transfer = FileTransferRecord(
        id=uuid.uuid4(),
        transfer_id=f"fe012-05b-transfer-{suffix}",
        lease_id=lease.id,
        operator_id=user.id,
        direction=TransferDirection.UPLOAD,
        status=TransferStatus.STARTED,
        extension="txt",
        file_name_digest="c" * 64,
        byte_count=0,
        reason_code="TRANSFER_STARTED",
    )
    outbox = FileTransferOutbox(
        id=uuid.uuid4(),
        transfer_id=transfer.id,
        event_kind="START",
        status="READY",
        payload={"event_kind": "START", "transfer_id": transfer.transfer_id},
    )
    audit = AuditLog(
        id=uuid.uuid4(),
        actor_user_id=user.id,
        action="FILE_TRANSFER_START",
        object_type="FILE_TRANSFER",
        object_id=transfer.id,
        result="SUCCESS",
        change_summary={"event_kind": "START", "transfer_id": transfer.transfer_id},
    )
    session.add_all([
        user,
        hospital,
        environment,
        instance,
        lease,
        transfer,
        outbox,
        audit,
    ])
    session.flush()
    setting = session.scalar(select(FileTransferSetting).where(FileTransferSetting.id == "global"))
    assert setting is not None
    setting.kill_switch_enabled = False
    setting.state_version = 17
    session.commit()
    return environment.id, lease.id, transfer.id


def _read_state(engine, environment_id, lease_id, transfer_id):
    with engine.connect() as connection:
        return {
            "version": connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one(),
            "setting": connection.execute(
                text(
                    "SELECT kill_switch_enabled, state_version "
                    "FROM file_transfer_settings WHERE id='global'"
                )
            ).one(),
            "environment": connection.execute(
                text(
                    "SELECT file_upload_enabled, file_download_enabled "
                    "FROM remote_environments WHERE id=:id"
                ),
                {"id": environment_id.bytes},
            ).one(),
            "lease": connection.execute(
                text(
                    "SELECT file_upload_enabled, file_download_enabled, transfer_directory_name "
                    "FROM workspace_leases WHERE id=:id"
                ),
                {"id": lease_id.bytes},
            ).one(),
            "transfer": connection.execute(
                text("SELECT status FROM file_transfer_records WHERE id=:id"),
                {"id": transfer_id.bytes},
            ).scalar_one(),
            "outbox": connection.execute(
                text("SELECT COUNT(*) FROM file_transfer_outbox WHERE transfer_id=:id"),
                {"id": transfer_id.bytes},
            ).scalar_one(),
            "audit": connection.execute(
                text("SELECT COUNT(*) FROM audit_logs WHERE object_id=:id"),
                {"id": transfer_id.bytes},
            ).scalar_one(),
        }


def test_mysql_0021_downgrade_reupgrade_retains_transfer_state_and_closes_admission() -> None:
    database_url = get_settings().database_url.get_secret_value()
    engine = create_engine(database_url, pool_pre_ping=True)
    if engine.dialect.name != "mysql":
        engine.dispose()
        pytest.skip("FE-012-05B migration proof requires MySQL")
    config = _config(database_url)
    try:
        command.upgrade(config, "head")
        with engine.connect() as connection:
            assert str(connection.execute(text("SELECT VERSION()" )).scalar_one()).startswith("8.4")
        with Session(engine) as session:
            environment_id, lease_id, transfer_id = _seed_transfer_state(session)
        command.downgrade(config, "20260827_0020")
        downgraded = _read_state(engine, environment_id, lease_id, transfer_id)
        assert downgraded["version"] == "20260827_0020"
        assert downgraded["setting"] == (1, 17)
        assert downgraded["environment"] == (0, 0)
        assert downgraded["lease"] == (0, 0, "fe01205bretainedopaque000000001")
        assert downgraded["transfer"] == "STARTED"
        assert downgraded["outbox"] == 1
        assert downgraded["audit"] == 1

        command.upgrade(config, "head")
        upgraded = _read_state(engine, environment_id, lease_id, transfer_id)
        assert upgraded["version"] == "20260901_0021"
        assert upgraded["setting"] == (1, 17)
        assert upgraded["environment"] == (0, 0)
        assert upgraded["lease"] == (0, 0, "fe01205bretainedopaque000000001")
        assert upgraded["transfer"] == "STARTED"
        assert upgraded["outbox"] == 1
        assert upgraded["audit"] == 1
        assert len(ScriptDirectory.from_config(config).get_heads()) == 1
        tables = set(inspect(engine).get_table_names())
        assert {"file_transfer_settings", "file_transfer_records", "file_transfer_outbox"} <= tables
    finally:
        engine.dispose()
        get_settings.cache_clear()
