"""Optional live-MySQL probes for the company Ubuntu validation entrypoint."""

from __future__ import annotations

import os
import uuid
from datetime import timedelta

import pytest
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import (
    EnvironmentType,
    Hospital,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    User,
    UserRole,
    UserStatus,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
    WorkspacePool,
    utcnow,
)
from app.db.session import create_database_engine

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_MYSQL_RUNTIME_TESTS") != "1",
    reason="live MySQL probes are enabled only by ubuntu-validate.sh",
)

CONSTRAINT_ERROR = (IntegrityError, OperationalError)


@pytest.fixture
def mysql_session():
    database_url = get_settings().database_url.get_secret_value()
    engine = create_database_engine(database_url)
    if engine.dialect.name != "mysql":
        engine.dispose()
        pytest.skip("live MySQL probes require a MySQL database URL")
    with Session(engine) as session:
        try:
            yield session
        finally:
            session.rollback()
            engine.dispose()


def _seed_runtime_rows(
    session: Session,
) -> tuple[User, Hospital, WorkspacePool, RemoteEnvironment, WorkspaceInstance]:
    suffix = uuid.uuid4().hex
    user = User(
        feishu_user_id=f"runtime-user-{suffix}",
        name="Runtime Test User",
        role=UserRole.OPERATOR,
        status=UserStatus.ACTIVE,
    )
    hospital = Hospital(
        external_hospital_id=f"runtime-hospital-{suffix}",
        name="Runtime Test Hospital",
        source_status="ACTIVE",
    )
    pool = WorkspacePool(
        name=f"runtime-pool-{suffix}", pool_type="SHARED", compatibility_key="runtime"
    )
    session.add_all([user, hospital, pool])
    session.flush()
    environment = RemoteEnvironment(
        hospital_id=hospital.id,
        name=f"runtime-dedicated-{suffix}",
        environment_type=EnvironmentType.TEST,
        workspace_policy=WorkspacePolicy.DEDICATED,
        status=RemoteEnvironmentStatus.ENABLED,
    )
    session.add(environment)
    session.flush()
    instance = WorkspaceInstance(
        dedicated_environment_id=environment.id,
        proxmox_node="runtime-node",
        proxmox_vm_id=10_000 + int(suffix[:4], 16),
        vm_name=f"runtime-vm-{suffix}",
        status=WorkspaceInstanceStatus.AVAILABLE,
    )
    session.add(instance)
    session.flush()
    return user, hospital, pool, environment, instance


def test_mysql_rejects_invalid_fixed_or_pool_assignment(mysql_session: Session) -> None:
    user, hospital, pool, environment, instance = _seed_runtime_rows(mysql_session)
    del user, instance

    pooled_environment = RemoteEnvironment(
        hospital_id=hospital.id,
        name=f"runtime-pooled-{uuid.uuid4().hex}",
        environment_type=EnvironmentType.TEST,
        workspace_policy=WorkspacePolicy.POOL,
        workspace_pool_id=pool.id,
        status=RemoteEnvironmentStatus.ENABLED,
    )
    mysql_session.add(pooled_environment)
    mysql_session.flush()
    pooled_instance = WorkspaceInstance(
        pool_id=pool.id,
        proxmox_node="runtime-node",
        proxmox_vm_id=20_002,
        vm_name=f"runtime-pooled-vm-{uuid.uuid4().hex}",
        status=WorkspaceInstanceStatus.AVAILABLE,
    )
    mysql_session.add(pooled_instance)
    mysql_session.flush()

    invalid_both_null = WorkspaceInstance(
        proxmox_node="runtime-node",
        proxmox_vm_id=20_000,
        vm_name="runtime-invalid-null",
        status=WorkspaceInstanceStatus.PROVISIONING,
    )
    with pytest.raises(CONSTRAINT_ERROR), mysql_session.begin_nested():
        mysql_session.add(invalid_both_null)
        mysql_session.flush()

    invalid_both_set = WorkspaceInstance(
        pool_id=pool.id,
        dedicated_environment_id=environment.id,
        proxmox_node="runtime-node",
        proxmox_vm_id=20_001,
        vm_name="runtime-invalid-both",
        status=WorkspaceInstanceStatus.PROVISIONING,
    )
    with pytest.raises(CONSTRAINT_ERROR), mysql_session.begin_nested():
        mysql_session.add(invalid_both_set)
        mysql_session.flush()


def test_mysql_lease_slot_is_unique_per_instance(mysql_session: Session) -> None:
    user, _, _, environment, instance = _seed_runtime_rows(mysql_session)
    started = utcnow()
    first = WorkspaceLease(
        workspace_instance_id=instance.id,
        remote_environment_id=environment.id,
        user_id=user.id,
        status=WorkspaceLeaseStatus.ACTIVE,
        started_at=started,
        expected_end_at=started + timedelta(hours=4),
    )
    second = WorkspaceLease(
        workspace_instance_id=instance.id,
        remote_environment_id=environment.id,
        user_id=user.id,
        status=WorkspaceLeaseStatus.ACTIVE,
        started_at=started,
        expected_end_at=started + timedelta(hours=4),
    )
    mysql_session.add_all([first, second])
    mysql_session.flush()
    mysql_session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=first.id))
    mysql_session.flush()
    with pytest.raises(CONSTRAINT_ERROR), mysql_session.begin_nested():
        mysql_session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=second.id))
        mysql_session.flush()
