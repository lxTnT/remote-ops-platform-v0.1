from __future__ import annotations

import uuid
from collections.abc import Generator
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import app.cli as local_cli
from app.api.dependencies import get_db
from app.auth.local import hash_password
from app.core.config import get_settings
from app.db.base import Base
from app.db.models import (
    AuditLog,
    LocalCredential,
    User,
    UserIdentity,
    UserIdentityProvider,
    UserRole,
    utcnow,
)
from app.main import create_app


@pytest.fixture
def local_context() -> Generator[tuple[TestClient, Session, User], None, None]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    application = create_app()

    def override_db() -> Generator[Session, None, None]:
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    application.dependency_overrides[get_db] = override_db
    with session_factory() as setup:
        admin = User(
            id=uuid.uuid4(),
            name="脱敏管理员",
            role=UserRole.ADMIN,
        )
        setup.add(admin)
        setup.flush()
        setup.add(
            UserIdentity(
                user_id=admin.id,
                provider=UserIdentityProvider.LOCAL,
                external_id="admin",
            )
        )
        setup.add(
            LocalCredential(
                user_id=admin.id,
                username="admin",
                password_hash=hash_password("Admin-Password-123!"),
                password_must_change=False,
            )
        )
        setup.commit()
    with TestClient(application) as client, session_factory() as session:
        yield client, session, admin
    Base.metadata.drop_all(engine)
    engine.dispose()


def test_local_login_me_and_password_change(local_context) -> None:
    client, session, admin = local_context
    login = client.post(
        "/api/v1/auth/local/login",
        json={"username": " ADMIN ", "password": "Admin-Password-123!"},
    )
    assert login.status_code == 200
    assert login.json()["user"]["auth_provider"] == "LOCAL"
    assert client.get("/api/v1/auth/me").json()["name"] == "脱敏管理员"

    changed = client.post(
        "/api/v1/auth/local/change-password",
        json={
            "current_password": "Admin-Password-123!",
            "new_password": "New-Admin-Password-456!",
        },
    )
    assert changed.status_code == 200
    assert (
        client.post(
            "/api/v1/auth/local/login",
            json={"username": "admin", "password": "Admin-Password-123!"},
        ).status_code
        == 401
    )
    assert session.get(User, admin.id).last_login_at is not None


def test_local_session_cookie_uses_browser_transport_security_contract(local_context) -> None:
    client, _session, _admin = local_context
    response = client.post(
        "/api/v1/auth/local/login",
        json={"username": "admin", "password": "Admin-Password-123!"},
    )

    assert response.status_code == 200
    set_cookie = response.headers["set-cookie"]
    assert "HttpOnly" in set_cookie
    assert "SameSite=strict" in set_cookie
    assert "Secure" not in set_cookie


def test_logout_cookie_uses_browser_transport_security_contract(local_context) -> None:
    client, _session, _admin = local_context
    login = client.post(
        "/api/v1/auth/local/login",
        json={"username": "admin", "password": "Admin-Password-123!"},
    )
    assert login.status_code == 200

    logout = client.post("/api/v1/auth/logout")

    assert logout.status_code == 200
    set_cookie = "\n".join(logout.headers.get_list("set-cookie"))
    assert 'platform_session=""' in set_cookie
    assert "HttpOnly" in set_cookie
    assert "SameSite=strict" in set_cookie
    assert "Secure" not in set_cookie


def test_failed_local_login_locks_user(local_context) -> None:
    client, session, admin = local_context
    for _ in range(5):
        response = client.post(
            "/api/v1/auth/local/login",
            json={"username": "admin", "password": "Wrong-Password-123!"},
        )
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "AUTHENTICATION_FAILED"
    credential = session.get(LocalCredential, admin.id)
    assert credential is not None
    assert credential.locked_until is not None
    assert (
        client.post(
            "/api/v1/auth/local/login",
            json={"username": "admin", "password": "New-Admin-Password-456!"},
        ).status_code
        == 401
    )


def test_admin_user_management_and_last_admin_guard(local_context) -> None:
    client, session, admin = local_context
    assert (
        client.post(
            "/api/v1/auth/local/login",
            json={"username": "admin", "password": "Admin-Password-123!"},
        ).status_code
        == 200
    )
    created = client.post(
        "/api/v1/users",
        json={
            "username": "operator",
            "name": "脱敏操作员",
            "password": "Operator-Password-123!",
            "role": "OPERATOR",
        },
    )
    assert created.status_code == 201
    assert created.json()["id"]
    credential = session.get(LocalCredential, uuid.UUID(created.json()["id"]))
    assert credential is not None
    credential.locked_until = utcnow() + timedelta(minutes=10)
    session.commit()
    users = client.get("/api/v1/users").json()["items"]
    assert users[0]["username"] in {"admin", "operator"}
    operator_response = next(item for item in users if item["username"] == "operator")
    assert operator_response["locked_until"].endswith("Z")
    disabled_admin = client.patch(
        f"/api/v1/users/{admin.id}",
        json={"status": "DISABLED"},
    )
    assert disabled_admin.status_code == 409
    assert disabled_admin.json()["error"]["code"] == "LAST_ADMIN_PROTECTED"
    assert (
        session.scalar(select(AuditLog.action).where(AuditLog.action == "USER_CREATED"))
        == "USER_CREATED"
    )


def test_cookie_authenticated_cross_origin_write_is_rejected(local_context) -> None:
    client, _session, _admin = local_context
    assert (
        client.post(
            "/api/v1/auth/local/login",
            json={"username": "admin", "password": "Admin-Password-123!"},
        ).status_code
        == 200
    )
    response = client.post(
        "/api/v1/auth/local/change-password",
        headers={"Origin": "https://attacker.invalid"},
        json={
            "current_password": "Admin-Password-123!",
            "new_password": "New-Admin-Password-456!",
        },
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "CSRF_ORIGIN_INVALID"
    assert response.json()["error"]["details"] is None
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "no-referrer"


def test_bootstrap_admin_is_one_time(monkeypatch, tmp_path, capsys) -> None:
    database_url = f"sqlite:///{(tmp_path / 'bootstrap.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", database_url)
    get_settings.cache_clear()
    engine = create_engine(database_url)
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    monkeypatch.setattr(local_cli, "_session_local", lambda: session_factory)
    passwords = iter(("Admin-Password-123!", "Admin-Password-123!"))
    prompts = []
    monkeypatch.setattr(
        local_cli.getpass,
        "getpass",
        lambda prompt: prompts.append(prompt) or next(passwords),
    )

    assert local_cli.bootstrap_admin("admin") == 0
    output = capsys.readouterr().out
    assert "RESULT: PASS" in output
    assert prompts == ["Create one-time admin password: ", "Confirm admin password: "]
    assert "Admin-Password-123!" not in output
    with session_factory() as session:
        user = session.scalar(select(User).where(User.role == UserRole.ADMIN))
        assert user is not None
        assert user.local_credentials is not None
        assert user.local_credentials.password_must_change is True

    passwords = iter(("Admin-Password-456!", "Admin-Password-456!"))
    assert local_cli.bootstrap_admin("admin") == 1
    assert "empty database" in capsys.readouterr().out
    engine.dispose()
    get_settings.cache_clear()
