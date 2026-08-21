from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import Column, Integer, MetaData, Table
from sqlalchemy.dialects import mysql
from sqlalchemy.schema import CreateTable

from app.core.config import Settings
from app.db.base import Base
from app.db.session import create_database_engine
from app.sync.service import FeishuHospitalFieldMapping


class FoundationProbe(Base):
    __tablename__ = "foundation_probe"

    id = Column(Integer, primary_key=True)


def test_database_url_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APP_DATABASE_URL")

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_controlled_browser_origin_requires_one_https_origin() -> None:
    settings = Settings(
        _env_file=None,
        database_url="sqlite://",
        environment="controlled",
        cors_origins=["https://ops.test"],
    )
    assert str(settings.cors_origins[0]).rstrip("/") == "https://ops.test"


def test_proxmox_api_base_url_requires_api2_json_prefix() -> None:
    with pytest.raises(ValidationError, match="api2/json"):
        Settings(
            _env_file=None,
            database_url="sqlite://",
            proxmox_api_base_url="https://pve.invalid:8006",
        )


@pytest.mark.parametrize(
    "value",
    [
        "http://pve.invalid:8006/api2/json",
        "https:///api2/json",
        "https://user:pve.invalid:8006/api2/json",
        "https://pve.invalid:8006/api2/json?",
        "https://pve.invalid:8006/api2/json#",
    ],
)
def test_proxmox_api_base_url_rejects_non_https_or_empty_query_fragment(value: str) -> None:
    with pytest.raises(ValidationError, match="api2/json"):
        Settings(_env_file=None, database_url="sqlite://", proxmox_api_base_url=value)


def test_proxmox_api_base_url_accepts_api2_json_prefix() -> None:
    settings = Settings(
        _env_file=None,
        database_url="sqlite://",
        proxmox_api_base_url="https://pve.invalid:8006/api2/json",
    )
    assert str(settings.proxmox_api_base_url).rstrip("/").endswith("/api2/json")


def test_legacy_region_mapping_is_accepted_but_ignored() -> None:
    settings = Settings(
        _env_file=None,
        database_url="sqlite://",
        feishu_base_field_mapping={
            "record_id": "编号",
            "external_hospital_id": "业务编号",
            "name": "名称",
            "region": "旧区域字段",
            "source_status": "状态",
            "source_updated_at": "修改时间",
        },
    )

    mapping = FeishuHospitalFieldMapping.from_settings(settings)

    assert not hasattr(mapping, "region")
    assert (
        "region" not in Settings(_env_file=None, database_url="sqlite://").feishu_base_field_mapping
    )


@pytest.mark.parametrize(
    "origins",
    [[], ["http://ops.test"], ["https://ops.test/path"], ["https://ops.test?a=1"]],
)
def test_controlled_browser_origin_rejects_empty_or_non_origin_values(origins: list[str]) -> None:
    with pytest.raises(ValidationError, match="APP_CORS_ORIGINS"):
        Settings(
            _env_file=None,
            database_url="sqlite://",
            environment="controlled",
            cors_origins=origins,
        )


def test_mysql_table_defaults_to_innodb_and_utf8mb4() -> None:
    statement = str(CreateTable(FoundationProbe.__table__).compile(dialect=mysql.dialect()))

    assert "ENGINE=InnoDB" in statement
    assert "CHARSET=utf8mb4" in statement


def test_metadata_is_available_for_alembic() -> None:
    assert isinstance(Base.metadata, MetaData)
    assert isinstance(Base.metadata.tables["foundation_probe"], Table)


def test_sqlalchemy_loads_pymysql_with_utf8mb4() -> None:
    engine = create_database_engine(
        "mysql+pymysql://test-user:test-password@127.0.0.1:3306/remote_ops?charset=utf8mb4"
    )
    try:
        assert engine.dialect.name == "mysql"
        assert engine.dialect.driver == "pymysql"
        assert engine.url.query["charset"] == "utf8mb4"
    finally:
        engine.dispose()


def test_compose_uses_only_mysql_84_for_business_database() -> None:
    compose_path = Path(__file__).resolve().parents[2] / "deploy/dev/docker-compose.yml"
    compose_text = compose_path.read_text(encoding="utf-8")

    assert "  mysql:\n" in compose_text
    assert "image: mysql:8.4" in compose_text
    assert "image: mysql:8.0" not in compose_text
    assert "mysql80:" not in compose_text
