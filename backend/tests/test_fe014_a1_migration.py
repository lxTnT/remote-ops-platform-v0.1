import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateColumn

from app.db.models import ProxmoxRefreshControl

PATH = (
    Path(__file__).resolve().parents[1] / "alembic/versions/20261003_0024_fe014_runtime_status.py"
)
NAMES = {
    "runtime_reported_at",
    "runtime_capability_enabled",
    "runtime_report_version",
    "runtime_report",
}


def migration():
    spec = importlib.util.spec_from_file_location("a1_runtime_migration", PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_additive_migration_keeps_all_old_columns_and_null_initial_values():
    engine = sa.create_engine("sqlite://")
    source = ProxmoxRefreshControl.__table__
    old = sa.Table(
        source.name,
        sa.MetaData(),
        *[
            sa.Column(
                c.name,
                c.type,
                nullable=c.nullable,
                primary_key=c.primary_key,
                server_default=c.server_default,
            )
            for c in source.c
            if c.name not in NAMES
        ],
        *[
            sa.CheckConstraint(str(c.sqltext), name=c.name)
            for c in source.constraints
            if isinstance(c, sa.CheckConstraint)
        ],
    )
    try:
        old.create(engine)
        with engine.begin() as connection:
            connection.execute(
                old.insert().values(
                    id=1,
                    enabled=False,
                    consecutive_failures=3,
                    time_block=True,
                    owner_hash="a" * 64,
                    pending_owner_hash="b" * 64,
                )
            )
        with engine.connect() as connection:
            before = dict(connection.execute(sa.select(old)).mappings().one())
            metadata = {c["name"]: c for c in sa.inspect(connection).get_columns(old.name)}
            old_checks = sa.inspect(connection).get_check_constraints(old.name)
            with Operations.context(MigrationContext.configure(connection)):
                migration().upgrade()
            connection.commit()
            after_metadata = {c["name"]: c for c in sa.inspect(connection).get_columns(old.name)}
            assert sa.inspect(connection).get_check_constraints(old.name) == old_checks

            def normalize(c):
                return {**c, "type": str(c["type"])}

            assert {n: normalize(after_metadata[n]) for n in metadata} == {
                n: normalize(c) for n, c in metadata.items()
            }
        with Session(engine) as session:
            current = session.get(ProxmoxRefreshControl, 1)
            assert {n: getattr(current, n) for n in before} == before
            assert all(getattr(current, n) is None for n in NAMES)
        assert migration().revision == "20261003_0024"
        assert migration().down_revision == "20260913_0023"
        with pytest.raises(RuntimeError, match="A0_COMPATIBILITY"):
            migration().downgrade()
    finally:
        engine.dispose()


def test_mysql_ddl_has_nullable_exact_types_and_no_defaults():
    c = ProxmoxRefreshControl.__table__.c
    expected = {
        "runtime_reported_at": "DATETIME(6)",
        "runtime_capability_enabled": "BOOL",
        "runtime_report_version": "INTEGER",
        "runtime_report": "JSON",
    }
    for name, type_ in expected.items():
        ddl = str(CreateColumn(c[name]).compile(dialect=mysql.dialect()))
        assert type_ in ddl and "NOT NULL" not in ddl and "DEFAULT" not in ddl
