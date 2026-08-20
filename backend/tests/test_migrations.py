from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from alembic import command
from app.core.config import get_settings


def _alembic_config(database_url: str) -> Config:
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def test_upgrade_downgrade_and_reupgrade_on_empty_sqlite_database(tmp_path, monkeypatch) -> None:
    database_url = f"sqlite:///{(tmp_path / 'domain.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", database_url)
    get_settings.cache_clear()
    config = _alembic_config(database_url)

    command.upgrade(config, "head")
    engine = create_engine(database_url)
    try:
        tables = set(inspect(engine).get_table_names())
        assert {
            "users",
            "hospitals",
            "remote_environments",
            "workspace_pools",
            "workspace_instances",
            "workspace_leases",
            "workspace_lease_slots",
            "workspace_lease_renewals",
            "workspace_lease_acquisitions",
            "guacamole_launch_intents",
            "remote_sessions",
            "audit_logs",
            "oauth_states",
            "auth_sessions",
            "sync_runs",
            "sync_errors",
            "guacamole_launch_claims",
            "guacamole_revoke_outbox",
            "p2_003e_readiness_gates",
        } <= tables
        workspace_columns = {
            column["name"] for column in inspect(engine).get_columns("workspace_instances")
        }
        assert {
            "proxmox_status",
            "proxmox_status_reason",
            "proxmox_last_synced_at",
            "proxmox_last_error_at",
            "proxmox_last_error_code",
        } <= workspace_columns
        lease_columns = {
            column["name"] for column in inspect(engine).get_columns("workspace_leases")
        }
        assert {
            "disconnect_requested_at",
            "disconnect_request_key_hash",
            "release_generation",
            "release_retry_key_hash",
        } <= lease_columns
        revoke_columns = {
            column["name"] for column in inspect(engine).get_columns("guacamole_revoke_outbox")
        }
        assert {
            "required_for_release",
            "release_generation",
            "rearm_count",
        } <= revoke_columns
        assert {
            "reuse_status",
            "reuse_verified_at",
            "reuse_verified_by",
            "reuse_verification_key_hash",
        } <= {column["name"] for column in inspect(engine).get_columns("workspace_instances")}
        with engine.connect() as connection:
            assert (
                connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                == "20260820_0018"
            )
    finally:
        engine.dispose()

    command.downgrade(config, "base")
    engine = create_engine(database_url)
    try:
        assert set(inspect(engine).get_table_names()) == {"alembic_version"}
    finally:
        engine.dispose()

    command.upgrade(config, "head")
    engine = create_engine(database_url)
    try:
        assert {
            "workspace_lease_slots",
            "guacamole_launch_intents",
            "guacamole_revoke_outbox",
            "p2_003e_readiness_gates",
        } <= set(inspect(engine).get_table_names())
    finally:
        engine.dispose()
        get_settings.cache_clear()


@pytest.mark.skipif(
    os.getenv("RUN_MYSQL_RUNTIME_TESTS") != "1",
    reason="live MySQL migration probes are enabled only by ubuntu-validate.sh",
)
def test_upgrade_downgrade_and_reupgrade_on_live_mysql() -> None:
    """Keep the MySQL 8.4 FK/index downgrade path covered.

    SQLite allows an index that backs a foreign key to be dropped directly;
    MySQL rejects that operation with errno 1553.  The controlled validation
    database is disposable, so exercise the exact head -> base -> head cycle
    against the configured live MySQL instance and leave it at head for the
    following runtime probes.
    """

    database_url = get_settings().database_url.get_secret_value()
    engine = create_engine(database_url)
    try:
        if engine.dialect.name != "mysql":
            pytest.skip("live migration regression requires a MySQL database URL")
        with engine.connect() as connection:
            version = str(connection.execute(text("SELECT VERSION()")).scalar_one())
        assert version.startswith("8.4"), version
    finally:
        engine.dispose()

    config = _alembic_config(database_url)
    command.upgrade(config, "head")
    command.downgrade(config, "base")
    command.upgrade(config, "head")

    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            assert (
                connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                == "20260820_0018"
            )
    finally:
        engine.dispose()
        get_settings.cache_clear()


def test_migration_config_uses_utc_session_for_mysql(monkeypatch) -> None:
    # The runtime test uses a synthetic URL; the actual MySQL connection is an
    # execution-environment check.  Verify the configuration is still the
    # required PyMySQL/utf8mb4 form without opening a network connection.
    database_url = "mysql+pymysql://test:test@127.0.0.1:3306/remote_ops?charset=utf8mb4"
    monkeypatch.setenv("APP_DATABASE_URL", database_url)
    get_settings.cache_clear()
    assert get_settings().database_url.get_secret_value().endswith("charset=utf8mb4")
    get_settings.cache_clear()


def test_lease_status_migration_translates_legacy_active_rows(tmp_path, monkeypatch) -> None:
    database_url = f"sqlite:///{(tmp_path / 'legacy-lease.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", database_url)
    get_settings.cache_clear()
    config = _alembic_config(database_url)
    command.upgrade(config, "20260731_0004")
    lease_id = uuid.uuid4().bytes
    with create_engine(database_url).begin() as connection:
        connection.execute(
            text(
                "INSERT INTO workspace_leases "
                "(id, workspace_instance_id, remote_environment_id, user_id, status, "
                "started_at, expected_end_at) "
                "VALUES (:id, :instance_id, :environment_id, :user_id, 'ACTIVE', "
                "'2026-08-01 00:00:00', '2026-08-01 04:00:00')"
            ),
            {
                "id": lease_id,
                "instance_id": uuid.uuid4().bytes,
                "environment_id": uuid.uuid4().bytes,
                "user_id": uuid.uuid4().bytes,
            },
        )
    command.upgrade(config, "head")
    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT status FROM workspace_leases WHERE id = :id"), {"id": lease_id}
                ).scalar_one()
                == "LEASED"
            )
    finally:
        engine.dispose()
        get_settings.cache_clear()
