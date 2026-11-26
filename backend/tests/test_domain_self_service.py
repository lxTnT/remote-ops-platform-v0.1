import importlib.util
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
from test_domain_auth import approve, login
from test_domain_auth import domain as domain
from test_domain_mysql import mysql_context as mysql_context

from app.api import domain_auth
from app.auth.admin_guard import lock_admin_guard
from app.auth.directory import Outcome
from app.core.config import get_settings
from app.db.models import (
    AccessGroupMember,
    AuditLog,
    AuthSession,
    HospitalAccessGrant,
    LdapIdentityState,
    LdapSourceLimit,
    User,
    UserIdentity,
    UserIdentityProvider,
    utcnow,
)


@pytest.fixture
def self_service_env(monkeypatch):
    monkeypatch.setenv("APP_HOSPITAL_ACCESS_ENFORCED", "true")
    monkeypatch.setenv("APP_LDAP_SELF_SERVICE_ENABLED", "true")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _admissions(session):
    return session.scalars(
        sa.select(AuditLog).where(AuditLog.action == "AUTH_USER_SELF_ENROLLED")
    ).all()


def _login_with_subject(client, username):
    return client.post(
        "/api/v1/auth/ldap/login",
        json={"username": username, "password": " synthetic credential "},
    )


def test_provision_once_stable_guid_preserves_local_and_creates_no_permissions(
    domain, self_service_env, monkeypatch
):
    client, session, admin, provider = domain
    provider.subject = replace(
        provider.subject, login_name="admin@synthetic.invalid", display_name=admin.name
    )
    subject = provider.subject
    original = provider.perform

    def perform(settings, mode, identifier, password="", **kwargs):
        if mode == "login":
            assert kwargs["expected_key"] == subject.key
            assert password == " synthetic credential "
        return original(settings, mode, identifier, password, **kwargs)

    monkeypatch.setattr(provider, "perform", perform)
    start = utcnow()
    first = _login_with_subject(client, "admin")
    assert first.status_code == 200, first.text
    user = first.json()["user"]
    assert user["id"] != str(admin.id)
    assert user["role"] == "OPERATOR" and user["access_pending"] is True
    state = session.scalars(sa.select(LdapIdentityState)).one()
    enrolled_at = state.self_enrolled_at
    assert enrolled_at is not None and start <= enrolled_at <= utcnow()

    provider.subject = replace(subject, login_name="different@synthetic.invalid")
    second = _login_with_subject(client, "different")
    assert second.status_code == 200 and second.json()["user"]["id"] == user["id"]
    assert [mode for mode, _, _ in provider.calls] == [
        "lookup",
        "login",
        "lookup",
        "login",
    ]

    session.refresh(state)
    assert state.self_enrolled_at == enrolled_at
    assert state.login_name == provider.subject.login_name
    identity = session.scalars(
        sa.select(UserIdentity).where(UserIdentity.user_id == state.user_id)
    ).one()
    assert identity.provider == UserIdentityProvider.LDAP and identity.external_id == subject.key
    assert session.get(User, user["id"]).local_credentials is None
    assert session.get(User, admin.id).local_credentials.username == "admin"
    assert session.scalar(sa.select(AccessGroupMember)) is None
    assert session.scalar(sa.select(HospitalAccessGrant)) is None
    admissions = _admissions(session)
    assert len(admissions) == 1 and admissions[0].actor_user_id == state.user_id
    assert admissions[0].change_summary == {"provider": "ldap"}
    assert "self_enrolled_at" not in first.text and subject.key not in first.text


def test_reused_domain_login_name_has_a_distinct_unprivileged_user(domain, self_service_env):
    client, session, _, provider = domain
    first = login(client).json()["user"]
    provider.subject = replace(provider.subject, object_guid=str(uuid4()))
    second = login(client).json()["user"]
    assert first["id"] != second["id"]
    assert second["role"] == "OPERATOR" and second["access_pending"] is True
    assert len(session.scalars(sa.select(LdapIdentityState)).all()) == 2


@pytest.mark.parametrize(
    "setting,value",
    [
        ("LDAP_SELF_SERVICE_ENABLED", "false"),
        ("HOSPITAL_ACCESS_ENFORCED", "false"),
    ],
)
def test_invalid_admission_configuration_stays_manual(
    domain, self_service_env, monkeypatch, setting, value
):
    client, session, _, provider = domain
    monkeypatch.setenv("APP_" + setting, value)
    get_settings.cache_clear()
    result = login(client)
    assert result.status_code == 401 and result.json()["error"]["code"] == "AUTHENTICATION_FAILED"
    assert [mode for mode, _, _ in provider.calls] == ["lookup"]
    assert session.scalar(sa.select(LdapIdentityState)) is None


