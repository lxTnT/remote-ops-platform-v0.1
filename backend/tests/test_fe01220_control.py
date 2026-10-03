from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import uuid
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine, event, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.db.base import Base
from app.db.models import (
    AuditLog,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    GuacamoleRevokeOutbox,
    ProxmoxRefreshControl,
    WorkspaceLease,
    WorkspaceLeaseStatus,
    utcnow,
)
from app.proxmox import control as control_module
from app.proxmox.control import (
    CONTROL_AUDIT_ACTION,
    CONTROL_OBJECT_TYPE,
    ControlError,
    ControlRequest,
    canonical_request_hash,
    execute,
    request_from_environment,
    status,
)
from app.tasks.proxmox_refresh_scheduler import _settle_only_settings, run_refresh_tick

ROOT = Path(__file__).resolve().parents[2]


def _request(
    action: str,
    *,
    operation_id: str | None = None,
    worker: str = "a" * 64,
    worker_state: str = "ENABLED",
) -> ControlRequest:
    reason = "ACTIVATION_BEGIN" if action == "enable" else "WINDOW_END"
    request = ControlRequest(
        action=action,
        reason=reason,
        operation_id=operation_id or str(uuid.uuid4()),
        request_hash="",
        source_commit="b" * 40,
        api_image_digest="sha256:" + "c" * 64,
        worker_container_id=worker,
        worker_env_state=worker_state,
        requested_enabled=action == "enable",
    )
    return ControlRequest(
        **{
            **request.__dict__,
            "request_hash": canonical_request_hash(request.canonical_fields()),
        }
    )


def _proof_request(
    request: ControlRequest,
    *,
    phase: str = "APPLY",
    preflight_ok: bool | None = None,
    preflight_worker_id: str = "NONE",
) -> ControlRequest:
    return ControlRequest(
        **{
            **request.__dict__,
            "phase": phase,
            "invocation_id": request.operation_id,
            "input_fingerprint": "d" * 64,
            "preflight_ok": (
                request.action == "enable" and phase == "APPLY"
                if preflight_ok is None
                else preflight_ok
            ),
            "preflight_worker_id": preflight_worker_id,
        }
    )


def _session() -> tuple[Session, object]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    session = Session(engine, expire_on_commit=False)
    session.add(ProxmoxRefreshControl(id=1, enabled=False))
    session.commit()
    return session, engine


