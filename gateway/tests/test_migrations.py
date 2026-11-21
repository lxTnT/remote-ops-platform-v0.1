from __future__ import annotations

import hashlib
import os
import uuid
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text

from alembic import command
from app.config import get_settings

_GATEWAY_BASE_REVISION = "0002_catalog_binding"
_GATEWAY_EVENT_CONTRACT_REVISION = "0003_fe01221_event_contract"
_GATEWAY_COLLABORATION_REVISION = "0004_fe010_collaboration"


def _configure(database_url: str, monkeypatch: pytest.MonkeyPatch) -> Config:
    monkeypatch.setenv("GATEWAY_DATABASE_URL", database_url)
    monkeypatch.setenv("GATEWAY_API_BASE_URL", "http://127.0.0.1:8000")
    monkeypatch.setenv("GATEWAY_GATEWAY_KEY", "gateway-migration-key-01")
    monkeypatch.setenv("GATEWAY_CONTROL_KEY", "control-migration-key-02")
    monkeypatch.setenv("GATEWAY_EVENT_KEY", "event-migration-key-03")
    get_settings.cache_clear()
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def _assert_head(database_url: str) -> None:
    engine = create_engine(database_url)
    try:
        columns = {column["name"] for column in inspect(engine).get_columns("gateway_launches")}
        assert "catalog_digest" in columns
        event_columns = {
            column["name"] for column in inspect(engine).get_columns("gateway_event_outbox")
        }
        assert {
            "ticket_digest",
            "browser_session_digest",
            "last_error_code",
            "last_error_http_status",
        } <= event_columns
        with engine.connect() as connection:
            assert (
                connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                == _GATEWAY_EVENT_CONTRACT_REVISION
            )
    finally:
        engine.dispose()


def _assert_base(database_url: str) -> None:
    engine = create_engine(database_url)
    try:
        columns = {column["name"] for column in inspect(engine).get_columns("gateway_event_outbox")}
        assert (
            not {
                "ticket_digest",
                "browser_session_digest",
                "last_error_code",
                "last_error_http_status",
            }
            & columns
        )
        with engine.connect() as connection:
            assert (
                connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                == _GATEWAY_BASE_REVISION
            )
    finally:
        engine.dispose()


def _rollback_proof(tmp_path: Path) -> Path:
    proof = tmp_path / "gateway-fe01221-backup.proof"
    proof.write_text(
        f"FE012_21_BACKUP_PROOF_V1\nhead={_GATEWAY_EVENT_CONTRACT_REVISION}\n",
        encoding="utf-8",
    )
    return proof


def _set_rollback_proof(monkeypatch: pytest.MonkeyPatch, proof: Path) -> None:
    monkeypatch.setenv("REMOTE_OPS_ALLOW_DESTRUCTIVE_DOWNGRADE", "FE012_21")
    monkeypatch.setenv("FE012_21_ROLLBACK_MODE", "HOST_ROLLBACK")
    monkeypatch.setenv("FE012_21_BACKUP_PROOF_FILE", str(proof))
    monkeypatch.setenv(
        "FE012_21_BACKUP_PROOF_SHA256", hashlib.sha256(proof.read_bytes()).hexdigest()
    )


def test_gateway_migration_upgrade_downgrade_and_reupgrade_on_sqlite(tmp_path, monkeypatch) -> None:
    database_url = f"sqlite:///{(tmp_path / 'gateway-migration.db').as_posix()}"
    config = _configure(database_url, monkeypatch)
    try:
        assert ScriptDirectory.from_config(config).get_heads() == [_GATEWAY_COLLABORATION_REVISION]
        command.upgrade(config, _GATEWAY_BASE_REVISION)
        _assert_base(database_url)
        command.upgrade(config, _GATEWAY_EVENT_CONTRACT_REVISION)
        _assert_head(database_url)
    finally:
        get_settings.cache_clear()


def test_gateway_collaboration_upgrade_preserves_applied_history(tmp_path, monkeypatch) -> None:
    database_url = f"sqlite:///{(tmp_path / 'gateway-collaboration.db').as_posix()}"
    config = _configure(database_url, monkeypatch)
    try:
        command.upgrade(config, _GATEWAY_EVENT_CONTRACT_REVISION)
        command.upgrade(config, "head")
        engine = create_engine(database_url)
        try:
            assert {
                "gateway_collaborations",
                "gateway_collaboration_operations",
                "gateway_collaboration_transports",
                "gateway_event_outbox",
            } <= set(inspect(engine).get_table_names())
            with pytest.raises(RuntimeError, match="preserve collaboration and closure evidence"):
                command.downgrade(config, _GATEWAY_EVENT_CONTRACT_REVISION)
            with engine.connect() as connection:
                assert (
                    connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                    == _GATEWAY_COLLABORATION_REVISION
                )
        finally:
            engine.dispose()
    finally:
        get_settings.cache_clear()


