"""Direct AD sign-in must not require a service password or change a user's grants."""

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy import select
from test_domain_auth import approve, local_login
from test_domain_auth import domain as domain

from app.api.admin_workspaces import _audit_log_details
from app.auth.directory import Directory, LdapTransport, configuration
from app.auth.directory_check import check_config
from app.collaboration.service import _auth_remaining_ms
from app.core.config import get_settings
from app.db.models import AuditLog, AuthSession, User, UserIdentityProvider, UserStatus, utcnow


def enable_direct(monkeypatch):
    monkeypatch.setenv("APP_LDAP_NETBIOS_DOMAIN", "DEMO")
    monkeypatch.setenv("APP_LDAP_RECHECK_SECONDS", "0")
    monkeypatch.setenv("APP_LDAP_TRANSPORT", "plain")
    monkeypatch.setenv("APP_HOSPITAL_ACCESS_ENFORCED", "true")
    monkeypatch.setenv("APP_LDAP_SELF_SERVICE_ENABLED", "true")
    for key in ("QUERY_USERNAME", "QUERY_PASSWORD_FILE", "CA_FILE"):
        monkeypatch.delenv("APP_LDAP_" + key, raising=False)
    get_settings.cache_clear()


def sign_in(client, username):
    return client.post(
        "/api/v1/auth/ldap/login", json={"username": username, "password": "example credential"}
    )


def test_direct_login_retains_approved_identity_and_expires_at_24h(domain, monkeypatch):
    client, session, _, provider = domain
    existing = approve(client, provider)
    enable_direct(monkeypatch)
    assert check_config(get_settings())
    provider.calls.clear()
    provider.subject = replace(provider.subject, login_name="alternate@other.invalid")
    for name in ("alice", provider.subject.login_name):
        result = sign_in(client, name)
        assert result.status_code == 200
        assert result.json()["user"]["id"] == existing
    assert [mode for mode, _, _ in provider.calls] == ["login", "login"]
    token = session.scalars(
        select(AuthSession)
        .where(AuthSession.provider == UserIdentityProvider.LDAP)
        .order_by(AuthSession.expires_at.desc())
    ).first()
    assert token.expires_at - token.ldap_verified_at == timedelta(hours=24)
    token.ldap_verified_at -= timedelta(hours=23)
    token.expires_at -= timedelta(hours=23)
    session.commit()
    assert client.get("/api/v1/auth/me").status_code == 200
    assert _auth_remaining_ms(session, token.user_id, token.id) > 0
    assert len(provider.calls) == 2
    token.expires_at = utcnow() - timedelta(seconds=1)
    session.commit()
    assert client.get("/api/v1/auth/me").status_code == 401
    assert _auth_remaining_ms(session, token.user_id, token.id) == 0


def test_direct_first_sign_in_and_platform_disable(domain, monkeypatch):
    client, session, _, provider = domain
    enable_direct(monkeypatch)
    result = sign_in(client, "alice")
    assert result.status_code == 200
    employee = result.json()["user"]
    assert employee["access_pending"] and employee["role"] == "OPERATOR"
    assert client.get("/api/v1/hospitals").status_code == 403
    session.get(User, UUID(employee["id"])).status = UserStatus.DISABLED
    session.commit()
    assert client.get("/api/v1/auth/me").status_code == 401
    assert sign_in(client, "alice").status_code == 401
    assert len(provider.calls) == 2


def test_direct_admin_probe_and_pre_enrollment_guard(domain, monkeypatch):
    client, _, _, provider = domain
    enable_direct(monkeypatch)
    assert client.post("/api/v1/admin/ldap/connection-test").status_code == 401
    local_login(client)
    assert client.get("/api/v1/auth/methods").json()["ldap_direct_bind"]
    assert client.post("/api/v1/admin/ldap/connection-test").json() == {"status": "OK"}
    assert client.post("/api/v1/admin/ldap/lookup", json={"username": "alice"}).status_code == 409
    assert provider.calls == [("probe", "", "")]


def test_direct_password_limit_covers_case_and_suffixes(domain, monkeypatch):
    client, session, _, provider = domain
    enable_direct(monkeypatch)
    provider.login_code = "INVALID_CREDENTIALS"
    for name in ("alice", "Alice", "ALICE", "alice@one.invalid", "alice@two.invalid", "alice"):
        assert sign_in(client, name).status_code == 401
    assert len(provider.calls) == 5
    assert session.scalar(select(AuthSession)) is None