def _alembic_config(database_url: str) -> Config:
    config = Config(str(ROOT / "backend" / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def test_request_hash_is_exact_sorted_utf8_json() -> None:
    fields = {
        "action": "enable",
        "api_image_digest": "sha256:" + "c" * 64,
        "hash_version": "proxmox-refresh-control-request-v1",
        "reason": "ACTIVATION_BEGIN",
        "requested_enabled": True,
        "source_commit": "b" * 40,
        "worker_container_id": "a" * 64,
        "worker_env_state": "ENABLED",
    }
    canonical = json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    assert canonical_request_hash(fields) == hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def test_enable_disable_replay_and_conflict_are_audited() -> None:
    session, engine = _session()
    try:
        enable = _request("enable")
        assert execute(session, enable).code == "CONTROL_CHANGED"
        assert execute(session, enable).code == "CONTROL_NOOP"
        conflict = _request("enable", operation_id=enable.operation_id, worker="f" * 64)
        assert execute(session, conflict).code == "CONTROL_REQUEST_CONFLICT"
        disable = _request("disable")
        assert execute(session, disable).code == "CONTROL_CHANGED"
        current = session.scalar(select(ProxmoxRefreshControl).where(ProxmoxRefreshControl.id == 1))
        assert current is not None and current.enabled is False
        audits = list(
            session.scalars(
                select(AuditLog).where(
                    AuditLog.action == CONTROL_AUDIT_ACTION,
                    AuditLog.object_type == CONTROL_OBJECT_TYPE,
                )
            )
        )
        assert len(audits) == 4
        assert all(a.actor_user_id is None and a.source_ip is None for a in audits)
    finally:
        session.close()
        engine.dispose()


def test_enable_fails_closed_on_activity_but_disable_preserves_pending_tuple() -> None:
    session, engine = _session()
    try:
        control = session.get(ProxmoxRefreshControl, 1)
        assert control is not None
        control.pending_generation = 4
        control.pending_instance_id = uuid.uuid4()
        control.pending_owner_hash = "d" * 64
        control.pending_binding_revision = 7
        control.pending_binding_hash = "e" * 64
        control.pending_deadline = utcnow() + timedelta(seconds=30)
        session.commit()
        assert execute(session, _request("enable")).code == "CONTROL_REJECTED"
        assert execute(session, _request("disable")).code == "CONTROL_NOOP"
        preserved = session.get(ProxmoxRefreshControl, 1)
        assert preserved is not None
        assert preserved.pending_generation == 4
        assert preserved.pending_owner_hash == "d" * 64
        assert preserved.enabled is False
    finally:
        session.close()
        engine.dispose()


def test_enable_rejects_connected_launch_intent() -> None:
    session, engine = _session()
    try:
        session.add(
            GuacamoleLaunchIntent(
                lease_id=uuid.uuid4(),
                idempotency_key_hash="a" * 64,
                request_fingerprint="b" * 64,
                connection_id="synthetic-connection",
                launch_reference="synthetic-connected-launch",
                status=GuacamoleLaunchIntentStatus.CONNECTED,
                expires_at=utcnow() + timedelta(minutes=5),
            )
        )
        session.commit()
        result = execute(session, _request("enable"))
        assert result.code == "CONTROL_REJECTED"
        control = session.get(ProxmoxRefreshControl, 1)
        assert control is not None and control.enabled is False
    finally:
        session.close()
        engine.dispose()


def test_historical_non_required_revoke_does_not_block_enable() -> None:
    session, engine = _session()
    try:
        session.add(
            GuacamoleRevokeOutbox(
                lease_id=uuid.uuid4(),
                launch_reference="synthetic-historical-revoke",
                reason="HISTORICAL",
                status="DEAD_LETTER",
                required_for_release=False,
                release_generation=None,
            )
        )
        session.commit()
        assert execute(session, _request("enable")).code == "CONTROL_CHANGED"
    finally:
        session.close()
        engine.dispose()


def test_current_required_dead_letter_revoke_blocks_enable() -> None:
    session, engine = _session()
    try:
        lease_id = uuid.uuid4()
        started_at = utcnow()
        session.add(
            WorkspaceLease(
                id=lease_id,
                workspace_instance_id=uuid.uuid4(),
                remote_environment_id=uuid.uuid4(),
                user_id=uuid.uuid4(),
                status=WorkspaceLeaseStatus.RELEASED,
                started_at=started_at,
                expected_end_at=started_at + timedelta(minutes=5),
                release_generation=7,
            )
        )
        session.add(
            GuacamoleRevokeOutbox(
                lease_id=lease_id,
                launch_reference="synthetic-current-revoke",
                reason="CURRENT",
                status="DEAD_LETTER",
                required_for_release=True,
                release_generation=7,
            )
        )
        session.commit()
        assert execute(session, _request("enable")).code == "CONTROL_REJECTED"
    finally:
        session.close()
        engine.dispose()


def test_environment_request_requires_wrapper_attestation(monkeypatch) -> None:
    request = _proof_request(_request("enable"))
    fields = {
        "REMOTE_OPS_CONTROL_OPERATION_ID": request.operation_id,
        "REMOTE_OPS_CONTROL_REQUEST_HASH": request.request_hash,
        "REMOTE_OPS_CONTROL_SOURCE_COMMIT": request.source_commit,
        "REMOTE_OPS_CONTROL_API_IMAGE_DIGEST": request.api_image_digest,
        "REMOTE_OPS_CONTROL_WORKER_CONTAINER_ID": request.worker_container_id,
        "REMOTE_OPS_CONTROL_WORKER_ENV_STATE": request.worker_env_state,
        "REMOTE_OPS_CONTROL_PHASE": request.phase,
        "REMOTE_OPS_CONTROL_INVOCATION_ID": request.invocation_id,
        "REMOTE_OPS_CONTROL_INPUT_FINGERPRINT": request.input_fingerprint,
        "REMOTE_OPS_CONTROL_PREFLIGHT_OK": str(request.preflight_ok).lower(),
        "REMOTE_OPS_CONTROL_PREFLIGHT_WORKER_ID": request.preflight_worker_id,
    }
    for key, value in fields.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("REMOTE_OPS_CONTROL_ATTESTATION_PATH", raising=False)
    with pytest.raises(ControlError, match="CONTROL_ATTESTATION") as error:
            request_from_environment("enable", "ACTIVATION_BEGIN", expected_phase="APPLY")
    assert error.value.code == "CONTROL_ATTESTATION_REQUIRED"


def test_environment_request_accepts_matching_wrapper_attestation(tmp_path, monkeypatch) -> None:
    request = _proof_request(_request("enable"))
    fields = {
        "REMOTE_OPS_CONTROL_OPERATION_ID": request.operation_id,
        "REMOTE_OPS_CONTROL_REQUEST_HASH": request.request_hash,
        "REMOTE_OPS_CONTROL_SOURCE_COMMIT": request.source_commit,
        "REMOTE_OPS_CONTROL_API_IMAGE_DIGEST": request.api_image_digest,
        "REMOTE_OPS_CONTROL_WORKER_CONTAINER_ID": request.worker_container_id,
        "REMOTE_OPS_CONTROL_WORKER_ENV_STATE": request.worker_env_state,
        "REMOTE_OPS_CONTROL_PHASE": request.phase,
        "REMOTE_OPS_CONTROL_INVOCATION_ID": request.invocation_id,
        "REMOTE_OPS_CONTROL_INPUT_FINGERPRINT": request.input_fingerprint,
        "REMOTE_OPS_CONTROL_PREFLIGHT_OK": str(request.preflight_ok).lower(),
        "REMOTE_OPS_CONTROL_PREFLIGHT_WORKER_ID": request.preflight_worker_id,
    }
    for key, value in fields.items():
        monkeypatch.setenv(key, value)
    attestation_path = tmp_path / "attestation"
    lock_path = tmp_path / "control.lock"
    lock_path.write_text("", encoding="utf-8")
    lock_path.chmod(0o600)
    monkeypatch.setattr(control_module, "CONTROL_ATTESTATION_PATH", str(attestation_path))
    monkeypatch.setattr(control_module, "CONTROL_LOCK_PATH", str(lock_path))
    lock_metadata = lock_path.stat()
    payload = control_module._attestation_payload(
        request, lock_inode=f"{lock_metadata.st_dev}:{lock_metadata.st_ino}"
    )
    payload["attestation_hash"] = control_module._attestation_hash(payload)
    attestation_path.write_text(json.dumps(payload), encoding="utf-8")
    attestation_path.chmod(0o600)
    monkeypatch.setenv("REMOTE_OPS_CONTROL_ATTESTATION_PATH", str(attestation_path))
    restored = request_from_environment(
        "enable", "ACTIVATION_BEGIN", expected_phase="APPLY"
    )
    assert restored == request


def test_v2_phase_binding_and_unknown_disable_identity_are_strict() -> None:
    old_worker = "f" * 64
    preflight = _proof_request(
        _request("enable", worker=old_worker, worker_state="DISABLED"),
        phase="PREFLIGHT",
        preflight_ok=False,
        preflight_worker_id=old_worker,
    )
    control_module.validate_request(preflight)
    with pytest.raises(ControlError, match="CONTROL_ATTESTATION_INVALID"):
        control_module.validate_request(
            ControlRequest(
                **{**preflight.__dict__, "invocation_id": str(uuid.uuid4())}
            )
        )
    with pytest.raises(ControlError, match="CONTROL_ATTESTATION_INVALID"):
        control_module.validate_request(
            ControlRequest(
                **{**preflight.__dict__, "input_fingerprint": "not-a-hash"}
            )
        )

    unknown_disable = _proof_request(
        _request("disable", worker="UNKNOWN", worker_state="UNKNOWN"),
        preflight_ok=False,
    )
    control_module.validate_request(unknown_disable)
    with pytest.raises(ControlError, match="CONTROL_PRECONDITION_CHANGED"):
        control_module.validate_request(
            _proof_request(
                _request("enable", worker="UNKNOWN", worker_state="UNKNOWN")
            )
        )


def test_disable_readback_ignores_malformed_tuple_and_drain_fails_closed() -> None:
    session, engine = _session()
    try:
        control = session.get(ProxmoxRefreshControl, 1)
        assert control is not None
        control.owner_hash = "malformed"
        control.pending_instance_id = uuid.uuid4()
        control.pending_generation = 2
        session.commit()

        assert control_module.read_fence(session) is False
        with pytest.raises(ControlError, match="CONTROL_STATE_UNAVAILABLE"):
            status(session)
        fence_state, drain_state = control_module.drain_snapshot(
            session,
            worker_container_id="NONE",
            worker_env_state="STOPPED",
        )
        assert (fence_state, drain_state) == ("CONFIRMED_FALSE", "BLOCKED")

        control = session.get(ProxmoxRefreshControl, 1)
        assert control is not None
        control.owner_hash = None
        control.pending_instance_id = None
        control.pending_generation = None
        control.time_block = True
        session.commit()
        assert control_module.drain_snapshot(
            session,
            worker_container_id="UNKNOWN",
            worker_env_state="UNKNOWN",
        ) == ("CONFIRMED_FALSE", "BLOCKED")
        assert control_module.drain_snapshot(
            session,
            worker_container_id="a" * 64,
            worker_env_state="ENABLED",
        ) == ("CONFIRMED_FALSE", "BLOCKED")
    finally:
        session.close()
        engine.dispose()


def test_rejected_request_replay_stays_rejected_after_the_blocker_clears() -> None:
    session, engine = _session()
    try:
        control = session.get(ProxmoxRefreshControl, 1)
        assert control is not None
        control.owner_hash = "e" * 64
        control.claim_until = utcnow() + timedelta(minutes=1)
        session.commit()

        request = _request("enable")
        first = execute(session, request)
        assert first.code == "CONTROL_REJECTED"

        control = session.get(ProxmoxRefreshControl, 1)
        assert control is not None
        control.owner_hash = None
        control.claim_until = None
        session.commit()

        replay = execute(session, request)
        assert replay.code == "CONTROL_REJECTED"
        assert replay.result == "REJECTED"
        current = session.get(ProxmoxRefreshControl, 1)
        assert current is not None and current.enabled is False
    finally:
        session.close()
        engine.dispose()


@pytest.mark.parametrize(
    ("summary_key", "changed_value"),
    [
        ("source_commit", "f" * 40),
        ("api_image_digest", "sha256:" + "f" * 64),
        ("worker_container_id", "f" * 64),
        ("worker_env_state", "STOPPED"),
        ("service_actor", "OTHER_ACTOR"),
        ("hash_version", "proxmox-refresh-control-request-v0"),
    ],
)
def test_success_replay_checks_each_bound_audit_field(
    summary_key: str, changed_value: str
) -> None:
    session, engine = _session()
    try:
        request = _request("enable")
        assert execute(session, request).code == "CONTROL_CHANGED"
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.action == CONTROL_AUDIT_ACTION,
                AuditLog.object_type == CONTROL_OBJECT_TYPE,
            )
        )
        assert audit is not None
        changed = dict(audit.change_summary)
        changed[summary_key] = changed_value
        audit.change_summary = changed
        session.commit()

        assert control_module._same_request_audit(audit, request) is False
        replay = execute(session, request)
        assert replay.code != "CONTROL_NOOP"
    finally:
        session.close()
        engine.dispose()


