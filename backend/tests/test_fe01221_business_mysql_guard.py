"""Local-only tests for the FE-012-21 disposable-schema cleanup guard."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import test_fe01221_business_mysql as business_mysql


class _Connection:
    def __init__(self, engine: _Engine) -> None:
        self.engine = engine

    def scalar(self, statement):
        del statement
        self.engine.events.append("scalar")
        return self.engine.version


class _ConnectionContext:
    def __init__(self, engine: _Engine) -> None:
        self.engine = engine

    def __enter__(self) -> _Connection:
        self.engine.events.append("connect_enter")
        return _Connection(self.engine)

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        del exc_type, exc_value, traceback
        self.engine.events.append("connect_exit")


class _BeginContext:
    def __init__(self, engine: _Engine) -> None:
        self.engine = engine

    def __enter__(self) -> _BeginContext:
        self.engine.events.append("begin_enter")
        return self

    def execute(self, statement) -> None:
        del statement
        self.engine.events.append("execute")

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        del exc_type, exc_value, traceback
        self.engine.events.append("begin_exit")


class _Engine:
    def __init__(self, *, version: str, tables: tuple[str, ...] = ()) -> None:
        self.version = version
        self.tables = tables
        self.events: list[str] = []

    def connect(self) -> _ConnectionContext:
        self.events.append("connect")
        return _ConnectionContext(self)

    def begin(self) -> _BeginContext:
        self.events.append("begin")
        return _BeginContext(self)

    def dispose(self) -> None:
        self.events.append("dispose")


def _start_fixture(monkeypatch, engine: _Engine, upgrade) -> object:
    raw = "mysql+pymysql://user:secret@mysql:3306/fe01221_test_guard"
    monkeypatch.setenv("FE01221_BACKEND_MYSQL_DISPOSABLE", "1")
    monkeypatch.setenv("FE01221_BACKEND_MYSQL_URL", raw)
    monkeypatch.setattr(
        business_mysql,
        "create_engine",
        lambda *args, **kwargs: engine,
    )

    def fake_inspect(connection):
        del connection
        engine.events.append("inspect")
        return SimpleNamespace(get_table_names=lambda: list(engine.tables))

    monkeypatch.setattr(business_mysql, "inspect", fake_inspect)
    monkeypatch.setattr(business_mysql.command, "upgrade", upgrade)
    return business_mysql.mysql_factory.__wrapped__(monkeypatch)


def _patch_drop_all(monkeypatch, engine: _Engine) -> MagicMock:
    drop_all = MagicMock(side_effect=lambda current: current.events.append("drop_all"))
    monkeypatch.setattr(business_mysql.Base.metadata, "drop_all", drop_all)
    return drop_all


def test_nonempty_schema_closes_fixture_without_cleanup(monkeypatch) -> None:
    engine = _Engine(version="8.4.11", tables=("existing_table",))
    drop_all = _patch_drop_all(monkeypatch, engine)
    upgrade = MagicMock()
    generator = _start_fixture(monkeypatch, engine, upgrade)

    with pytest.raises(AssertionError, match="test database must start empty"):
        next(generator)

    assert engine.events == [
        "connect",
        "connect_enter",
        "scalar",
        "inspect",
        "connect_exit",
        "dispose",
    ]
    drop_all.assert_not_called()
    upgrade.assert_not_called()


def test_preownership_version_failure_closes_fixture_without_cleanup(monkeypatch) -> None:
    engine = _Engine(version="8.0.36")
    drop_all = _patch_drop_all(monkeypatch, engine)
    upgrade = MagicMock()
    generator = _start_fixture(monkeypatch, engine, upgrade)

    with pytest.raises(AssertionError):
        next(generator)

    assert engine.events == [
        "connect",
        "connect_enter",
        "scalar",
        "connect_exit",
        "dispose",
    ]
    drop_all.assert_not_called()
    upgrade.assert_not_called()


def test_confirmed_empty_schema_cleans_after_setup_failure(monkeypatch) -> None:
    engine = _Engine(version="8.4.11")
    drop_all = _patch_drop_all(monkeypatch, engine)

    def fail_upgrade(*args, **kwargs):
        del args, kwargs
        engine.events.append("upgrade")
        raise RuntimeError("synthetic migration failure")

    upgrade = MagicMock(side_effect=fail_upgrade)
    generator = _start_fixture(monkeypatch, engine, upgrade)

    with pytest.raises(RuntimeError, match="synthetic migration failure"):
        next(generator)

    assert engine.events == [
        "connect",
        "connect_enter",
        "scalar",
        "inspect",
        "connect_exit",
        "upgrade",
        "drop_all",
        "begin",
        "begin_enter",
        "execute",
        "begin_exit",
        "dispose",
    ]
    drop_all.assert_called_once_with(engine)
    upgrade.assert_called_once()
