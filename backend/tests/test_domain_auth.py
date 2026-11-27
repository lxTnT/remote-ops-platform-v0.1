from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.auth.directory import Outcome, Subject, bind_failure, normalize_login, password_valid
from app.core.config import get_settings
from app.db.models import (
    AuthSession,
    LdapIdentityState,
    User,
    UserIdentity,
    UserIdentityProvider,
)


class Provider:
    def __init__(self, subject):
        self.subject = subject
        self.login_code = "OK"
        self.lookup_code = "OK"
        self.calls = []

    def perform(self, settings, mode, identifier="", password="", **kwargs):
        self.calls.append((mode, identifier, password))
        code = self.login_code if mode == "login" else self.lookup_code
        return Outcome(code, self.subject if code == "OK" else None)


@pytest.fixture
def domain(local_context, monkeypatch, tmp_path):
    client, session, admin = local_context
    directory_id = str(uuid4())
    guid = str(uuid4())
    ca = tmp_path / "ca.pem"
    ca.write_text("synthetic fixture only")
    ca.chmod(0o600)
    password = tmp_path / "query-password"
    password.write_text(" synthetic query password ")
    password.chmod(0o600)
    for name, value in {
        "LDAP_ENABLED": "true",
        "LDAP_HOST": "directory.synthetic.invalid",
        "LDAP_BASE_DN": "OU=test,DC=synthetic,DC=invalid",
        "LDAP_DIRECTORY_ID": directory_id,
        "LDAP_QUERY_USERNAME": "query-synthetic",
        "LDAP_QUERY_PASSWORD_FILE": str(password),
        "LDAP_CA_FILE": str(ca),
    }.items():
        monkeypatch.setenv("APP_" + name, value)
    get_settings.cache_clear()
    provider = Provider(
        Subject(directory_id, guid, "Alice@synthetic.invalid", "Synthetic employee", True)
    )
    client.app.state.directory_provider = provider
    yield client, session, admin, provider
    del client.app.state.directory_provider
    get_settings.cache_clear()


def local_login(client):
    assert (
        client.post(
            "/api/v1/auth/local/login",
            json={"username": "admin", "password": "Admin-Password-123!"},
        ).status_code
        == 200
    )


def approve(client, provider, role="OPERATOR"):
    local_login(client)
    result = client.post("/api/v1/admin/ldap/lookup", json={"username": "Alice"})
    assert result.status_code == 200, result.text
    result = client.post(
        "/api/v1/admin/ldap/users",
        json={
            "directory_id": provider.subject.directory_id,
            "object_guid": provider.subject.object_guid,
            "name": "Synthetic employee",
            "role": role,
        },
    )
    assert result.status_code == 201, result.text
    return result.json()["id"]


def login(client, password=" employee password "):
    return client.post("/api/v1/auth/ldap/login", json={"username": "Alice", "password": password})


def test_ambiguous_lookup_cannot_bind_or_charge_an_employee_password(domain):
    client, session, _, provider = domain
    user_id = approve(client, provider)
    provider.lookup_code = "AMBIGUOUS"
    assert login(client).status_code == 401
    assert not any(mode == "login" for mode, _, _ in provider.calls)
    ambiguous = client.post("/api/v1/admin/ldap/lookup", json={"username": "Alice"})
    assert ambiguous.status_code == 409
    assert ambiguous.json()["error"]["code"] == "DIRECTORY_USER_AMBIGUOUS"
    provider.lookup_code, provider.login_code = "OK", "AMBIGUOUS"
    assert login(client).status_code == 401
    state = session.get(LdapIdentityState, user_id)
    session.refresh(state)
    assert state.failed_attempts == 0 and state.locked_until is None


def test_explicit_admission_and_local_namespace_stay_separate(domain):
    client, session, admin, provider = domain
    assert login(client).status_code == 401
    assert not any(x[0] == "login" for x in provider.calls)
    user_id = approve(client, provider)
    assert login(client).status_code == 200
    assert [x[2] for x in provider.calls if x[0] == "login"] == [" employee password "]
    me = client.get("/api/v1/auth/me").json()
    assert (
        me["id"] == user_id and me["auth_provider"] == "LDAP" and not me["password_change_required"]
    )
    user = session.get(User, user_id)
    assert user.local_credentials is None
    assert (
        session.scalar(select(UserIdentity).where(UserIdentity.user_id == user.id)).provider
        == UserIdentityProvider.LDAP
    )
    assert client.get("/api/v1/admin/ldap/lookup").status_code in (403, 405)
    assert client.post("/api/v1/auth/logout").status_code == 200
    local_login(client)
    users = client.get("/api/v1/users").json()["items"]
    assert {u["auth_provider"] for u in users} == {"LOCAL", "LDAP"}
    assert client.post("/api/v1/users/" + user_id + "/unlock").status_code == 409
    assert (
        client.post(
            "/api/v1/users/" + user_id + "/reset-password",
            json={"new_password": "Different-Password-123!"},
        ).status_code
        == 409
    )


