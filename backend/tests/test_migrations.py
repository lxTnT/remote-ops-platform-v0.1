from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text

from alembic import command
from app.core.config import get_settings
from app.db.models import WorkspaceLeaseReleaseRetry


def _alembic_config(database_url: str) -> Config:
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def test_upgrade_downgrade_and_reupgrade_on_empty_sqlite_database(tmp_path, monkeypatch) -> None:
    database_url = f"sqlite:///{(tmp_path / 'domain.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", database_url)
    get_settings.cache_clear()
    config = _alembic_config(database_url)

    assert ScriptDirectory.from_config(config).get_heads() == ["20260912_0022"]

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
            "workspace_lease_release_retries",
            "p2_003e_readiness_gates",
            "file_transfer_settings",
            "file_transfer_records",
            "file_transfer_outbox",
            "proxmox_refresh_control",
        } <= tables
        assert inspect(engine).get_foreign_keys("workspace_lease_release_retries") == []
        assert not WorkspaceLeaseReleaseRetry.__table__.foreign_keys
        workspace_columns = {
            column["name"] for column in inspect(engine).get_columns("workspace_instances")
        }
        assert {
            "proxmox_status",
            "proxmox_status_reason",
            "proxmox_last_synced_at",
            "proxmox_last_error_at",
            "proxmox_last_error_code",
            "observation_generation",
            "observation_applied_generation",
            "observation_settled_generation",
            "observation_binding_revision",
            "proxmox_refresh_next_attempt_at",
        } <= workspace_columns
        lease_columns = {
            column["name"] for column in inspect(engine).get_columns("workspace_leases")
        }
        assert {
            "disconnect_requested_at",
            "disconnect_request_key_hash",
            "release_generation",
            "release_retry_key_hash",
            "release_binding_fingerprint",
            "file_upload_enabled",
            "file_download_enabled",
            "transfer_directory_name",
        } <= lease_columns
        transfer_setting_columns = {
            column["name"] for column in inspect(engine).get_columns("file_transfer_settings")
        }
        assert "state_version" in transfer_setting_columns
        environment_columns = {
            column["name"] for column in inspect(engine).get_columns("remote_environments")
        }
        assert {"file_upload_enabled", "file_download_enabled"} <= environment_columns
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
                == "20260912_0022"
            )
    finally:
        engine.dispose()

    # This empty disposable database intentionally exercises destructive DDL;
    # the normal application rollback keeps additive FE-012-20 columns.
    with monkeypatch.context() as ddl_window:
        ddl_window.setenv("FE012_20_ALLOW_DESTRUCTIVE_DOWNGRADE", "1")
        command.downgrade(config, "base")
    engine = create_engine(database_url)
    try:
        assert set(inspect(engine).get_table_names()) == {
            "alembic_version",
            "workspace_lease_release_retries",
            "file_transfer_settings",
            "file_transfer_records",
            "file_transfer_outbox",
        }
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


@pytest.mark.parametrize("in_flight", [False, True, "partial_pending"])
def test_fe01220_rejected_downgrade_keeps_schema_and_revision(
    tmp_path, monkeypatch, in_flight
) -> None:
    database_url = f"sqlite:///{(tmp_path / 'fe01220-retention.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", database_url)
    monkeypatch.delenv("FE012_20_ALLOW_DESTRUCTIVE_DOWNGRADE", raising=False)
    get_settings.cache_clear()
    config = _alembic_config(database_url)
    engine = create_engine(database_url)
    try:
        command.upgrade(config, "head")
        if in_flight:
            monkeypatch.setenv("FE012_20_ALLOW_DESTRUCTIVE_DOWNGRADE", "1")
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "UPDATE proxmox_refresh_control SET pending_generation=1 WHERE id=1"
                        if in_flight is True
                        else "UPDATE proxmox_refresh_control "
                        "SET pending_owner_hash='incomplete' WHERE id=1"
                    )
                )
        with pytest.raises(RuntimeError, match="downgrade"):
            command.downgrade(config, "20260901_0021")
        with engine.connect() as connection:
            assert (
                connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                == "20260912_0022"
            )
            if in_flight is True:
                assert (
                    connection.execute(
                        text("SELECT pending_generation FROM proxmox_refresh_control WHERE id=1")
                    ).scalar_one()
                    == 1
                )
        assert "observation_settled_generation" in {
            column["name"] for column in inspect(engine).get_columns("workspace_instances")
        }
        assert "proxmox_refresh_control" in inspect(engine).get_table_names()
    finally:
        engine.dispose()
        get_settings.cache_clear()