def test_drain_fails_closed_on_non_boolean_control_bits(monkeypatch) -> None:
    session, engine = _session()
    try:
        monkeypatch.setattr(
            control_module,
            "locked_control",
            lambda _session: SimpleNamespace(enabled=None, time_block=False),
        )
        with pytest.raises(ControlError, match="CONTROL_STATE_UNAVAILABLE"):
            control_module.drain_snapshot(
                session,
                worker_container_id="NONE",
                worker_env_state="STOPPED",
            )
        assert execute(session, _request("disable")).code == "CONTROL_STATE_UNAVAILABLE"
        with pytest.raises(ControlError, match="CONTROL_STATE_UNAVAILABLE"):
            status(session, activation_preflight=True)
    finally:
        session.close()
        engine.dispose()


def test_schema_check_requires_exact_backend_head_and_columns() -> None:
    session, engine = _session()
    try:
        session.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
        session.execute(
            text("INSERT INTO alembic_version (version_num) VALUES ('20260913_0023')")
        )
        session.commit()
        with pytest.raises(ControlError, match="CONTROL_SCHEMA_UNAVAILABLE"):
            control_module.require_control_schema(session)

        session.execute(text("DELETE FROM alembic_version"))
        session.execute(text("INSERT INTO alembic_version (version_num) VALUES ('later_head')"))
        session.commit()
        with pytest.raises(ControlError, match="CONTROL_SCHEMA_UNAVAILABLE"):
            control_module.require_schema_0023(session)
    finally:
        session.close()
        engine.dispose()


