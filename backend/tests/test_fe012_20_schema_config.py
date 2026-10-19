from __future__ import annotations

from pathlib import Path

import pytest
from alembic.config import Config
from pydantic import ValidationError
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session

from alembic import command
from app.core.config import (
    ProxmoxRefreshSettings,
    get_proxmox_refresh_settings,
    get_settings,
)
from app.db.models import ProxmoxRefreshControl, WorkspaceInstance
from app.proxmox.control import require_schema_0023

ROOT = Path(__file__).resolve().parents[2]


def _alembic_config(database_url: str) -> Config:
    config = Config(str(ROOT / "backend" / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def test_proxmox_refresh_schema_exposes_exact_observation_fields_and_indexes() -> None:
    columns = set(WorkspaceInstance.__table__.columns.keys())
    assert {
        "observation_generation",
        "observation_applied_generation",
        "observation_binding_revision",
        "observation_settled_generation",
        "observation_started_at",
        "observation_received_at",
        "observation_deadline_at",
        "observation_binding_hash",
        "proxmox_refresh_claim_hash",
        "proxmox_refresh_claim_until",
        "proxmox_refresh_next_attempt_at",
        "proxmox_refresh_failure_count",
        "observation_result",
    } <= columns
    assert {"proxmox_refresh_control"} == {ProxmoxRefreshControl.__tablename__}
    index_columns = {tuple(index.columns.keys()) for index in WorkspaceInstance.__table__.indexes}
    assert {
        ("status", "reuse_status", "id"),
        ("proxmox_refresh_next_attempt_at", "id"),
    } <= index_columns


def test_proxmox_refresh_settings_defaults_and_relationships() -> None:
    settings = ProxmoxRefreshSettings(_env_file=None, database_url="sqlite://")
    assert settings.proxmox_background_refresh_enabled is False
    assert settings.proxmox_background_refresh_target_seconds == 300
    assert settings.proxmox_snapshot_max_age_seconds == 900
    assert settings.proxmox_background_refresh_lead_seconds == 120
    assert settings.proxmox_background_refresh_interval_seconds == 15
    assert settings.proxmox_background_refresh_concurrency == 1

    with pytest.raises(ValidationError, match="target.*TTL|TTL.*target"):
        ProxmoxRefreshSettings(
            _env_file=None,
            database_url="sqlite://",
            proxmox_background_refresh_target_seconds=600,
            proxmox_background_refresh_lead_seconds=600,
        )
    with pytest.raises(ValidationError, match="concurrency"):
        ProxmoxRefreshSettings(
            _env_file=None,
            database_url="sqlite://",
            proxmox_background_refresh_concurrency=2,
        )


def test_proxmox_refresh_settings_cache_is_independent_from_global_settings(monkeypatch) -> None:
    monkeypatch.setenv("APP_DATABASE_URL", "sqlite://")
    monkeypatch.setenv("APP_PROXMOX_BACKGROUND_REFRESH_ENABLED", "true")
    get_proxmox_refresh_settings.cache_clear()
    try:
        settings = get_proxmox_refresh_settings()
        assert settings.proxmox_background_refresh_enabled is True
        assert not hasattr(settings, "feishu_app_secret")
    finally:
        get_proxmox_refresh_settings.cache_clear()
        monkeypatch.delenv("APP_PROXMOX_BACKGROUND_REFRESH_ENABLED", raising=False)


def test_fe012_20_migration_creates_control_and_observation_columns(tmp_path, monkeypatch) -> None:
    database_url = f"sqlite:///{(tmp_path / 'fe012-20.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", database_url)
    get_settings.cache_clear()
    try:
        command.upgrade(_alembic_config(database_url), "head")
    finally:
        get_settings.cache_clear()
    engine = create_engine(database_url)
    try:
        inspector = inspect(engine)
        with engine.connect() as connection:
            assert connection.exec_driver_sql(
                "SELECT version_num FROM alembic_version"
            ).scalar_one() == "20261019_0026"
        assert "proxmox_refresh_control" in inspector.get_table_names()
        instance_columns = {
            column["name"] for column in inspector.get_columns("workspace_instances")
        }
        assert {
            "observation_settled_generation",
            "proxmox_refresh_failure_count",
            "observation_result",
        } <= instance_columns
        control_columns = {
            column["name"] for column in inspector.get_columns("proxmox_refresh_control")
        }
        assert {
            "pending_instance_id",
            "pending_generation",
            "pending_owner_hash",
            "pending_binding_revision",
            "pending_binding_hash",
            "pending_deadline",
        } <= control_columns
        assert "resource_onboarding_operations" in inspector.get_table_names()
        assert "guacamole_maintenance_fence" in inspector.get_table_names()
        with engine.connect() as connection:
            assert connection.exec_driver_sql(
                "SELECT COUNT(*) FROM resource_onboarding_operations"
            ).scalar_one() == 0
            assert connection.exec_driver_sql(
                "SELECT COUNT(*) FROM guacamole_maintenance_fence "
                "WHERE scope='GLOBAL' AND holder_operation_id IS NULL "
                "AND generation=0 AND phase='IDLE'"
            ).scalar_one() == 1
        with Session(engine) as session:
            # The current target validator includes MySQL-native DATETIME/JSON
            # checks.  Portable SQLite migration coverage is asserted above;
            # native shape is covered by the dedicated 0026 consumer tests.
            if engine.dialect.name == "mysql":
                require_schema_0023(session)
    finally:
        engine.dispose()


def test_compose_refresh_worker_is_disabled_and_minimal() -> None:
    compose = (ROOT / "deploy" / "p2-003" / "docker-compose.yml").read_text(encoding="utf-8")
    start = compose.index("  proxmox-refresh-worker:\n")
    end = compose.index("\n  gateway-db:\n", start)
    block = compose[start:end]
    assert 'command: ["python", "-m", "app.tasks.proxmox_refresh_scheduler"]' in block
    assert (
        "APP_PROXMOX_BACKGROUND_REFRESH_ENABLED: ${APP_PROXMOX_BACKGROUND_REFRESH_ENABLED:-false}"
    ) in block
    assert "networks:" in block and "app-db:" in block and "proxmox-egress:" in block
    assert "secrets: [app_db_password, proxmox_api_token, proxmox_ca_bundle.crt]" in block
    assert "stop_grace_period: 5s" in block
    assert "ports:" not in block
    assert "guac-transfer" not in block
    assert "gateway" not in block
    assert "feishu" not in block


def test_destructive_downgrade_requires_explicit_gate(monkeypatch) -> None:
    monkeypatch.delenv("FE012_20_ALLOW_DESTRUCTIVE_DOWNGRADE", raising=False)
    migration = (
        ROOT / "backend" / "alembic" / "versions" / "20260912_0022_fe01220_refresh.py"
    ).read_text(encoding="utf-8")
    assert "FE012_20_ALLOW_DESTRUCTIVE_DOWNGRADE" in migration
    assert "pending" in migration.lower()
    assert "Alembic downgrade is blocked" in migration
    assert "raise RuntimeError" in migration


def test_refresh_validator_contains_worker_contracts() -> None:
    validator = (ROOT / "tools" / "validate-p2-003d.ps1").read_text(encoding="utf-8")
    for contract in (
        "proxmox-refresh-worker",
        "APP_PROXMOX_BACKGROUND_REFRESH_ENABLED",
        "proxmox-egress",
        "proxmox_api_token",
        "stop_grace_period",
        "--health",
        "--settle-only",
    ):
        assert contract in validator


def test_health_exec_loads_database_environment_and_accepts_unconfigured_pve(monkeypatch) -> None:
    monkeypatch.setenv("APP_DATABASE_URL", "sqlite://")
    monkeypatch.setenv("APP_PROXMOX_API_BASE_URL", "")
    settings = ProxmoxRefreshSettings(_env_file=None)
    assert settings.proxmox_api_base_url is None
    assert not settings.proxmox_background_refresh_enabled
    compose = (ROOT / "deploy" / "p2-003" / "docker-compose.yml").read_text(encoding="utf-8")
    worker = compose.split("  proxmox-refresh-worker:\n", 1)[1].split("\n  gateway-db:\n", 1)[0]
    assert (
        'test: ["CMD", "/usr/local/bin/remote-ops-runtime-env", "python", "-m", '
        '"app.tasks.proxmox_refresh_scheduler", "--health"]'
    ) in worker