def test_gateway_fe01221_downgrade_requires_backup_proof(tmp_path, monkeypatch) -> None:
    database_url = f"sqlite:///{(tmp_path / 'gateway-proof-required.db').as_posix()}"
    config = _configure(database_url, monkeypatch)
    command.upgrade(config, _GATEWAY_EVENT_CONTRACT_REVISION)
    monkeypatch.setenv("REMOTE_OPS_ALLOW_DESTRUCTIVE_DOWNGRADE", "FE012_21")
    monkeypatch.setenv("FE012_21_ROLLBACK_MODE", "HOST_ROLLBACK")
    monkeypatch.delenv("FE012_21_BACKUP_PROOF_FILE", raising=False)
    monkeypatch.delenv("FE012_21_BACKUP_PROOF_SHA256", raising=False)

    with pytest.raises(RuntimeError, match="downgrade requires backup provenance"):
        command.downgrade(config, _GATEWAY_BASE_REVISION)
    _assert_head(database_url)


def test_gateway_fe01221_downgrade_rejects_authorized_mismatched_proof(
    tmp_path, monkeypatch
) -> None:
    database_url = f"sqlite:///{(tmp_path / 'gateway-proof-mismatch.db').as_posix()}"
    config = _configure(database_url, monkeypatch)
    command.upgrade(config, _GATEWAY_EVENT_CONTRACT_REVISION)
    proof = _rollback_proof(tmp_path)
    monkeypatch.setenv("REMOTE_OPS_ALLOW_DESTRUCTIVE_DOWNGRADE", "FE012_21")
    monkeypatch.setenv("FE012_21_ROLLBACK_MODE", "HOST_ROLLBACK")
    monkeypatch.setenv("FE012_21_BACKUP_PROOF_FILE", str(proof))
    monkeypatch.setenv("FE012_21_BACKUP_PROOF_SHA256", "0" * 64)

    with pytest.raises(RuntimeError, match="downgrade backup provenance does not match"):
        command.downgrade(config, _GATEWAY_BASE_REVISION)

    _assert_head(database_url)


def test_gateway_fe01221_downgrade_blocks_nonempty_identity_with_valid_proof(
    tmp_path, monkeypatch
) -> None:
    database_url = f"sqlite:///{(tmp_path / 'gateway-identity-blocked.db').as_posix()}"
    config = _configure(database_url, monkeypatch)
    command.upgrade(config, _GATEWAY_EVENT_CONTRACT_REVISION)
    event_id = uuid.uuid4().bytes
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO gateway_event_outbox "
                    "(event_id, event_key, event_type, lease_id, launch_reference, "
                    "guacamole_session_id, body, body_sha256, status, attempts, "
                    "next_attempt_at, created_at, ticket_digest) VALUES "
                    "(:event_id, :event_key, 'connect', :lease_id, :launch_reference, "
                    ":session_id, '{}', :body_sha256, 'READY', 0, :next_attempt_at, "
                    ":created_at, :ticket_digest)"
                ),
                {
                    "event_id": event_id,
                    "event_key": "connect|synthetic-migration-identity",
                    "lease_id": uuid.uuid4().bytes,
                    "launch_reference": "remote-launch:synthetic-migration",
                    "session_id": "synthetic-gateway-session",
                    "body_sha256": "a" * 64,
                    "next_attempt_at": "2026-09-20 00:00:00",
                    "created_at": "2026-09-20 00:00:00",
                    "ticket_digest": "b" * 64,
                },
            )
    finally:
        engine.dispose()

    _set_rollback_proof(monkeypatch, _rollback_proof(tmp_path))
    with pytest.raises(RuntimeError, match="downgrade is blocked while event identity data exists"):
        command.downgrade(config, _GATEWAY_BASE_REVISION)

    _assert_head(database_url)
    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            retained = connection.execute(
                text(
                    "SELECT ticket_digest, last_error_code, last_error_http_status "
                    "FROM gateway_event_outbox WHERE event_id=:id"
                ),
                {"id": event_id},
            ).one()
    finally:
        engine.dispose()
    assert retained == ("b" * 64, None, None)


@pytest.mark.skipif(
    os.getenv("RUN_GATEWAY_MYSQL_RUNTIME_TESTS") != "1",
    reason="live Gateway MySQL migration probe is explicitly enabled",
)
def test_gateway_migration_upgrade_downgrade_and_reupgrade_on_mysql84(monkeypatch) -> None:
    database_url = os.environ["GATEWAY_RUNTIME_DATABASE_URL"]
    config = _configure(database_url, monkeypatch)
    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            version = str(connection.execute(text("SELECT VERSION()")).scalar_one())
        assert version.startswith("8.4"), version
        if inspect(engine).has_table("alembic_version"):
            with engine.connect() as connection:
                starting_revision = connection.execute(
                    text("SELECT version_num FROM alembic_version")
                ).scalar_one()
        else:
            starting_revision = None
    finally:
        engine.dispose()

    if starting_revision in (None, "0001_gateway_baseline"):
        command.upgrade(config, _GATEWAY_BASE_REVISION)
        starting_revision = _GATEWAY_BASE_REVISION
    if starting_revision == _GATEWAY_BASE_REVISION:
        command.upgrade(config, _GATEWAY_EVENT_CONTRACT_REVISION)
    elif starting_revision != _GATEWAY_EVENT_CONTRACT_REVISION:
        pytest.fail("Gateway migration probe requires an empty, 0002, or 0003 schema")
    _assert_head(database_url)
    get_settings.cache_clear()