def test_duplicate_subject_platform_disable_and_last_local_admin(domain):
    client, session, admin, provider = domain
    user_id = approve(client, provider, role="ADMIN")
    conflict = client.post(
        "/api/v1/admin/ldap/users",
        json={
            "directory_id": provider.subject.directory_id,
            "object_guid": provider.subject.object_guid,
            "name": "Another name",
        },
    )
    assert conflict.status_code == 409
    assert (
        client.patch("/api/v1/users/" + str(admin.id), json={"status": "DISABLED"}).json()["error"][
            "code"
        ]
        == "LAST_LOCAL_ADMIN_PROTECTED"
    )
    assert login(client).status_code == 200
    local_login(client)
    assert client.patch("/api/v1/users/" + user_id, json={"status": "DISABLED"}).status_code == 200
    session.expire_all()
    tokens = session.scalars(
        select(AuthSession).where(AuthSession.provider == UserIdentityProvider.LDAP)
    ).all()
    assert tokens and all(t.revoked_at for t in tokens)
    before = len([x for x in provider.calls if x[0] == "login"])
    assert login(client).status_code == 401
    assert len([x for x in provider.calls if x[0] == "login"]) == before


def test_freshness_outage_no_extension_then_deleted_revokes(domain):
    client, session, admin, provider = domain
    approve(client, provider)
    assert login(client).status_code == 200
    token = session.scalar(
        select(AuthSession).where(AuthSession.provider == UserIdentityProvider.LDAP)
    )
    expires = token.expires_at
    token.ldap_verified_at -= timedelta(seconds=400)
    old = token.ldap_verified_at
    session.commit()
    provider.lookup_code = "UNAVAILABLE"
    assert client.get("/api/v1/auth/me").status_code == 503
    session.expire_all()
    assert token.ldap_verified_at == old and token.expires_at == expires
    # Logout remains usable even while directory reads fail.
    assert client.post("/api/v1/auth/logout").status_code == 200
    provider.lookup_code = "OK"
    assert login(client).status_code == 200
    token = session.scalars(
        select(AuthSession).where(
            AuthSession.provider == UserIdentityProvider.LDAP, AuthSession.revoked_at.is_(None)
        )
    ).one()
    token.ldap_verified_at -= timedelta(seconds=400)
    session.commit()
    provider.lookup_code = "NOT_FOUND"
    assert client.get("/api/v1/auth/me").status_code == 401
    session.expire_all()
    assert token.revoked_at
    local_login(client)


def test_five_failures_are_durable_and_source_header_is_untrusted(domain):
    client, session, admin, provider = domain
    approve(client, provider)
    provider.login_code = "INVALID_CREDENTIALS"
    for _ in range(5):
        assert login(client, "wrong synthetic").status_code == 401
    state = session.scalar(select(LdapIdentityState))
    session.refresh(state)
    assert state.failed_attempts == 5 and state.locked_until
    provider.login_code = "OK"
    before = len(provider.calls)
    assert (
        client.post(
            "/api/v1/auth/ldap/login",
            headers={"X-Forwarded-For": "different-synthetic-source"},
            json={"username": "Alice", "password": "correct synthetic"},
        ).status_code
        == 401
    )
    assert len([x for x in provider.calls[before:] if x[0] == "login"]) == 0


def test_guid_not_login_name_is_identity_and_no_jit(domain):
    client, session, admin, provider = domain
    user_id = approve(client, provider)
    old = provider.subject
    provider.subject = Subject(
        old.directory_id, old.object_guid, "Renamed@synthetic.invalid", old.display_name, True
    )
    assert login(client).status_code == 200
    assert client.get("/api/v1/auth/me").json()["id"] == user_id
    provider.subject = Subject(
        old.directory_id, str(uuid4()), old.login_name, old.display_name, True
    )
    assert login(client).status_code == 401
    assert len(session.scalars(select(LdapIdentityState)).all()) == 1


