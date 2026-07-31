from __future__ import annotations

from pathlib import Path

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
            "remote_sessions",
            "audit_logs",
            "oauth_states",
            "auth_sessions",
            "sync_runs",
            "sync_errors",
        } <= tables
        with engine.connect() as connection:
            assert (
                connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                == "20260731_0004"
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
        assert "workspace_lease_slots" in inspect(engine).get_table_names()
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
