from __future__ import annotations

import logging
import uuid
from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.auth import get_feishu_provider
from app.api.dependencies import get_db
from app.auth.provider import FakeFeishuProvider, FeishuIdentity, FeishuProviderError
from app.db.base import Base
from app.db.models import AuditLog, AuthSession, User, UserStatus
from app.main import create_app


@pytest.fixture
def auth_context() -> Generator[tuple[TestClient, Session, FakeFeishuProvider], None, None]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    provider = FakeFeishuProvider(FeishuIdentity("ou-test-user", "脱敏用户", "tenant-test"))
    application = create_app()

    def override_db() -> Generator[Session, None, None]:
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    application.dependency_overrides[get_db] = override_db
    application.dependency_overrides[get_feishu_provider] = lambda: provider
    with TestClient(application) as client, session_factory() as session:
        yield client, session, provider
    Base.metadata.drop_all(engine)
    engine.dispose()


def _complete_login(client: TestClient, *, code: str = "redacted-code") -> object:
    login_response = client.get("/api/v1/auth/feishu/login", follow_redirects=False)
    assert login_response.status_code == 302
    state = client.cookies.get("feishu_oauth_state")
    assert state
    return client.get(
        "/api/v1/auth/feishu/callback",
        params={"state": state, "code": code},
        follow_redirects=False,
    )


def test_success_login_me_logout_and_audit(auth_context) -> None:
    client, session, provider = auth_context
    callback = _complete_login(client)

    assert callback.status_code == 200
    assert callback.json()["authenticated"] is True
    assert "redacted-code" not in callback.text
    assert "access_token" not in callback.text
    assert client.get("/api/v1/auth/me").json()["name"] == "脱敏用户"
    assert len(provider.authenticated_codes) == 1

    logout = client.post("/api/v1/auth/logout")
    assert logout.status_code == 200
    assert logout.json() == {"logged_out": True}
    assert client.get("/api/v1/auth/me").json()["error"]["code"] == "AUTHENTICATION_REQUIRED"

    actions = session.scalars(select(AuditLog.action)).all()
    assert "AUTH_LOGIN" in actions
    assert "AUTH_LOGOUT" in actions


def test_repeated_login_is_idempotent_for_user_mapping(auth_context) -> None:
    client, session, _provider = auth_context
    assert _complete_login(client).status_code == 200
    assert _complete_login(client, code="second-redacted-code").status_code == 200

    assert session.scalar(select(func.count(User.id))) == 1
    assert session.scalar(select(func.count(AuthSession.id))) == 2


def test_state_mismatch_is_rejected_and_audited(auth_context) -> None:
    client, session, provider = auth_context
    login_response = client.get("/api/v1/auth/feishu/login", follow_redirects=False)
    assert login_response.status_code == 302
    response = client.get(
        "/api/v1/auth/feishu/callback",
        params={"state": "wrong-state", "code": "never-send-this"},
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "AUTH_STATE_INVALID"
    assert provider.authenticated_codes == []
    audit = session.scalar(
        select(AuditLog)
        .where(AuditLog.action == "AUTH_LOGIN_FAILED")
        .order_by(AuditLog.occurred_at.desc())
    )
    assert audit is not None
    assert "never-send-this" not in str(audit.change_summary)


def test_provider_failure_does_not_leak_code_to_logs(caplog, auth_context) -> None:
    client, session, provider = auth_context
    provider.error = FeishuProviderError("provider_unavailable")
    caplog.set_level(logging.INFO)
    response = _complete_login(client, code="authorization-code-secret")

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "AUTH_PROVIDER_UNAVAILABLE"
    assert "authorization-code-secret" not in caplog.text
    assert "authorization-code-secret" not in str(session.scalars(select(AuditLog)).all())


def test_disabled_user_cannot_create_session(auth_context) -> None:
    client, session, provider = auth_context
    disabled = User(
        id=uuid.uuid4(),
        feishu_user_id="ou-test-user",
        name="已禁用用户",
        status=UserStatus.DISABLED,
    )
    session.add(disabled)
    session.commit()

    response = _complete_login(client)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "AUTH_USER_DISABLED"
    assert session.scalar(select(func.count(AuthSession.id))) == 0
    assert provider.authenticated_codes == ["redacted-code"]