def test_empty_password_never_calls_directory_and_methods_do_not_leak(domain):
    client, session, admin, provider = domain
    assert login(client, "").status_code == 401
    assert provider.calls == []
    body = client.get("/api/v1/auth/methods").json()
    assert body == {"local_enabled": True, "ldap_enabled": True, "ldap_configured": True}
    assert "synthetic.invalid" not in str(body)


def test_common_business_auth_rechecks_and_admin_csrf_is_enforced(domain):
    client, session, admin, provider = domain
    approve(client, provider)
    assert (
        client.post(
            "/api/v1/admin/ldap/lookup",
            headers={"Origin": "https://untrusted.synthetic.invalid"},
            json={"username": "Alice"},
        ).status_code
        == 403
    )
    assert login(client).status_code == 200
    assert client.post("/api/v1/admin/ldap/lookup", json={"username": "Alice"}).status_code == 403
    token = session.scalar(
        select(AuthSession).where(AuthSession.provider == UserIdentityProvider.LDAP)
    )
    token.ldap_verified_at -= timedelta(seconds=400)
    session.commit()
    provider.lookup_code = "UNAVAILABLE"
    # Business consumers use the same dependency as /me before any business IO.
    response = client.get("/api/v1/workspace-pools")
    assert response.status_code == 503, response.text
    old = provider.subject
    provider.lookup_code = "OK"
    provider.subject = Subject(
        old.directory_id, old.object_guid, old.login_name, old.display_name, False
    )
    assert client.get("/api/v1/auth/me").status_code == 401
    session.expire_all()
    assert token.revoked_at


def test_uncertain_sent_bind_is_counted_without_session_or_secret(domain, monkeypatch):
    client, session, admin, provider = domain
    approve(client, provider)
    original = provider.perform

    def perform(settings, mode, *args, **kwargs):
        if mode == "login":
            return Outcome("UNAVAILABLE", credential_attempted=True)
        return original(settings, mode, *args, **kwargs)

    monkeypatch.setattr(provider, "perform", perform)
    sentinel = "NEVER-LOG-EMPLOYEE-SENTINEL"
    result = login(client, sentinel)
    assert result.status_code == 503 and sentinel not in result.text
    session.expire_all()
    assert session.scalar(select(LdapIdentityState)).failed_attempts == 1
    assert (
        session.scalar(select(AuthSession).where(AuthSession.provider == UserIdentityProvider.LDAP))
        is None
    )


def test_session_expiring_during_recheck_is_not_renewed(domain, monkeypatch):
    from datetime import datetime, timezone

    client, session, admin, provider = domain
    approve(client, provider)
    assert login(client).status_code == 200
    token = session.scalar(
        select(AuthSession).where(AuthSession.provider == UserIdentityProvider.LDAP)
    )
    token.ldap_verified_at -= timedelta(seconds=400)
    session.commit()

    def perform(*args, **kwargs):
        token.expires_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=1)
        session.commit()
        return Outcome("OK", provider.subject)

    monkeypatch.setattr(provider, "perform", perform)
    assert client.get("/api/v1/auth/me").status_code == 401


def test_input_and_result49_classification():
    assert password_valid(" spaces preserved ")
    assert (
        not password_valid("") and not password_valid("x" * 4097) and not password_valid("\ud800")
    )
    assert normalize_login(" Alice@SYNTHETIC.INVALID ") == "Alice@SYNTHETIC.INVALID"
    assert normalize_login(" Alice ") == "Alice"
    assert normalize_login("Alice@else.invalid") == "Alice@else.invalid"
    for text in (
        "@synthetic.invalid",
        "Alice@",
        "Alice@a..invalid",
        "Alice@-a.invalid",
        "Alice@a.invalid/",
        "Alice@a.invalid\x00",
        "DOMAIN\\Alice",
        "Alice@@synthetic.invalid",
    ):
        assert normalize_login(text) is None
    for sub, code in [
        ("701", "ACCOUNT_EXPIRED"),
        ("532", "PASSWORD_EXPIRED"),
        ("773", "PASSWORD_MUST_CHANGE"),
        ("775", "ACCOUNT_LOCKED"),
    ]:
        assert bind_failure({"result": 49, "message": "data " + sub + ", synthetic"}) == code
        assert bind_failure({"result": 52, "message": "data " + sub}) == "UNAVAILABLE"