@pytest.mark.parametrize("code", [
    "AMBIGUOUS", "ACCOUNT_DISABLED", "ACCOUNT_LOCKED", "ACCOUNT_EXPIRED",
    "PASSWORD_EXPIRED", "PASSWORD_MUST_CHANGE", "DIRECTORY_BIND_FAILED",
    "DIRECTORY_CONNECT_FAILED", "DIRECTORY_IDENTITY_FAILED", "DIRECTORY_PROFILE_FAILED",
])
def test_only_administrative_audit_explains_directory_failure(domain, monkeypatch, code):
    client, session, _, provider = domain
    enable_direct(monkeypatch)
    provider.login_code = code
    result = sign_in(client, "alice")
    assert result.status_code == (503 if code.startswith("DIRECTORY_") else 401)
    assert code not in result.text and "example credential" not in result.text
    log = session.scalar(select(AuditLog).where(AuditLog.action == "AUTH_LOGIN"))
    assert _audit_log_details(log)[:2] == ("LDAP", code)
    assert "example credential" not in str(log.change_summary)
    assert session.scalar(select(AuthSession)) is None


def test_unavailable_bind_is_distinguished_from_a_connection_failure(domain, monkeypatch):
    enable_direct(monkeypatch)
    connection = SimpleNamespace(
        password=None, bound=False, bind=lambda: False, closed=True, unbind=lambda: None,
        result={"result": 52, "message": "private directory diagnostic data 775"},
    )

    class Transport(LdapTransport):
        def connect(self, principal):
            return connection

    directory = Directory(transport_factory=Transport)
    outcome = directory.perform(get_settings(), "login", "alice", "test")
    assert outcome.code == "DIRECTORY_BIND_FAILED"
    assert "private" not in repr(outcome)


@pytest.mark.parametrize("name", ["alice", "alice@region.invalid"])
def test_direct_bind_checks_actual_ad_principal_before_using_profile(domain, monkeypatch, name):
    _, _, _, provider = domain
    enable_direct(monkeypatch)
    settings = get_settings()
    assert configuration(settings) is not None
    bound = []
    connection = SimpleNamespace(
        password=None,
        bound=True,
        bind=lambda: True,
        extend=SimpleNamespace(standard=SimpleNamespace(who_am_i=lambda: "u:DEMO\\alice")),
        unbind=lambda: None,
        closed=True,
    )
    authenticated_sid = b"synthetic-original-sid"
    profile_sid = authenticated_sid

    class Transport(LdapTransport):
        def connect(self, principal):
            bound.append(principal)
            return connection

        def directory_id(self, _connection):
            return settings.ldap_directory_id

        def search(self, _connection, base, clause, attributes, *, base_scope=False, **kwargs):
            if base_scope:
                assert base == "" and attributes == ["tokenGroups"]
                return SimpleNamespace(entry_raw_attributes={"tokenGroups": [authenticated_sid]})
            assert "(sAMAccountName=alice)" in clause
            assert ("(userPrincipalName=alice@region.invalid)" in clause) == ("@" in name)
            assert "objectSid" in attributes
            return SimpleNamespace(
                entry_attributes_as_dict={"userPrincipalName": ["alice@region.invalid"]},
                entry_raw_attributes={
                    "objectGUID": [UUID(provider.subject.object_guid).bytes_le],
                    "objectSid": [profile_sid],
                    "userAccountControl": [b"512"],
                    "accountExpires": [b"0"],
                },
            )

    directory = Directory(transport_factory=Transport)
    assert directory.perform(settings, "login", name, "fixture").code == "OK"
    assert bound == [name if "@" in name else "DEMO\\alice"]
    assert connection.password is None
    profile_sid = b"replacement-account-sid"
    assert directory.perform(settings, "login", name, "fixture").code == "IDENTITY_CHANGED"
    connection.extend.standard.who_am_i = lambda: "u:OTHER\\alice"
    assert directory.perform(settings, "login", name, "fixture").code == "IDENTITY_CHANGED"
    assert directory.perform(settings, "lookup", name).code == "UNAVAILABLE"
    assert len(bound) == 3