def test_drain_phase_cannot_write_control_or_audit() -> None:
    session, engine = _session()
    try:
        before = list(session.scalars(select(AuditLog)))
        result = execute(
            session,
            _proof_request(
                _request("disable"),
                phase="DRAIN",
                preflight_ok=False,
            ),
        )
        assert result.code == "CONTROL_ATTESTATION_INVALID"
        control = session.get(ProxmoxRefreshControl, 1)
        assert control is not None and control.enabled is False
        assert list(session.scalars(select(AuditLog))) == before
    finally:
        session.close()
        engine.dispose()


def test_status_is_redacted_and_control_module_has_no_pve_provider_path() -> None:
    session, engine = _session()
    try:
        values = status(session).values
        assert set(values) == {
            "schema_ok",
            "db_time_ok",
            "enabled",
            "time_block",
            "owner_present",
            "claim_active",
            "pending_present",
            "circuit_active",
            "consecutive_failures",
            "heartbeat_age_seconds",
            "pending_deadline_age_seconds",
            "last_control_result",
            "last_control_reason",
        }
        assert all("hash" not in key and "uuid" not in key for key in values)
    finally:
        session.close()
        engine.dispose()
    control_text = (ROOT / "backend" / "app" / "proxmox" / "control.py").read_text(encoding="utf-8")
    assert "HttpProxmoxProvider" not in control_text
    assert "proxmox_api_token" not in control_text