@pytest.mark.parametrize(
    "outcome,replace_guid,active,status",
    [
        ("INVALID_CREDENTIALS", False, True, 401),
        ("OK", True, True, 401),
        ("OK", False, False, 401),
        ("UNAVAILABLE", False, True, 503),
    ],
)
def test_unproven_admission_never_writes_identity_or_session(
    domain, self_service_env, monkeypatch, outcome, replace_guid, active, status
):
    client, session, _, provider = domain
    subject = provider.subject
    verified = replace(
        subject, object_guid=str(uuid4()) if replace_guid else subject.object_guid, active=active
    )
    original = provider.perform

    def perform(settings, mode, *args, **kwargs):
        if mode == "login":
            return Outcome(outcome, verified if outcome == "OK" else None)
        return original(settings, mode, *args, **kwargs)

    monkeypatch.setattr(provider, "perform", perform)
    result = login(client)
    assert result.status_code == status
    assert "platform_session" not in result.cookies
    assert session.scalar(sa.select(LdapIdentityState)) is None
    assert session.scalar(sa.select(AuthSession)) is None
    assert _admissions(session) == []


@pytest.mark.parametrize(
    "lookup_code, active, wrong_directory, status",
    [
        ("NOT_FOUND", True, False, 401),
        ("OK", False, False, 401),
        ("OK", True, True, 503),
    ],
)
def test_lookup_boundaries_prevent_bind_and_registration(
    domain, self_service_env, lookup_code, active, wrong_directory, status
):
    client, session, _, provider = domain
    subject = provider.subject
    provider.lookup_code = lookup_code
    provider.subject = replace(
        subject,
        active=active,
        directory_id=str(uuid4()) if wrong_directory else subject.directory_id,
    )
    response = login(client)
    assert response.status_code == status
    assert [mode for mode, _, _ in provider.calls] == ["lookup"]
    assert "platform_session" not in response.cookies
    assert session.scalar(sa.select(LdapIdentityState)) is None
    assert session.scalar(sa.select(AuthSession)) is None
    assert _admissions(session) == []


def test_reserved_attempts_are_durable_and_bound_to_guid_across_sources_and_aliases(
    domain, self_service_env, monkeypatch
):
    client, session, _, provider = domain
    monkeypatch.setenv("APP_LDAP_LOGIN_MAX_ATTEMPTS", "2")
    get_settings.cache_clear()
    binds = []
    original = provider.perform

    def perform(settings, mode, identifier, *args, **kwargs):
        if mode == "login":
            binds.append(identifier)
            return Outcome("UNAVAILABLE", credential_attempted=True)
        return original(settings, mode, identifier, *args, **kwargs)

    monkeypatch.setattr(provider, "perform", perform)
    assert _login_with_subject(client, "Alice").status_code == 503
    with TestClient(client.app, client=("other-peer", 50000)) as other:
        assert _login_with_subject(other, "Alice@synthetic.invalid").status_code == 503
    with TestClient(client.app, client=("third-peer", 50000)) as third:
        assert _login_with_subject(third, "ALICE").status_code == 401
        assert binds == ["Alice", "Alice@synthetic.invalid"]
        usage = session.scalars(
            sa.select(LdapSourceLimit).where(LdapSourceLimit.attempts == 2)
        ).one()
        usage.window_started_at -= timedelta(seconds=get_settings().ldap_login_lock_seconds + 1)
        session.commit()
        assert _login_with_subject(third, "ALICE").status_code == 503
        assert binds[-1] == "ALICE" and len(binds) == 3


def test_transport_source_limit_remains_a_boundary_before_admission_lookup(
    domain, self_service_env
):
    client, _, _, provider = domain
    provider.lookup_code = "NOT_FOUND"
    for index in range(31):
        response = client.post(
            "/api/v1/auth/ldap/login",
            json={"username": "Alice", "password": " synthetic credential "},
            headers={"X-Forwarded-For": f"198.51.100.{index + 1}"},
        )
        assert response.status_code == 401
    assert len(provider.calls) == 30


@pytest.mark.parametrize("disabled", [False, True])
def test_current_manual_role_and_status_win_during_admission(
    domain, self_service_env, monkeypatch, disabled
):
    client, session, _, provider = domain
    explicit = []
    original = provider.perform

    def perform(settings, mode, *args, **kwargs):
        if mode == "login":
            # Publish the administrator's transaction while LDAP I/O is in flight.
            with TestClient(client.app) as admin_client:
                user_id = approve(admin_client, provider, role="ADMIN")
                explicit.append(user_id)
                if disabled:
                    changed = admin_client.patch(
                        "/api/v1/users/" + user_id, json={"status": "DISABLED"}
                    )
                    assert changed.status_code == 200, changed.text
        return original(settings, mode, *args, **kwargs)

    monkeypatch.setattr(provider, "perform", perform)
    result = login(client)
    state = session.scalars(sa.select(LdapIdentityState)).one()
    assert explicit == [str(state.user_id)]
    assert state.self_enrolled_at is None and _admissions(session) == []
    if disabled:
        assert result.status_code == 401
        assert (
            session.scalar(
                sa.select(AuthSession).where(AuthSession.provider == UserIdentityProvider.LDAP)
            )
            is None
        )
    else:
        assert result.status_code == 200, result.text
        assert result.json()["user"]["role"] == "ADMIN"
        assert result.json()["user"]["access_pending"] is False


