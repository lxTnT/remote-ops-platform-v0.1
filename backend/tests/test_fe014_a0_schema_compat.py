"""Current strict schema regression; frozen A0/A1 evidence remains unchanged."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import sqlalchemy
from sqlalchemy import types
from sqlalchemy.dialects import mysql

from app.db.base import Base
from app.db.models import AuditLog, ProxmoxRefreshControl, WorkspaceInstance
from app.proxmox import control

ROOT = Path(__file__).resolve().parents[2]
PREFLIGHT_TEST = ROOT / "deploy/p2-003/scripts/test_fe012_21_contract_preflight.py"
spec = importlib.util.spec_from_file_location("a0_preflight_fixtures", PREFLIGHT_TEST)
assert spec is not None and spec.loader is not None
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)
REAL_TYPES = types
HEAD23 = "20260913_0023"
HEAD24 = "20261003_0024"
HEAD25 = "20261016_0025"
RUNTIME_TYPES = {
    "runtime_reported_at": mysql.DATETIME(fsp=6),
    "runtime_capability_enabled": mysql.TINYINT(display_width=1),
    "runtime_report_version": mysql.INTEGER(),
    "runtime_report": mysql.JSON(),
}


class Inspector(fixtures._FakeSchemaInspector):
    def __init__(self, *, runtime: bool = True) -> None:
        super().__init__("backend")
        for model in [ProxmoxRefreshControl, AuditLog, WorkspaceInstance]:
            self.columns[model.__tablename__] = [
                {"name": c.name, "type": c.type, "nullable": c.nullable, "default": None}
                for c in model.__table__.columns
                if c.name not in RUNTIME_TYPES
            ]
        if runtime:
            self.columns["proxmox_refresh_control"] += [
                {"name": name, "type": type_, "nullable": True, "default": None}
                for name, type_ in RUNTIME_TYPES.items()
            ]


class Result(fixtures._FakeSchemaResult):
    def scalars(self):
        return self.value


class Connection(fixtures._FakeSchemaConnection):
    def __init__(self, heads: list[str], *, singleton: bool = True) -> None:
        super().__init__(heads[0] if heads else "")
        self.heads = heads
        self.singleton = singleton

    def execute(self, statement: Any) -> Result:
        sql = str(statement)
        self.statements.append(sql)
        assert sql.lstrip().upper().startswith("SELECT")
        if "FROM alembic_version" in sql:
            result = Result(self.heads)
            result.scalar = lambda: self.heads[0] if self.heads else None
            return result
        return Result(int(self.singleton) if "FROM proxmox_refresh_control" in sql else 0)


class Session(Connection):
    rollbacks = 0

    def get_bind(self):
        return object()

    def scalars(self, statement):
        return self.execute(statement).scalars()

    def rollback(self):
        self.rollbacks += 1


def check(scope, inspector, heads, monkeypatch, capsys, tmp_path, *, singleton=True):
    connection = Session(heads, singleton=singleton)
    if scope == "control":
        monkeypatch.setattr(control, "sqlalchemy_inspect", lambda _bind: inspector)
        try:
            control.require_schema_0023(connection)
        except control.ControlError as exc:
            return 1, exc.code
        assert connection.rollbacks == 1
        return 0, ""
    fake = ModuleType("sqlalchemy")
    fake.create_engine = lambda *_a, **_k: fixtures._FakeSchemaEngine(connection)
    fake.inspect = lambda _connection: inspector
    fake.text = lambda sql: sql
    fake.types = REAL_TYPES
    monkeypatch.setitem(sys.modules, "sqlalchemy", fake)
    monkeypatch.setenv("FE012_21_HOST_ROLE", "backend")
    monkeypatch.setenv("FE012_21_HOST_DATABASE_URL", "sqlite://")
    monkeypatch.setenv("APP_DATABASE_URL", "sqlite://")
    monkeypatch.delenv("GATEWAY_DATABASE_URL", raising=False)
    monkeypatch.setenv("FE012_21_PREFLIGHT_MARKER", str(tmp_path / "schema.ready"))
    try:
        exec(compile(fixtures._schema_python_source(scope), "preflight", "exec"), {})
    except SystemExit as exc:
        outcome = exc.code
    else:
        outcome = 0
    captured = capsys.readouterr()
    assert all(sql.lstrip().upper().startswith("SELECT") for sql in connection.statements)
    return outcome, captured.out + captured.err


@pytest.mark.parametrize("scope", ["control", "host", "service"])
@pytest.mark.parametrize("head", [HEAD23, HEAD24, HEAD25])
def test_c2_current_runtime_accepts_only_25(scope, head, monkeypatch, capsys, tmp_path):
    outcome, output = check(
        scope, Inspector(runtime=head in {HEAD24,HEAD25}), [head], monkeypatch, capsys, tmp_path
    )
    assert (outcome == 0) is (head == HEAD25), output


@pytest.mark.parametrize("scope", ["control", "host", "service"])
@pytest.mark.parametrize("heads", [[], ["later"], ["20260914_0024"], [HEAD23, HEAD24],
                                   [HEAD23, HEAD23], [HEAD24, HEAD24]])
def test_a0_rejects_unknown_empty_and_multiple_heads(scope, heads, monkeypatch, capsys, tmp_path):
    outcome, _ = check(scope, Inspector(), heads, monkeypatch, capsys, tmp_path)
    assert outcome != 0


@pytest.mark.parametrize("scope", ["control", "host", "service"])
@pytest.mark.parametrize("column", list(RUNTIME_TYPES))
@pytest.mark.parametrize("fault", ["missing", "type", "nullable", "default", "default_missing"])
def test_a0_each_runtime_column_contract(scope, column, fault, monkeypatch, capsys, tmp_path):
    inspector = Inspector()
    columns = inspector.columns["proxmox_refresh_control"]
    target = next(c for c in columns if c["name"] == column)
    if fault == "missing":
        columns.remove(target)
    elif fault == "type":
        target["type"] = types.String(64)
    elif fault == "nullable":
        target["nullable"] = False
    elif fault == "default_missing":
        target.pop("default")
    else:
        target["default"] = "0"
    outcome, _ = check(scope, inspector, [HEAD25], monkeypatch, capsys, tmp_path)
    assert outcome != 0


@pytest.mark.parametrize("scope", ["control", "host", "service"])
@pytest.mark.parametrize("default", [None, "NULL", "null", "(NULL)"])
def test_a0_reflected_null_default_is_read_only(scope, default, monkeypatch, capsys, tmp_path):
    inspector = Inspector()
    for column in inspector.columns["proxmox_refresh_control"]:
        if column["name"] in RUNTIME_TYPES:
            column["default"] = default
    outcome, output = check(scope, inspector, [HEAD25], monkeypatch, capsys, tmp_path)
    assert outcome == 0, output


@pytest.mark.parametrize("scope", ["control", "host", "service"])
@pytest.mark.parametrize("column,type_", [
    ("runtime_reported_at", mysql.DATETIME()),
    ("runtime_reported_at", mysql.DATETIME(fsp=3)),
    ("runtime_reported_at", mysql.TIMESTAMP(fsp=6)),
    ("runtime_capability_enabled", mysql.TINYINT(display_width=2)),
    ("runtime_capability_enabled", mysql.INTEGER()),
    ("runtime_capability_enabled", mysql.TINYINT(display_width=1, unsigned=True)),
    ("runtime_report_version", mysql.BIGINT()),
    ("runtime_report_version", mysql.SMALLINT()),
    ("runtime_report_version", mysql.INTEGER(unsigned=True)),
    ("runtime_report", types.Text()),
])
def test_a0_exact_reflected_types(scope, column, type_, monkeypatch, capsys, tmp_path):
    inspector = Inspector()
    next(c for c in inspector.columns["proxmox_refresh_control"]
         if c["name"] == column)["type"] = type_
    outcome, _ = check(scope, inspector, [HEAD25], monkeypatch, capsys, tmp_path)
    assert outcome != 0


@pytest.mark.parametrize("scope", ["control", "host", "service"])
@pytest.mark.parametrize("head", [HEAD23, HEAD24, HEAD25])
def test_a0_requires_existing_singleton(scope, head, monkeypatch, capsys, tmp_path):
    outcome, _ = check(scope, Inspector(), [head], monkeypatch, capsys, tmp_path, singleton=False)
    assert outcome != 0


@pytest.mark.parametrize("scope", ["control", "host", "service"])
@pytest.mark.parametrize("table,column", [("audit_logs", "change_summary"),
                                        ("proxmox_refresh_control", "pending_deadline")])
@pytest.mark.parametrize("head", [HEAD23, HEAD24, HEAD25])
def test_a0_preserves_original_control_columns(scope, table, column, head,
                                             monkeypatch, capsys, tmp_path):
    inspector = Inspector()
    inspector.columns[table] = [c for c in inspector.columns[table] if c["name"] != column]
    outcome, _ = check(scope, inspector, [head], monkeypatch, capsys, tmp_path)
    assert outcome != 0


def test_a1_schema_module_has_nullable_runtime_orm():
    assert set(RUNTIME_TYPES) <= set(ProxmoxRefreshControl.__table__.columns.keys())
    assert sqlalchemy.__version__


@pytest.mark.parametrize("scope", ["control", "host", "service"])
@pytest.mark.parametrize("default", ["'NULL'", '"NULL"', "CURRENT_TIMESTAMP(6)", "", "false"])
def test_a0_rejects_literal_or_writing_defaults(scope, default, monkeypatch, capsys, tmp_path):
    inspector = Inspector()
    for column in inspector.columns["proxmox_refresh_control"]:
        if column["name"] in RUNTIME_TYPES:
            column["default"] = default
    outcome, _ = check(scope, inspector, [HEAD25], monkeypatch, capsys, tmp_path)
    assert outcome != 0


@pytest.mark.parametrize("scope", ["control", "host", "service"])
def test_a0_canonical_boolean_integer_json_types(scope, monkeypatch, capsys, tmp_path):
    inspector = Inspector()
    for c in inspector.columns["proxmox_refresh_control"]:
        if c["name"] == "runtime_capability_enabled":
            c["type"] = types.Boolean()
        elif c["name"] == "runtime_report_version":
            c["type"] = types.Integer()
        elif c["name"] == "runtime_report":
            c["type"] = types.JSON()
    outcome, output = check(scope, inspector, [HEAD25], monkeypatch, capsys, tmp_path)
    assert outcome == 0, output


@pytest.mark.parametrize("scope", ["host", "service"])
def test_a1_embedded_preflight_rejects_actual_local_0023_without_writes(
    scope, monkeypatch, tmp_path,
):
    """Exercise embedded SELECT/reflection with SQLite; this is not MySQL evidence."""
    url = f"sqlite:///{(tmp_path / 'schema.db').as_posix()}"
    engine = sqlalchemy.create_engine(url)
    try:
        Base.metadata.create_all(engine)
        with engine.begin() as connection:
            connection.execute(sqlalchemy.text("INSERT INTO proxmox_refresh_control "
                                               "(id,enabled,time_block,consecutive_failures) "
                                               "VALUES (1,0,0,0)"))
            connection.execute(sqlalchemy.text("CREATE TABLE alembic_version "
                                               "(version_num VARCHAR(32) NOT NULL)"))
            connection.execute(sqlalchemy.text("INSERT INTO alembic_version VALUES (:head)"),
                               {"head": HEAD23})
        statements = []

        def observe(_conn, _cursor, statement, _params, _context, _many):
            statements.append(statement)

        sqlalchemy.event.listen(engine, "before_cursor_execute", observe)
        monkeypatch.setattr(sqlalchemy, "create_engine", lambda *_a, **_k: engine)
        monkeypatch.setenv("FE012_21_HOST_ROLE", "backend")
        monkeypatch.setenv("FE012_21_HOST_DATABASE_URL", url)
        monkeypatch.setenv("APP_DATABASE_URL", url)
        monkeypatch.delenv("GATEWAY_DATABASE_URL", raising=False)
        monkeypatch.setenv("FE012_21_PREFLIGHT_MARKER", str(tmp_path / "schema.ready"))
        with pytest.raises(SystemExit):
            exec(compile(fixtures._schema_python_source(scope), "preflight", "exec"), {})
        assert any("FROM alembic_version" in statement for statement in statements)
        assert all(s.lstrip().upper().startswith(("SELECT", "PRAGMA")) for s in statements)
        assert not (tmp_path / "schema.ready").exists()
    finally:
        engine.dispose()