def test_settle_only_settings_and_tick_are_database_only(monkeypatch) -> None:
    monkeypatch.setenv("APP_DATABASE_URL", "sqlite://")
    monkeypatch.delenv("APP_PROXMOX_API_TOKEN", raising=False)
    monkeypatch.delenv("APP_PROXMOX_CA_CERT_FILE", raising=False)
    settings = _settle_only_settings()
    assert not hasattr(settings, "proxmox_api_token")
    assert not hasattr(settings, "proxmox_ca_cert_file")

    session, engine = _session()
    try:

        class ExplodingProvider:
            _settings = settings

            def get_vm_status(self, *args, **kwargs):  # pragma: no cover - must never run
                raise AssertionError("settle-only must not call PVE")

        result = run_refresh_tick(
            session,
            ExplodingProvider(),
            settings=settings,
            owner="f" * 64,
            settle_only=True,
        )
        assert result.mode == "SETTLED_ONLY"
    finally:
        session.close()
        engine.dispose()


def test_commit_unknown_is_not_retried(monkeypatch) -> None:
    session, engine = _session()
    try:

        def unknown_commit() -> None:
            raise OperationalError("COMMIT_UNKNOWN", {}, RuntimeError("connection lost"))

        monkeypatch.setattr(session, "commit", unknown_commit)
        result = execute(session, _request("enable"))
        assert result.code == "CONTROL_COMMIT_UNKNOWN"
    finally:
        session.close()
        engine.dispose()


def test_disable_commit_success_then_raise_preserves_owner_without_retry(monkeypatch) -> None:
    session, engine = _session()
    try:
        owner_hash = "f" * 64
        control = session.get(ProxmoxRefreshControl, 1)
        assert control is not None
        control.enabled = True
        control.owner_hash = owner_hash
        control.claim_until = utcnow() + timedelta(minutes=1)
        session.commit()

        original_commit = session.commit
        commit_calls = 0

        def commit_then_lose_ack() -> None:
            nonlocal commit_calls
            commit_calls += 1
            original_commit()
            raise RuntimeError("commit acknowledgement lost")

        monkeypatch.setattr(session, "commit", commit_then_lose_ack)
        result = execute(session, _request("disable"))

        assert result.code == "CONTROL_COMMIT_UNKNOWN"
        assert result.drain_owner_hash == owner_hash
        assert commit_calls == 1
        current = session.get(ProxmoxRefreshControl, 1)
        assert current is not None and current.enabled is False
        assert session.scalar(
            select(AuditLog).where(
                AuditLog.action == CONTROL_AUDIT_ACTION,
                AuditLog.object_type == CONTROL_OBJECT_TYPE,
            )
        ) is not None
    finally:
        session.close()
        engine.dispose()


