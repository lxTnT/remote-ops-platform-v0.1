from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import Column, Integer, MetaData, Table
from sqlalchemy.dialects import mysql
from sqlalchemy.schema import CreateTable

from app.core.config import Settings
from app.db.base import Base
from app.db.session import create_database_engine


class FoundationProbe(Base):
    __tablename__ = "foundation_probe"

    id = Column(Integer, primary_key=True)


def test_database_url_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APP_DATABASE_URL")

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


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
