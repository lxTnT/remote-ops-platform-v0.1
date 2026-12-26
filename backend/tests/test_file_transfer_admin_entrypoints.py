from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import cli
from app.api import file_transfers as api
from app.api.auth import require_admin
from app.api.dependencies import get_db
from app.api.errors import register_error_handlers
from app.db.base import Base
from app.db.models import FileTransferSetting, User, UserRole, UserStatus
from app.workspaces.file_transfer_admin import AdminTransferUpdateResult, _run_update


@pytest.fixture
def entrypoint(monkeypatch):
    actor = uuid4()
    app = FastAPI()
    app.include_router(api.router)
    register_error_handlers(app)
    app.dependency_overrides[require_admin] = lambda: SimpleNamespace(id=actor)

    def forbidden_session():
        raise AssertionError("entrypoint must not open a business session")

    app.dependency_overrides[get_db] = forbidden_session
    monkeypatch.setattr(cli, "_session_local", forbidden_session)
    calls = []

    def controller(**kwargs):
        calls.append(kwargs)
        return AdminTransferUpdateResult(True, 9, actor, "admin", datetime(2026, 1, 1), 0, 2)

    monkeypatch.setattr(api, "update_transfer_kill_switch", controller, raising=False)
    monkeypatch.setattr(cli, "update_transfer_kill_switch", controller, raising=False)
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, actor, calls


def test_admin_http_uses_controller(entrypoint):
    client, actor, calls = entrypoint
    response = client.patch("/api/v1/file-transfer/settings", json={"kill_switch_enabled": True})
    assert response.status_code == 200
    assert calls == [{"enabled": True, "actor_user_id": actor, "source_ip": "testclient"}]
    assert response.json()["state_version"] == 9
    assert response.json()["state_available"] is True
    assert response.headers["cache-control"] == "no-store"


def test_admin_http_internal_error(entrypoint, monkeypatch):
    client, _, _ = entrypoint
    calls = []

    def fail(**kwargs):
        calls.append(kwargs)
        raise RuntimeError("private driver information")

    monkeypatch.setattr(api, "update_transfer_kill_switch", fail)
    response = client.patch("/api/v1/file-transfer/settings", json={"kill_switch_enabled": True})
    assert response.status_code == 500
    assert response.json() == {
        "error": {
            "code": "INTERNAL_ERROR",
            "message": "An unexpected error occurred",
            "details": None,
        }
    }
    assert len(calls) == 1


def test_admin_cli_uses_controller(entrypoint, capsys):
    _, _, calls = entrypoint
    assert cli.set_file_transfer_kill_switch(True) == 0
    assert calls == [{"enabled": True, "actor_user_id": None, "source_ip": None}]
    assert "CANCELLED_COUNT: 2" in capsys.readouterr().out


def test_admin_cli_failure_exit(monkeypatch, capsys):
    def fail(**kwargs):
        raise RuntimeError("private driver information")

    monkeypatch.setattr(cli, "update_transfer_kill_switch", fail, raising=False)
    assert cli.set_file_transfer_kill_switch(True) == 1
    assert (
        capsys.readouterr().out
        == "RESULT: FAIL\nREASON: file-transfer kill-switch operation failed\n"
    )


def test_admin_http_missing_singleton_is_500_without_recreation(entrypoint, monkeypatch):
    client, actor, _ = entrypoint
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine)
    try:
        with factory() as session:
            session.add(User(id=actor, name="admin", role=UserRole.ADMIN, status=UserStatus.ACTIVE))
            session.commit()

        def controller(**kwargs):
            return _run_update(**kwargs, session_factory=factory, allow_sqlite=True)

        monkeypatch.setattr(api, "update_transfer_kill_switch", controller)
        response = client.patch(
            "/api/v1/file-transfer/settings", json={"kill_switch_enabled": True}
        )
        assert response.status_code == 500
        assert response.json()["error"]["code"] == "INTERNAL_ERROR"
        with factory() as session:
            assert session.get(FileTransferSetting, "global") is None
    finally:
        engine.dispose()