def test_disable_precommit_failure_does_not_export_owner_attestation(monkeypatch) -> None:
    session, engine = _session()
    try:
        control = session.get(ProxmoxRefreshControl, 1)
        assert control is not None
        control.enabled = True
        control.owner_hash = "a" * 64
        control.claim_until = utcnow() + timedelta(minutes=1)
        session.commit()

        def failed_flush() -> None:
            raise OperationalError("PRECOMMIT", {}, RuntimeError("flush failed"))

        monkeypatch.setattr(session, "flush", failed_flush)
        result = execute(session, _request("disable"))

        assert result.code == "CONTROL_STATE_UNAVAILABLE"
        assert result.drain_owner_hash is None
        current = session.get(ProxmoxRefreshControl, 1)
        assert current is not None and current.enabled is True
    finally:
        session.close()
        engine.dispose()


def test_non_sql_exception_after_commit_start_remains_unknown(monkeypatch) -> None:
    session, engine = _session()
    try:
        def unknown_commit() -> None:
            raise RuntimeError("commit transport failed")

        original_rollback = session.rollback
        rollback_calls = 0

        def rollback_then_fail() -> None:
            nonlocal rollback_calls
            rollback_calls += 1
            if rollback_calls == 1:
                original_rollback()
            else:
                raise RuntimeError("rollback failed")

        monkeypatch.setattr(session, "commit", unknown_commit)
        monkeypatch.setattr(session, "rollback", rollback_then_fail)
        result = execute(session, _request("enable"))
        assert result.code == "CONTROL_COMMIT_UNKNOWN"
    finally:
        if "original_rollback" in locals():
            monkeypatch.setattr(session, "rollback", original_rollback)
        session.close()
        engine.dispose()


def test_precommit_database_error_is_state_unavailable(monkeypatch) -> None:
    session, engine = _session()
    try:

        def failed_flush() -> None:
            raise OperationalError("PRECOMMIT", {}, RuntimeError("query failed"))

        monkeypatch.setattr(session, "flush", failed_flush)
        result = execute(session, _request("enable"))
        assert result.code == "CONTROL_STATE_UNAVAILABLE"
    finally:
        session.close()
        engine.dispose()


@pytest.fixture
def mysql_control_factory(monkeypatch):
    """Own and clean up one explicitly disposable, initially empty MySQL schema."""

    if os.name == "nt":
        pytest.skip("MySQL 8.4 asset is a controlled Linux-only window")
    if os.getenv("RUN_FE01220_MYSQL") != "1":
        pytest.skip("RUN_FE01220_MYSQL=1 is required for the controlled window")
    if os.getenv("FE01220_MYSQL_DISPOSABLE") != "1":
        pytest.skip("FE01220_MYSQL_DISPOSABLE=1 is required for schema ownership")
    raw = os.getenv("FE01220_MYSQL_URL")
    if not raw:
        pytest.skip("FE01220_MYSQL_URL is required for the controlled window")
    url = make_url(raw)
    assert url.get_backend_name() == "mysql"
    assert re.fullmatch(r"fe01220_test_[a-z0-9_]+", url.database or "")
    engine = create_engine(raw, isolation_level="READ COMMITTED", pool_pre_ping=True)
    owned = False
    try:
        with engine.connect() as connection:
            version = str(connection.exec_driver_sql("SELECT VERSION()").scalar_one())
            assert version.startswith("8.4.")
            assert not inspect(connection).get_table_names()
        config = _alembic_config(raw)
        config.set_main_option("script_location", str(ROOT / "backend" / "alembic"))
        assert ScriptDirectory.from_config(config).get_heads() == ["20261003_0024"]
        owned = True
        command.upgrade(config, "20261003_0024")
        monkeypatch.setenv("APP_DATABASE_URL", raw)
        yield sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    finally:
        if owned:
            Base.metadata.drop_all(engine)
            with engine.begin() as connection:
                connection.execute(text("DROP TABLE IF EXISTS alembic_version"))
        engine.dispose()


