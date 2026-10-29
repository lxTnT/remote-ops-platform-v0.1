"""Opt-in real MySQL 8.4 tests, restricted to an owned synthetic database."""

import os
import ssl
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Column, create_engine, inspect, select, text
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker
from test_domain_migration import migration

from app.api.auth import _hash_secret
from app.api.dependencies import get_db
from app.auth.directory import Outcome, Subject
from app.auth.local import hash_password
from app.auth_schema import require_ldap_schema
from app.core.config import get_settings
from app.db.base import Base
from app.db.models import (
    AuthSession,
    LdapIdentityState,
    LocalCredential,
    User,
    UserIdentity,
    UserIdentityProvider,
    UserRole,
)
from app.main import create_app


def validate_native_and_host_schema(connection):
    import sys
    from pathlib import Path

    root = Path(__file__).parents[2]
    sys.path.insert(0, str(root / "tools"))
    from runtime_release.schema_native import NativeSchemaTransition

    probe = object.__new__(NativeSchemaTransition)

    def sql(query):
        rows = connection.execute(text(query)).all()
        return "".join(
            "\t".join("NULL" if value is None else str(value) for value in row) + "\n"
            for row in rows
        ).encode()

    probe.sql = sql
    probe._validate_ldap_schema()
    host = (root / "deploy/p2-003/scripts/fe012-21-contract-preflight.sh").read_text(
        encoding="utf-8"
    )
    for block in host.split("def require_ldap_schema(inspector, connection):")[1:]:
        source = (
            "def require_ldap_schema(inspector, connection):"
            + block.split("def require_onboarding_schema", 1)[0]
        )
        namespace = {}
        exec(compile(source, "owned-host-schema-consumer", "exec"), namespace)
        namespace["require_ldap_schema"](inspect(connection), connection)


pytestmark = pytest.mark.skipif(
    not os.getenv("REMOTEOPS_SYNTHETIC_MYSQL"), reason="owned MySQL 8.4 fixture not selected"
)


@pytest.fixture
def mysql_context(monkeypatch, tmp_path):
    url = make_url(os.environ["REMOTEOPS_SYNTHETIC_MYSQL"])
    assert url.host == "auth-domain-mysql" and url.database == "auth_domain_synthetic"
    # TLS is specific to this disposable internal-network fixture's self-signed
    # server. It is unrelated to the strictly verified directory transport.
    engine = create_engine(
        url,
        connect_args={"ssl": {"check_hostname": False, "verify_mode": ssl.CERT_NONE}},
        pool_size=12,
    )
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT VERSION()")).startswith("8.4.")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    realm = str(uuid4())
    guid = str(uuid4())
    for name in ("ca", "query-password"):
        p = tmp_path / name
        p.write_text("synthetic only", encoding="utf-8")
        p.chmod(0o600)
    for key, value in {
        "LDAP_ENABLED": "true",
        "LDAP_HOST": "directory.synthetic.invalid",
        "LDAP_UPN_SUFFIX": "synthetic.invalid",
        "LDAP_BASE_DN": "DC=synthetic,DC=invalid",
        "LDAP_DIRECTORY_ID": realm,
        "LDAP_QUERY_USERNAME": "query@synthetic.invalid",
        "LDAP_CA_FILE": str(tmp_path / "ca"),
        "LDAP_QUERY_PASSWORD_FILE": str(tmp_path / "query-password"),
        "AUTH_COOKIE_SECURE": "false",
        "CORS_ORIGINS": '["http://testserver"]',
    }.items():
        monkeypatch.setenv("APP_" + key, value)
    get_settings.cache_clear()
    subject = Subject(realm, guid, "Alice@synthetic.invalid", "Synthetic", True)

    class Provider:
        barrier = None

        def perform(self, settings, mode, *args, **kwargs):
            if mode == "guid" and self.barrier:
                self.barrier.wait(timeout=10)
            return Outcome("OK", subject)

    provider = Provider()
    application = create_app()
    application.state.directory_provider = provider

    def db():
        with factory() as session:
            yield session

    application.dependency_overrides[get_db] = db
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with factory() as session:
        locals = []
        for name in ("local-a", "local-b"):
            user = User(name=name, role=UserRole.ADMIN)
            session.add(user)
            session.flush()
            session.add(
                UserIdentity(user_id=user.id, provider=UserIdentityProvider.LOCAL, external_id=name)
            )
            session.add(
                LocalCredential(
                    user_id=user.id,
                    username=name,
                    password_hash=hash_password("Synthetic-Password-123!"),
                )
            )
            locals.append(user.id)
        actor = User(name="Directory admin", role=UserRole.ADMIN)
        session.add(actor)
        session.flush()
        session.add(
            UserIdentity(
                user_id=actor.id, provider=UserIdentityProvider.LDAP, external_id=subject.key
            )
        )
        session.add(
            LdapIdentityState(
                user_id=actor.id,
                directory_id=realm,
                object_guid=guid,
                login_name=subject.login_name,
            )
        )
        for token in ("synthetic-token-a", "synthetic-token-b"):
            session.add(
                AuthSession(
                    user_id=actor.id,
                    provider=UserIdentityProvider.LDAP,
                    token_hash=_hash_secret(token),
                    expires_at=now + timedelta(hours=1),
                    ldap_verified_at=now,
                    ldap_identity_key=subject.key,
                )
            )
        session.commit()
    yield engine, factory, application, provider, subject, locals, actor.id
    get_settings.cache_clear()
    Base.metadata.drop_all(engine)
    engine.dispose()


