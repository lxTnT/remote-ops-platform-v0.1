from sqlalchemy import Column, Integer, MetaData, Table
from sqlalchemy.dialects import mysql
from sqlalchemy.schema import CreateTable

from app.db.base import Base


class FoundationProbe(Base):
    __tablename__ = "foundation_probe"

    id = Column(Integer, primary_key=True)


def test_mysql_table_defaults_to_innodb_and_utf8mb4() -> None:
    statement = str(CreateTable(FoundationProbe.__table__).compile(dialect=mysql.dialect()))

    assert "ENGINE=InnoDB" in statement
    assert "CHARSET=utf8mb4" in statement


def test_metadata_is_available_for_alembic() -> None:
    assert isinstance(Base.metadata, MetaData)
    assert isinstance(Base.metadata.tables["foundation_probe"], Table)
