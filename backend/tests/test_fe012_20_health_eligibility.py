"""Focused FE-012-20 health and conservative eligibility contracts."""

from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import text
from test_proxmox_adapter import _seed
from test_proxmox_adapter import proxmox_db as _proxmox_db

from app.db.models import (
    FileTransferRecord,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    ProxmoxRefreshControl,
    TransferDirection,
    TransferStatus,
    WorkspaceLease,
    WorkspaceLeaseStatus,
)
from app.tasks.proxmox_refresh_scheduler import (
    database_health_status,
    eligibility_reason,
    health_status,
)

proxmox_db = _proxmox_db


NOW = datetime(2026, 9, 12)


def _released_lease(session, operator, instance):
    instance = session.merge(instance)
    instance.guacamole_connection_id = "redacted-connection"
    lease = WorkspaceLease(
        workspace_instance_id=instance.id,
        remote_environment_id=instance.dedicated_environment_id,
        user_id=operator.id,
        status=WorkspaceLeaseStatus.RELEASED,
        started_at=NOW,
        expected_end_at=NOW,
        release_generation=1,
    )
    session.add(lease)
    session.flush()
    return instance, lease


def _ignore_sqlite_checks(session) -> None:
    session.execute(text("PRAGMA ignore_check_constraints = ON"))


def test_unknown_lease_state_fails_closed(proxmox_db):
    operator, _, instance = _seed(proxmox_db)
    with proxmox_db() as session:
        instance, lease = _released_lease(session, operator, instance)
        _ignore_sqlite_checks(session)
        session.execute(
            text("UPDATE workspace_leases SET status = 'UNKNOWN_LEASE' WHERE id = :lease_id"),
            {"lease_id": lease.id.bytes},
        )
        session.commit()
        assert eligibility_reason(session, instance, NOW) == "UNKNOWN_ACTIVITY_STATE"


def test_unknown_launch_intent_state_fails_closed(proxmox_db):
    operator, _, instance = _seed(proxmox_db)
    with proxmox_db() as session:
        instance, lease = _released_lease(session, operator, instance)
        intent = GuacamoleLaunchIntent(
            lease_id=lease.id,
            idempotency_key_hash="a" * 64,
            request_fingerprint="b" * 64,
            connection_id="redacted-connection",
            launch_reference=f"redacted-launch-{uuid4().hex}",
            status=GuacamoleLaunchIntentStatus.FAILED,
            expires_at=NOW + timedelta(seconds=30),
        )
        session.add(intent)
        session.flush()
        _ignore_sqlite_checks(session)
        session.execute(
            text("UPDATE guacamole_launch_intents SET status = 'UNKNOWN_INTENT' WHERE id = :id"),
            {"id": intent.id.bytes},
        )
        session.commit()
        assert eligibility_reason(session, instance, NOW) == "UNKNOWN_ACTIVITY_STATE"


def test_unknown_transfer_state_fails_closed(proxmox_db):
    operator, _, instance = _seed(proxmox_db)
    with proxmox_db() as session:
        instance, lease = _released_lease(session, operator, instance)
        transfer = FileTransferRecord(
            lease_id=lease.id,
            operator_id=operator.id,
            transfer_id=f"redacted-transfer-{uuid4().hex}",
            direction=TransferDirection.UPLOAD,
            status=TransferStatus.COMPLETED,
            extension="txt",
            file_name_digest="a" * 64,
            reason_code="COMPLETED",
        )
        session.add(transfer)
        session.flush()
        _ignore_sqlite_checks(session)
        session.execute(
            text("UPDATE file_transfer_records SET status = 'UNKNOWN_TRANSFER' WHERE id = :id"),
            {"id": transfer.id.bytes},
        )
        session.commit()
        assert eligibility_reason(session, instance, NOW) == "UNKNOWN_ACTIVITY_STATE"


def test_broken_lease_reference_fails_closed(proxmox_db):
    operator, _, instance = _seed(proxmox_db)
    with proxmox_db() as session:
        instance, lease = _released_lease(session, operator, instance)
        _ignore_sqlite_checks(session)
        session.execute(
            text("UPDATE workspace_leases SET user_id = :user_id WHERE id = :lease_id"),
            {"user_id": UUID(int=999).bytes, "lease_id": lease.id.bytes},
        )
        session.commit()
        assert eligibility_reason(session, instance, NOW) == "BROKEN_ACTIVITY_REFERENCE"


def _write_health(path: Path, *, mode: str = "ACTIVE", heartbeat: float = 100) -> None:
    path.write_text(
        f'{{"heartbeat": {heartbeat}, "mode": "{mode}"}}',
        encoding="utf-8",
    )


def test_health_requires_fresh_db_control_heartbeat_and_preserves_disabled_mode(
    proxmox_db, tmp_path
):
    path = tmp_path / "health.json"
    _write_health(path, mode="DISABLED")
    with proxmox_db() as session:
        session.add(
            ProxmoxRefreshControl(
                id=1,
                enabled=False,
                heartbeat_at=NOW,
            )
        )
        session.commit()
        assert health_status(path, wall_time=100, session=session, db_now=NOW)
        control = session.get(ProxmoxRefreshControl, 1)
        control.heartbeat_at = NOW - timedelta(seconds=46)
        session.commit()
        assert not health_status(path, wall_time=100, session=session, db_now=NOW)


def test_health_accepts_degraded_circuit_and_rejects_db_failure(tmp_path):
    path = tmp_path / "health.json"
    _write_health(path, mode="DEGRADED")

    class BrokenSession:
        def scalar(self, _query):
            raise RuntimeError("db unavailable")

    assert not health_status(path, wall_time=100, session=BrokenSession(), db_now=NOW)


def test_database_health_status_requires_control_row(proxmox_db):
    with proxmox_db() as session:
        assert not database_health_status(session, now=NOW)


def test_refresh_worker_healthcheck_allows_db_heartbeat_warmup():
    compose = Path(__file__).parents[2] / "deploy" / "p2-003" / "docker-compose.yml"
    text_value = compose.read_text(encoding="utf-8")
    start = text_value.index("  proxmox-refresh-worker:\n")
    end = text_value.index("\n  gateway-db:\n", start)
    block = text_value[start:end]
    assert "start_period: 45s" in block