def test_two_in_flight_logins_publish_one_identity(domain, self_service_env, monkeypatch):
    client, session, _, provider = domain
    results = []
    started = False
    original = provider.perform

    def perform(settings, mode, *args, **kwargs):
        nonlocal started
        if mode == "login" and not started:
            started = True
            with TestClient(client.app) as next_client:
                results.append(login(next_client))
        return original(settings, mode, *args, **kwargs)

    monkeypatch.setattr(provider, "perform", perform)
    results.append(login(client))
    assert [result.status_code for result in results] == [200, 200]
    state = session.scalars(sa.select(LdapIdentityState)).one()
    assert {result.json()["user"]["id"] for result in results} == {str(state.user_id)}
    assert state.self_enrolled_at is not None and len(_admissions(session)) == 1


def test_admission_expiring_while_acquiring_the_admin_guard_does_not_publish(
    domain, self_service_env, monkeypatch
):
    client, session, _, _ = domain
    clock = 100.0

    def delayed_guard(session, *, nowait):
        nonlocal clock
        assert nowait
        lock_admin_guard(session, nowait=nowait)
        clock += get_settings().ldap_request_timeout_seconds + 1

    monkeypatch.setattr(domain_auth, "time", SimpleNamespace(monotonic=lambda: clock))
    monkeypatch.setattr(domain_auth, "lock_admin_guard", delayed_guard)
    response = login(client)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "DIRECTORY_UNAVAILABLE"
    assert "platform_session" not in response.cookies
    assert session.scalar(sa.select(LdapIdentityState)) is None
    assert session.scalar(sa.select(AuthSession)) is None
    assert _admissions(session) == []


@pytest.mark.skipif(
    not os.getenv("REMOTEOPS_SYNTHETIC_MYSQL"), reason="owned MySQL 8.4 fixture not selected"
)
def test_mysql_parallel_successes_provision_exactly_one_identity(mysql_context, self_service_env):
    _, factory, application, provider, subject, _, _ = mysql_context
    subject = replace(subject, object_guid=str(uuid4()))
    entered = Barrier(2)
    with factory() as session:
        lock_admin_guard(session)
        session.commit()

    def perform(settings, mode, *args, **kwargs):
        if mode == "login":
            entered.wait(timeout=10)
        return Outcome("OK", subject)

    provider.perform = perform

    def request(_):
        with TestClient(application) as client:
            return login(client)

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(request, range(2)))
    assert sorted(response.status_code for response in responses) in ([200, 200], [200, 503])
    ids = {response.json()["user"]["id"] for response in responses if response.status_code == 200}
    with factory() as session:
        state = session.scalars(
            sa.select(LdapIdentityState).where(LdapIdentityState.object_guid == subject.object_guid)
        ).one()
        assert ids == {str(state.user_id)}
        assert state.self_enrolled_at is not None and len(_admissions(session)) == 1


def test_provenance_migration_is_restartable_and_refuses_unsafe_downgrade():
    path = Path(__file__).parents[1] / "alembic/versions/20261126_0031_domain_self_service.py"
    spec = importlib.util.spec_from_file_location("domain_self_service_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        module.op = Operations(MigrationContext.configure(connection))
        connection.execute(sa.text("CREATE TABLE ldap_identity_states (id INTEGER PRIMARY KEY)"))
        connection.execute(sa.text("INSERT INTO ldap_identity_states (id) VALUES (42)"))
        module.upgrade()
        module.upgrade()
        assert connection.execute(sa.text("SELECT * FROM ldap_identity_states")).one() == (42, None)
        connection.execute(
            sa.text("UPDATE ldap_identity_states SET self_enrolled_at = '2026-11-26 05:00:00'")
        )
        with pytest.raises(RuntimeError, match="forward-compatible release"):
            module.downgrade()
        connection.execute(sa.text("UPDATE ldap_identity_states SET self_enrolled_at = NULL"))
        module.downgrade()
        module.downgrade()
        assert connection.execute(sa.text("SELECT * FROM ldap_identity_states")).one() == (42,)
        connection.execute(
            sa.text("ALTER TABLE ldap_identity_states ADD self_enrolled_at TEXT")
        )
        with pytest.raises(RuntimeError, match="unexpected schema"):
            module.upgrade()