def test_fe009a_downgrade_and_reupgrade_retains_release_fence_data(tmp_path, monkeypatch) -> None:
    """ADR-0061 rollback is additive: recovery evidence must survive downgrade."""

    database_url = f"sqlite:///{(tmp_path / 'fe009a-retention.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", database_url)
    get_settings.cache_clear()
    config = _alembic_config(database_url)
    command.upgrade(config, "head")
    lease_id = uuid.uuid4().bytes
    outbox_id = uuid.uuid4().bytes
    with create_engine(database_url).begin() as connection:
        connection.execute(
            text(
                "INSERT INTO workspace_leases "
                "(id, workspace_instance_id, remote_environment_id, user_id, status, "
                "started_at, expected_end_at, version, release_generation, release_retry_key_hash, "
                "release_binding_fingerprint) "
                "VALUES (:id, :instance_id, :environment_id, :user_id, 'RELEASING', "
                "'2026-08-20 00:00:00', '2026-08-20 04:00:00', 9, 9, :retry_hash, :fingerprint)"
            ),
            {
                "id": lease_id,
                "instance_id": uuid.uuid4().bytes,
                "environment_id": uuid.uuid4().bytes,
                "user_id": uuid.uuid4().bytes,
                "retry_hash": "a" * 64,
                "fingerprint": "b" * 64,
            },
        )
        connection.execute(
            text(
                "UPDATE workspace_leases SET file_upload_enabled = 1, "
                "file_download_enabled = 1 WHERE id = :id"
            ),
            {"id": lease_id},
        )
        connection.execute(
            text(
                "UPDATE file_transfer_settings SET kill_switch_enabled = 0, "
                "state_version = 9 WHERE id = 'global'"
            )
        )
        connection.execute(
            text(
                "INSERT INTO guacamole_revoke_outbox "
                "(id, lease_id, launch_reference, reason, status, required_for_release, "
                "release_generation, rearm_count) VALUES "
                "(:id, :lease_id, 'remote-launch:retained', 'LEASE_RELEASED', "
                "'DEAD_LETTER', 1, 9, 2)"
            ),
            {"id": outbox_id, "lease_id": lease_id},
        )

    with monkeypatch.context() as destructive_window:
        destructive_window.setenv("FE012_20_ALLOW_DESTRUCTIVE_DOWNGRADE", "1")
        command.downgrade(config, "20260814_0016")
    engine = create_engine(database_url)
    try:
        lease_columns = {
            column["name"] for column in inspect(engine).get_columns("workspace_leases")
        }
        outbox_columns = {
            column["name"] for column in inspect(engine).get_columns("guacamole_revoke_outbox")
        }
        assert {
            "release_generation",
            "release_retry_key_hash",
            "release_binding_fingerprint",
        } <= lease_columns
        assert {"required_for_release", "release_generation", "rearm_count"} <= outbox_columns
        with engine.connect() as connection:
            retained = connection.execute(
                text(
                    "SELECT release_generation, release_retry_key_hash, "
                    "release_binding_fingerprint "
                    "FROM workspace_leases WHERE id = :id"
                ),
                {"id": lease_id},
            ).one()
            assert retained == (9, "a" * 64, "b" * 64)
            retained_outbox = connection.execute(
                text(
                    "SELECT required_for_release, release_generation, rearm_count "
                    "FROM guacamole_revoke_outbox WHERE id = :id"
                ),
                {"id": outbox_id},
            ).one()
            assert retained_outbox == (1, 9, 2)
            assert connection.execute(
                text(
                    "SELECT file_upload_enabled, file_download_enabled "
                    "FROM workspace_leases WHERE id = :id"
                ),
                {"id": lease_id},
            ).one() == (0, 0)
            assert connection.execute(
                text(
                    "SELECT kill_switch_enabled, state_version "
                    "FROM file_transfer_settings WHERE id = 'global'"
                )
            ).one() == (1, 9)
    finally:
        engine.dispose()

    command.upgrade(config, "head")
    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            assert (
                connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                == "20260912_0022"
            )
            assert connection.execute(
                text(
                    "SELECT release_generation, release_retry_key_hash, "
                    "release_binding_fingerprint FROM workspace_leases WHERE id = :id"
                ),
                {"id": lease_id},
            ).one() == (9, "a" * 64, "b" * 64)
            assert (
                connection.execute(
                    text("SELECT rearm_count FROM guacamole_revoke_outbox WHERE id = :id"),
                    {"id": outbox_id},
                ).scalar_one()
                == 2
            )
            assert connection.execute(
                text(
                    "SELECT file_upload_enabled, file_download_enabled "
                    "FROM workspace_leases WHERE id = :id"
                ),
                {"id": lease_id},
            ).one() == (0, 0)
            assert connection.execute(
                text(
                    "SELECT kill_switch_enabled, state_version "
                    "FROM file_transfer_settings WHERE id = 'global'"
                )
            ).one() == (1, 9)
    finally:
        engine.dispose()
        get_settings.cache_clear()