def _assert_m1_migration_seed(session: Session) -> None:
    # Intermediate 0022/0023 fixtures are deliberately not queried with the new 0024 ORM.
    controls = list(
        session.execute(select(ProxmoxRefreshControl.id, ProxmoxRefreshControl.enabled))
    )
    assert len(controls) == 1
    assert controls[0].id == 1
    assert controls[0].enabled is False


def _m1_migration_seed_engine() -> Engine:
    engine = create_engine("sqlite://")
    revision = ScriptDirectory.from_config(_alembic_config("sqlite://")).get_revision(
        "20260912_0022"
    )
    assert revision is not None
    migration = revision.module
    with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
        migration._create_control_table(guard=migration._DDLGuard(connection))
    return engine


def test_m1_migration_seed_is_read_only_and_old_insert_conflicts() -> None:
    engine = _m1_migration_seed_engine()
    statements: list[str] = []

    def record_statement(_connection, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    try:
        with Session(engine) as session:
            event.listen(engine, "before_cursor_execute", record_statement)
            try:
                _assert_m1_migration_seed(session)
            finally:
                event.remove(engine, "before_cursor_execute", record_statement)
            assert statements and all(
                sql.lstrip().upper().startswith("SELECT") for sql in statements
            )
            assert not session.new and not session.dirty and not session.deleted
        with Session(engine) as old_setup:
            with pytest.raises(IntegrityError):
                old_setup.execute(
                    text("INSERT INTO proxmox_refresh_control (id,enabled) VALUES (1,0)")
                )
            old_setup.rollback()
            _assert_m1_migration_seed(old_setup)
    finally:
        engine.dispose()


@pytest.mark.parametrize("invalid_state", ["missing", "enabled"])
def test_m1_migration_seed_rejects_invalid_initial_state(invalid_state: str) -> None:
    engine = _m1_migration_seed_engine()
    try:
        # Local SQLite fault setup only; the M1 assertion must never repair either state.
        with engine.begin() as connection:
            if invalid_state == "missing":
                connection.execute(text("DELETE FROM proxmox_refresh_control"))
            else:
                connection.execute(
                    text("UPDATE proxmox_refresh_control SET enabled = 1 WHERE id = 1")
                )
        with Session(engine) as session, pytest.raises(AssertionError):
            _assert_m1_migration_seed(session)
        with engine.connect() as connection:
            observed = connection.execute(
                text("SELECT id,enabled FROM proxmox_refresh_control")
            ).all()
            assert observed == ([] if invalid_state == "missing" else [(1, 1)])
    finally:
        engine.dispose()


def test_mysql84_versioned_control_concurrency_asset(mysql_control_factory) -> None:
    factory = mysql_control_factory
    with factory() as setup:
        _assert_m1_migration_seed(setup)
    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    errors: list[str] = []

    def worker() -> None:
        try:
            with factory() as session:
                barrier.wait(timeout=20)
                outcomes.append(execute(session, _request("enable")).code)
        except BaseException as error:  # pragma: no cover - assertion below reports it
            errors.append(repr(error))

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert not any(thread.is_alive() for thread in threads)
    assert not errors
    assert sorted(outcomes) == ["CONTROL_ALREADY_ENABLED", "CONTROL_CHANGED"]

    barrier = threading.Barrier(2)
    outcomes = []
    errors = []

    def disable_worker() -> None:
        try:
            with factory() as session:
                barrier.wait(timeout=20)
                outcomes.append(execute(session, _request("disable")).code)
        except BaseException as error:  # pragma: no cover - assertion below reports it
            errors.append(repr(error))

    threads = [threading.Thread(target=disable_worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert not any(thread.is_alive() for thread in threads)
    assert not errors
    assert sorted(outcomes) == ["CONTROL_CHANGED", "CONTROL_NOOP"]
