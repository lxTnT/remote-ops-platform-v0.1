from __future__ import annotations

import os
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from alembic import command
from app.config import get_settings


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
        with engine.connect() as connection:
            assert (
                connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                == "0002_catalog_binding"
            )
    finally:
        engine.dispose()


def test_gateway_migration_upgrade_downgrade_and_reupgrade_on_sqlite(tmp_path, monkeypatch) -> None:
    database_url = f"sqlite:///{(tmp_path / 'gateway-migration.db').as_posix()}"
    config = _configure(database_url, monkeypatch)
    try:
        command.upgrade(config, "head")
        _assert_head(database_url)
        command.downgrade(config, "base")
        command.upgrade(config, "head")
        _assert_head(database_url)
    finally:
        get_settings.cache_clear()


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
    finally:
        engine.dispose()

    try:
        command.upgrade(config, "head")
        _assert_head(database_url)
        command.downgrade(config, "base")
        command.upgrade(config, "head")
        _assert_head(database_url)
    finally:
        get_settings.cache_clear()