def parallel_requests(application, paths, payloads):
    barrier = threading.Barrier(2)

    def request(index):
        with TestClient(application) as client:
            client.cookies.set(
                "platform_session", ("synthetic-token-a", "synthetic-token-b")[index]
            )
            barrier.wait(timeout=10)
            return client.patch(
                paths[index], json=payloads[index], headers={"Origin": "http://testserver"}
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        return list(pool.map(request, range(2)))


@pytest.mark.parametrize("update", [{"status": "DISABLED"}, {"role": "OPERATOR"}])
def test_real_mysql_last_local_admin_race(mysql_context, update):
    engine, factory, application, provider, subject, locals, actor = mysql_context
    responses = parallel_requests(
        application, ["/api/v1/users/" + str(i) for i in locals], [update, update]
    )
    assert sorted(r.status_code for r in responses) == [200, 409], [r.text for r in responses]
    assert (
        next(r for r in responses if r.status_code == 409).json()["error"]["code"]
        == "LAST_LOCAL_ADMIN_PROTECTED"
    )
    with factory() as session:
        remaining = session.scalars(
            select(User).where(
                User.id.in_(locals), User.role == UserRole.ADMIN, User.status == "ACTIVE"
            )
        ).all()
        assert len(remaining) == 1


def test_real_mysql_duplicate_guid_enrollment(mysql_context):
    engine, factory, application, provider, subject, locals, actor = mysql_context
    # A new stable subject; the actor's own freshness remains cached.
    target = Subject(subject.directory_id, str(uuid4()), "New@synthetic.invalid", "New", True)
    barrier = threading.Barrier(2)

    def perform(settings, mode, *args, **kwargs):
        assert mode == "guid"
        barrier.wait(timeout=10)
        return Outcome("OK", target)

    provider.perform = perform

    def request(index):
        with TestClient(application) as client:
            client.cookies.set(
                "platform_session", ("synthetic-token-a", "synthetic-token-b")[index]
            )
            return client.post(
                "/api/v1/admin/ldap/users",
                json={
                    "directory_id": target.directory_id,
                    "object_guid": target.object_guid,
                    "name": "New",
                },
                headers={"Origin": "http://testserver"},
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(request, range(2)))
    assert sorted(r.status_code for r in responses) == [201, 409], [r.text for r in responses]
    with factory() as session:
        assert (
            len(
                session.scalars(
                    select(LdapIdentityState).where(
                        LdapIdentityState.object_guid == target.object_guid
                    )
                ).all()
            )
            == 1
        )


def test_real_mysql_additive_prefix_restart_constraints_and_data_protection(mysql_context):
    engine, factory, application, provider, subject, locals, actor = mysql_context
    with engine.begin() as connection:
        # Preserve a real LOCAL hash and session while emulating a persisted26
        # DDL prefix. Directory fixture rows must be removed before downgrade.
        local_hash = connection.scalar(text("SELECT password_hash FROM local_credentials LIMIT 1"))
        connection.execute(text("DELETE FROM auth_sessions WHERE provider='LDAP'"))
        connection.execute(text("DELETE FROM ldap_identity_states"))
        connection.execute(text("DELETE FROM user_identities WHERE provider='LDAP'"))
        module = migration(connection)
        module.downgrade()
        module.op.add_column(
            "auth_sessions",
            Column(
                "ldap_verified_at",
                DATETIME(fsp=6),
                nullable=True,
            ),
        )
    # A fresh connection observes the committed MySQL prefix, as on restart.
    with engine.begin() as connection:
        module = migration(connection)
        module.upgrade()
        module.upgrade()
        require_ldap_schema(inspect(connection), connection)
        validate_native_and_host_schema(connection)
        assert (
            connection.scalar(text("SELECT password_hash FROM local_credentials LIMIT 1"))
            == local_hash
        )
        connection.execute(
            text("ALTER TABLE ldap_identity_states DROP INDEX uq_ldap_identity_subject")
        )
        with pytest.raises(RuntimeError, match="LDAP_MIGRATION_CONSTRAINT_DRIFT"):
            module.upgrade()
        connection.execute(
            text(
                "ALTER TABLE ldap_identity_states ADD UNIQUE INDEX "
                "uq_ldap_identity_subject(directory_id,object_guid)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO user_identities(id,user_id,provider,external_id) "
                "VALUES(:id,:user,'LDAP','synthetic-new')"
            ),
            {"id": uuid4().bytes, "user": locals[0].bytes},
        )
        with pytest.raises(RuntimeError, match="LDAP_DOWNGRADE_DATA_PRESENT"):
            module.downgrade()


def test_real_mysql_parallel_failures_keep_limit_across_connection_restart(mysql_context):
    engine, factory, application, provider, subject, locals, actor = mysql_context
    calls = 0
    mutex = threading.Lock()

    def perform(settings, mode, *args, **kwargs):
        nonlocal calls
        if mode == "login":
            with mutex:
                calls += 1
            return Outcome("INVALID_CREDENTIALS", credential_attempted=True)
        return Outcome("OK", subject)

    provider.perform = perform

    def request(_):
        with TestClient(application) as client:
            return client.post(
                "/api/v1/auth/ldap/login", json={"username": "Alice", "password": "synthetic wrong"}
            ).status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        codes = list(pool.map(request, range(8)))
    assert all(code in (401, 503) for code in codes) and 1 <= calls <= 5
    while calls < 5:
        assert request(0) == 401
    engine.dispose()  # Fresh database connections, not an in-memory counter.
    with factory() as session:
        state = session.get(LdapIdentityState, actor)
        assert state.failed_attempts == 5 and state.locked_until
    assert request(0) == 401 and calls == 5