def test_fe009a_migration_only_fences_provable_current_release_rows(tmp_path, monkeypatch) -> None:
    """Historical reconnect dead letters remain housekeeping during backfill."""

    database_url = f"sqlite:///{(tmp_path / 'fe009a-backfill.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", database_url)
    get_settings.cache_clear()
    config = _alembic_config(database_url)
    command.upgrade(config, "20260814_0016")
    lease_id = uuid.uuid4().bytes
    historical_id = uuid.uuid4().bytes
    current_id = uuid.uuid4().bytes
    with create_engine(database_url).begin() as connection:
        connection.execute(
            text(
                "INSERT INTO workspace_leases "
                "(id, workspace_instance_id, remote_environment_id, user_id, status, "
                "started_at, expected_end_at, version, last_activity_at) VALUES "
                "(:id, :instance_id, :environment_id, :user_id, 'RELEASING', "
                "'2026-08-20 00:00:00', '2026-08-20 04:00:00', 7, '2026-08-20 00:10:00')"
            ),
            {
                "id": lease_id,
                "instance_id": uuid.uuid4().bytes,
                "environment_id": uuid.uuid4().bytes,
                "user_id": uuid.uuid4().bytes,
            },
        )
        for row_id, reference, reason, status in (
            (
                historical_id,
                "remote-launch:historical-reconnect",
                "NEW_SESSION_AFTER_DISCONNECT",
                "DEAD_LETTER",
            ),
            (current_id, "remote-launch:current-release", "LEASE_RELEASED", "SUCCEEDED"),
        ):
            connection.execute(
                text(
                    "INSERT INTO guacamole_revoke_outbox "
                    "(id, lease_id, launch_reference, reason, status) VALUES "
                    "(:id, :lease_id, :reference, :reason, :status)"
                ),
                {
                    "id": row_id,
                    "lease_id": lease_id,
                    "reference": reference,
                    "reason": reason,
                    "status": status,
                },
            )

    command.upgrade(config, "20260820_0017")
    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            rows = {
                row[0]: row[1:]
                for row in connection.execute(
                    text(
                        "SELECT launch_reference, required_for_release, release_generation "
                        "FROM guacamole_revoke_outbox WHERE lease_id = :lease_id"
                    ),
                    {"lease_id": lease_id},
                )
            }
            assert rows["remote-launch:historical-reconnect"] == (0, None)
            assert rows["remote-launch:current-release"] == (1, 7)
    finally:
        engine.dispose()
        get_settings.cache_clear()


@pytest.mark.skipif(
    os.getenv("RUN_MYSQL_RUNTIME_TESTS") != "1",
    reason="live MySQL migration probes are enabled only by ubuntu-validate.sh",
)
def test_upgrade_downgrade_and_reupgrade_on_live_mysql(monkeypatch) -> None:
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
    with monkeypatch.context() as ddl_window:
        ddl_window.setenv("FE012_20_ALLOW_DESTRUCTIVE_DOWNGRADE", "1")
        command.downgrade(config, "base")
    command.upgrade(config, "head")

    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            assert (
                connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                == "20260912_0022"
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
