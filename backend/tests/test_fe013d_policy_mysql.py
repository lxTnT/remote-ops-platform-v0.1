"""Opt-in FE-013D MySQL repeatable-read freeze race.

The test uses only an explicitly supplied loopback MySQL 8.4 database named
``fe013d_test_*``. It upgrades that database to the Alembic head idempotently,
creates uniquely named synthetic rows, and leaves schema cleanup to the
isolated test container owner.
"""

from __future__ import annotations

import ipaddress
import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.db.models import AuditLog, ResourceOnboardingOperation, User, UserRole, UserStatus, WorkspacePool
from app.onboarding_contract import OnboardingMode, CERTIFICATE_EXCEPTION_APPROVAL
from app.registration_source import configuration_identity
from app.workspaces.onboarding import authorization_projection, create_operation, freeze_authorization


pytestmark = pytest.mark.skipif(
    not os.getenv("FE013D_TEST_MYSQL_URL"),
    reason="FE013D_TEST_MYSQL_URL is required for the isolated MySQL 8.4 probe",
)

_DB_NAME = re.compile(r"fe013d_test_[a-z0-9_]+\Z")
_MARKER = "11111111-2222-4333-8444-555555555555"


def _validated_url() -> str:
    raw = os.getenv("FE013D_TEST_MYSQL_URL")
    if not raw:
        pytest.skip("FE013D_TEST_MYSQL_URL is required")
    url = make_url(raw)
    if url.drivername != "mysql+pymysql":
        pytest.fail("FE013D_TEST_MYSQL_URL must use mysql+pymysql")
    if url.port is None:
        pytest.fail("FE013D_TEST_MYSQL_URL must include an explicit port")
    host = (url.host or "").lower()
    try:
        loopback = host in {"localhost", "localhost.localdomain"} or ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = False
    if not loopback:
        pytest.fail("FE013D_TEST_MYSQL_URL must target a loopback host")
    if not _DB_NAME.fullmatch(url.database or ""):
        pytest.fail("FE013D_TEST_MYSQL_URL must target fe013d_test_*")
    return raw


@pytest.fixture(scope="module")
def mysql_context():
    raw = _validated_url()
    engine = create_engine(
        raw,
        isolation_level="REPEATABLE READ",
        pool_pre_ping=True,
        pool_size=4,
        max_overflow=2,
    )
    patch = pytest.MonkeyPatch()
    patch.setenv("APP_DATABASE_URL", raw)
    get_settings.cache_clear()
    root = Path(__file__).resolve().parents[1]
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "alembic"))
    try:
        with engine.connect() as connection:
            version = str(connection.scalar(text("SELECT VERSION()")))
            assert version.startswith("8.4."), version
        command.upgrade(config, "head")
        yield sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    finally:
        patch.undo()
        get_settings.cache_clear()
        engine.dispose()


def test_mysql_freeze_authorization_repeatable_read_race(mysql_context):
    factory = mysql_context
    suffix = uuid4().hex
    with factory() as session:
        user = User(
            feishu_user_id=f"fe013d-policy-race-user-{suffix}",
            name="FE013D policy race administrator",
            role=UserRole.ADMIN,
            status=UserStatus.ACTIVE,
        )
        pool = WorkspacePool(
            name=f"FE013D policy race pool {suffix}",
            pool_type="SHARED",
            compatibility_key=f"policy-race-{suffix}",
            enabled=True,
        )
        session.add_all([user, pool])
        session.flush()
        operation = create_operation(
            session,
            actor_user_id=user.id,
            operation_key=uuid4(),
            mode=OnboardingMode.CREATE,
            proxmox_node=f"policy-race-node-{suffix[:12]}",
            proxmox_vm_id=2_030_000 + int(suffix[:5], 16),
            pve_selection_marker="a" * 64,
            pool_id=pool.id,
            dedicated_environment_id=None,
            compatibility_key=None,
            instance_id=None,
            retry_of=None,
        )
        session.commit()
        operation_id = operation.id
        actor_id = user.id
        node = operation.proxmox_node
        vm_id = operation.proxmox_vm_id
        connection_id = operation.connection_id

    barrier = Barrier(2)

    def worker() -> dict[str, object]:
        with factory() as session:
            # Establish an ordinary REPEATABLE READ snapshot before either
            # worker attempts the current-read operation-row lock.
            assert session.get(ResourceOnboardingOperation, operation_id) is not None
            barrier.wait(timeout=20)
            value = freeze_authorization(
                session,
                operation_id=operation_id,
                certificate_policy="COMPANY_TEST_VM_EXCEPTION",
                certificate_exception_approval=CERTIFICATE_EXCEPTION_APPROVAL,
                company_test_rdp_certificate_exception_enabled=True,
                source_version_marker=_MARKER,
                configuration_identity=configuration_identity(_MARKER, True),
            )
            session.commit()
            return value

    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = [future.result(timeout=30) for future in [executor.submit(worker), executor.submit(worker)]]

    assert first == second
    with factory() as session:
        rows = session.scalars(
            select(AuditLog).where(
                AuditLog.action == "RESOURCE_ONBOARDING_AUTHORIZED",
                AuditLog.object_id == operation_id,
            )
        ).all()
        assert len(rows) == 1
        operation = session.get(ResourceOnboardingOperation, operation_id)
        assert operation is not None
        projected = authorization_projection(session, operation)
        assert projected == first
        assert projected["actor_user_id"] == str(actor_id)
        assert projected["proxmox_node"] == node
        assert projected["proxmox_vm_id"] == vm_id
        assert projected["connection_id"] == connection_id
