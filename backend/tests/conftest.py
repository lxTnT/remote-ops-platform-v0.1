import os

os.environ.setdefault(
    "APP_DATABASE_URL",
    "mysql+pymysql://test_user:test_password@127.0.0.1:3306/remote_ops_test?charset=utf8mb4",
)
os.environ.setdefault("APP_AUTH_COOKIE_SECURE", "false")

import uuid
from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.dependencies import get_db
from app.auth.local import hash_password
from app.db.base import Base
from app.db.models import LocalCredential, User, UserIdentity, UserIdentityProvider, UserRole
from app.main import create_app


@pytest.fixture
def local_context() -> Generator[tuple[TestClient, Session, User], None, None]:
    """A shared, de-identified local-auth context for P2 acceptance tests."""

    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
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
        admin = User(id=uuid.uuid4(), name="脱敏管理员", role=UserRole.ADMIN)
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
