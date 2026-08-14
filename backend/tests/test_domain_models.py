from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import create_engine, event, inspect
from sqlalchemy.dialects import mysql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateTable

from app.db.base import Base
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
from app.db.types import UUIDBinary


@pytest.fixture
def sqlite_engine():
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(dbapi_connection: object, _connection_record: object) -> None:
        cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
        finally:
            cursor.close()

    from app.db.base import Base

    Base.metadata.create_all(
        engine,
        tables=[
            Hospital.__table__,
            User.__table__,
            WorkspacePool.__table__,
            RemoteEnvironment.__table__,
            WorkspaceInstance.__table__,
            WorkspaceLease.__table__,
            WorkspaceLeaseSlot.__table__,
        ],
    )
    try:
        yield engine
    finally:
        engine.dispose()


def _seed_assignment_rows(
    session: Session,
) -> tuple[User, Hospital, WorkspacePool, RemoteEnvironment, WorkspaceInstance]:
    user = User(
        feishu_user_id="test-user",
        name="Test Operator",
        role=UserRole.OPERATOR,
        status=UserStatus.ACTIVE,
    )
    hospital = Hospital(
        external_hospital_id="test-hospital", name="Test Hospital", source_status="ACTIVE"
    )
    pool = WorkspacePool(
        name="shared-test", pool_type="SHARED", compatibility_key="test", enabled=True
    )
    session.add_all([user, hospital, pool])
    session.flush()
    environment = RemoteEnvironment(
        hospital_id=hospital.id,
        name="production",
        environment_type=EnvironmentType.PRODUCTION,
        workspace_policy=WorkspacePolicy.DEDICATED,
        status=RemoteEnvironmentStatus.ENABLED,
    )
    session.add(environment)
    session.flush()
    instance = WorkspaceInstance(
        dedicated_environment_id=environment.id,
        proxmox_node="node-a",
        proxmox_vm_id=100,
        vm_name="vm-test",
        status=WorkspaceInstanceStatus.AVAILABLE,
    )
    session.add(instance)
    session.flush()
    return user, hospital, pool, environment, instance


def test_core_tables_use_binary_uuid_and_mysql_defaults() -> None:
    assert isinstance(WorkspaceInstance.__table__.c.id.type, UUIDBinary)
    ddl = str(CreateTable(WorkspaceInstance.__table__).compile(dialect=mysql.dialect()))
    assert "BINARY(16)" in ddl
    assert "ENGINE=InnoDB" in ddl
    assert "CHARSET=utf8mb4" in ddl
    assert "CURRENT_TIMESTAMP(6)" in ddl


def test_every_core_table_uses_innodb_and_utf8mb4() -> None:
    for table in Base.metadata.tables.values():
        ddl = str(CreateTable(table).compile(dialect=mysql.dialect()))
        assert "ENGINE=InnoDB" in ddl, table.name
        assert "CHARSET=utf8mb4" in ddl, table.name


def test_all_domain_tables_are_present(sqlite_engine) -> None:
    names = set(inspect(sqlite_engine).get_table_names())
    assert {
        "users",
        "hospitals",
        "remote_environments",
        "workspace_pools",
        "workspace_instances",
        "workspace_leases",
        "workspace_lease_slots",
    } <= names


def test_workspace_instance_assignment_is_exactly_one_of_pool_or_dedicated(sqlite_engine) -> None:
    with Session(sqlite_engine) as session:
        _, _, pool, environment, _ = _seed_assignment_rows(session)
        session.commit()
        invalid_both_null = WorkspaceInstance(
            proxmox_node="node-a",
            proxmox_vm_id=101,
            vm_name="invalid-null",
            status=WorkspaceInstanceStatus.PROVISIONING,
        )
        invalid_both_set = WorkspaceInstance(
            pool_id=pool.id,
            dedicated_environment_id=environment.id,
            proxmox_node="node-a",
            proxmox_vm_id=102,
            vm_name="invalid-both",
            status=WorkspaceInstanceStatus.PROVISIONING,
        )
        session.add(invalid_both_null)
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()
        session.add(invalid_both_set)
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()
        assert WorkspaceInstance.__table__.c.pool_id.nullable


def test_remote_environment_pool_policy_is_database_constrained(sqlite_engine) -> None:
    with Session(sqlite_engine) as session:
        _, hospital, pool, _, _ = _seed_assignment_rows(session)
        session.commit()
        invalid = RemoteEnvironment(
            hospital_id=hospital.id,
            name="invalid-pool-policy",
            environment_type=EnvironmentType.TEST,
            workspace_policy=WorkspacePolicy.POOL,
            workspace_pool_id=None,
            status=RemoteEnvironmentStatus.CONFIGURING,
        )
        session.add(invalid)
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()
        valid = RemoteEnvironment(
            hospital_id=hospital.id,
            name="shared",
            environment_type=EnvironmentType.TEST,
            workspace_policy=WorkspacePolicy.POOL,
            workspace_pool_id=pool.id,
            status=RemoteEnvironmentStatus.CONFIGURING,
        )
        session.add(valid)
        session.flush()
        assert valid.id is not None


def test_lease_slot_primary_key_allows_only_one_current_lease(sqlite_engine) -> None:
    with Session(sqlite_engine) as session:
        user, _, _, environment, instance = _seed_assignment_rows(session)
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
        session.add_all([first, second])
        session.flush()
        session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=first.id))
        session.flush()
        session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=second.id))
        with pytest.raises(IntegrityError):
            session.flush()


def test_uuid_type_round_trips_uuid_values(sqlite_engine) -> None:
    with Session(sqlite_engine) as session:
        user = User(feishu_user_id="uuid-user", name="UUID User")
        session.add(user)
        session.flush()
        user_id = user.id
        session.expire_all()
        loaded = session.get(User, user_id)
        assert loaded is not None
        assert loaded.id == user_id
        assert isinstance(loaded.id, uuid.UUID)
