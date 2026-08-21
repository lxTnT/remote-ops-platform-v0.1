"""Optional live-MySQL probes for the company Ubuntu validation entrypoint."""

from __future__ import annotations

import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import bindparam, delete, func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.base import Base
from app.db.models import (
    AuditLog,
    EnvironmentType,
    Hospital,
    LocalCredential,
    P2_003EReadinessGate,
    ProxmoxStatus,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    RemoteSession,
    User,
    UserRole,
    UserStatus,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseAcquisition,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
    WorkspacePool,
    utcnow,
)
from app.db.session import create_database_engine
from app.p2_003e_readiness import P2_003E_GATE_PURPOSE, record_readiness_gate
from app.workspaces.service import acquire_lease

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_MYSQL_RUNTIME_TESTS") != "1",
    reason="live MySQL probes are enabled only by ubuntu-validate.sh",
)

CONSTRAINT_ERROR = (IntegrityError, OperationalError)
CORE_TABLES = (
    "users",
    "hospitals",
    "remote_environments",
    "workspace_pools",
    "workspace_instances",
    "workspace_leases",
    "workspace_lease_slots",
    "workspace_lease_renewals",
    "workspace_lease_acquisitions",
    "remote_sessions",
    "audit_logs",
)
TIMESTAMP_COLUMNS = {
    "users": {"created_at", "updated_at"},
    "hospitals": {"created_at", "updated_at"},
    "remote_environments": {"created_at", "updated_at"},
    "workspace_pools": {"created_at", "updated_at"},
    "workspace_instances": {"created_at", "updated_at"},
    "workspace_leases": {"created_at", "updated_at"},
    "workspace_lease_slots": {"created_at"},
    "workspace_lease_renewals": {"created_at"},
    "workspace_lease_acquisitions": {"created_at"},
    "remote_sessions": {"created_at"},
    "audit_logs": {"occurred_at"},
}


@pytest.fixture
def mysql_engine() -> Engine:
    database_url = get_settings().database_url.get_secret_value()
    engine = create_database_engine(database_url)
    if engine.dialect.name != "mysql":
        engine.dispose()
        pytest.skip("live MySQL probes require a MySQL database URL")
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def mysql_session(mysql_engine: Engine):
    with Session(mysql_engine) as session:
        try:
            yield session
        finally:
            session.rollback()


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
        feishu_record_id=f"runtime-record-{suffix}",
        name="Runtime Test Hospital",
        source_status="ACTIVE",
    )
    pool = WorkspacePool(
        name=f"runtime-pool-{suffix}",
        pool_type="SHARED",
        compatibility_key="runtime",
        enabled=True,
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
        proxmox_status=ProxmoxStatus.RUNNING,
        proxmox_last_synced_at=utcnow(),
    )
    session.add(instance)
    session.flush()
    return user, hospital, pool, environment, instance


def test_mysql_empty_fixture_graph_fails_without_leaving_readiness_gate(
    mysql_session: Session, tmp_path
) -> None:
    """Exercise the real MySQL 8.4 path with valid files but no matching rows."""

    if os.getenv("P2_003E_REQUIRE_EMPTY_DATABASE") == "1":
        for model in (User, Hospital, RemoteEnvironment, WorkspaceInstance, LocalCredential):
            assert mysql_session.scalar(select(func.count()).select_from(model)) == 0

    hospital_id = uuid.uuid4()
    environment_id = uuid.uuid4()
    instance_id = uuid.uuid4()
    operator_username = f"missing-operator-{uuid.uuid4().hex}"
    assert mysql_session.get(Hospital, hospital_id) is None
    assert mysql_session.get(RemoteEnvironment, environment_id) is None
    assert mysql_session.get(WorkspaceInstance, instance_id) is None
    assert (
        mysql_session.scalar(
            select(LocalCredential).where(LocalCredential.username == operator_username)
        )
        is None
    )

    fixture = tmp_path / "valid-empty-fixture.env"
    fixture.write_text(
        "\n".join(
            [
                f"P2_003E_TEST_HOSPITAL_ID={hospital_id}",
                f"P2_003E_TEST_REMOTE_ENVIRONMENT_ID={environment_id}",
                f"P2_003E_TEST_WORKSPACE_INSTANCE_ID={instance_id}",
                "P2_003E_TEST_PROXMOX_NODE=controlled-node",
                "P2_003E_TEST_PROXMOX_VM_ID=41001",
                "P2_003E_TEST_GUACAMOLE_CONNECTION_ID=controlled-connection",
                f"P2_003E_OPERATOR_USERNAME={operator_username}",
                "",
            ]
        ),
        encoding="utf-8",
    )
    catalog = tmp_path / "valid-empty-catalog.properties"
    catalog.write_text(
        "connection.controlled-connection.protocol=rdp\n"
        "connection.controlled-connection.parameter.hostname=synthetic.invalid\n"
        "connection.controlled-connection.parameter.port=3389\n"
        "connection.controlled-connection.parameter.username=controlled-user\n"
        "connection.controlled-connection.parameter.password=synthetic-only\n"
        "connection.controlled-connection.parameter.security=nla\n",
        encoding="utf-8",
    )

    mysql_session.execute(
        delete(P2_003EReadinessGate).where(P2_003EReadinessGate.purpose == P2_003E_GATE_PURPOSE)
    )
    mysql_session.commit()
    checks = record_readiness_gate(
        settings=get_settings(),
        fixture_path=fixture,
        catalog_path=catalog,
        session=mysql_session,
    )

    assert any(not check.passed for check in checks)
    assert mysql_session.get(P2_003EReadinessGate, P2_003E_GATE_PURPOSE) is None


def test_mysql_core_schema_metadata_indexes_and_timestamp_defaults(mysql_engine: Engine) -> None:
    with mysql_engine.connect() as connection:
        tables = connection.execute(
            text(
                """
                SELECT TABLE_NAME AS table_name, ENGINE AS engine,
                       TABLE_COLLATION AS table_collation
                FROM information_schema.tables
                WHERE table_schema = DATABASE()
                  AND table_name IN :table_names
                """
            ).bindparams(bindparam("table_names", expanding=True, value=CORE_TABLES))
        ).mappings()
        table_rows = {row["table_name"]: row for row in tables}
        assert set(table_rows) == set(CORE_TABLES)
        assert all(row["engine"] == "InnoDB" for row in table_rows.values())
        assert all(
            str(row["table_collation"]).lower().startswith("utf8mb4_")
            for row in table_rows.values()
        )

        timestamp_rows = connection.execute(
            text(
                """
                SELECT TABLE_NAME AS table_name, COLUMN_NAME AS column_name,
                       COLUMN_DEFAULT AS column_default
                FROM information_schema.columns
                WHERE table_schema = DATABASE()
                  AND table_name IN :table_names
                """
            ).bindparams(bindparam("table_names", expanding=True, value=CORE_TABLES))
        ).mappings()
        defaults = {
            (row["table_name"], row["column_name"]): str(row["column_default"]).upper()
            for row in timestamp_rows
            if row["column_name"] in TIMESTAMP_COLUMNS.get(row["table_name"], set())
        }
        assert set(defaults) == {
            (table_name, column_name)
            for table_name, column_names in TIMESTAMP_COLUMNS.items()
            for column_name in column_names
        }
        assert all("CURRENT_TIMESTAMP(6)" in value for value in defaults.values())

        index_rows = connection.execute(
            text(
                """
                SELECT DISTINCT TABLE_NAME AS table_name, INDEX_NAME AS index_name
                FROM information_schema.statistics
                WHERE table_schema = DATABASE()
                  AND table_name IN :table_names
                """
            ).bindparams(bindparam("table_names", expanding=True, value=CORE_TABLES))
        ).mappings()
        actual_indexes: dict[str, set[str]] = {table_name: set() for table_name in CORE_TABLES}
        for row in index_rows:
            actual_indexes[row["table_name"]].add(row["index_name"])
        for table_name in CORE_TABLES:
            table = Base.metadata.tables[table_name]
            expected_indexes = {index.name for index in table.indexes}
            expected_indexes.update(
                constraint.name
                for constraint in table.constraints
                if constraint.name and constraint.__class__.__name__ == "UniqueConstraint"
            )
            assert expected_indexes <= actual_indexes[table_name], table_name


def test_mysql_rejects_invalid_foreign_key_references(mysql_session: Session) -> None:
    user, hospital, pool, environment, instance = _seed_runtime_rows(mysql_session)

    invalid_environment_hospital = RemoteEnvironment(
        hospital_id=uuid.uuid4(),
        name=f"invalid-hospital-{uuid.uuid4().hex}",
        environment_type=EnvironmentType.TEST,
        workspace_policy=WorkspacePolicy.DEDICATED,
        status=RemoteEnvironmentStatus.ENABLED,
    )
    with pytest.raises(CONSTRAINT_ERROR), mysql_session.begin_nested():
        mysql_session.add(invalid_environment_hospital)
        mysql_session.flush()

    invalid_environment_pool = RemoteEnvironment(
        hospital_id=hospital.id,
        name=f"invalid-pool-{uuid.uuid4().hex}",
        environment_type=EnvironmentType.TEST,
        workspace_policy=WorkspacePolicy.POOL,
        workspace_pool_id=uuid.uuid4(),
        status=RemoteEnvironmentStatus.ENABLED,
    )
    with pytest.raises(CONSTRAINT_ERROR), mysql_session.begin_nested():
        mysql_session.add(invalid_environment_pool)
        mysql_session.flush()

    invalid_instance_pool = WorkspaceInstance(
        pool_id=uuid.uuid4(),
        proxmox_node="runtime-node",
        proxmox_vm_id=20_010,
        vm_name=f"invalid-instance-pool-{uuid.uuid4().hex}",
        status=WorkspaceInstanceStatus.PROVISIONING,
    )
    with pytest.raises(CONSTRAINT_ERROR), mysql_session.begin_nested():
        mysql_session.add(invalid_instance_pool)
        mysql_session.flush()

    invalid_instance_environment = WorkspaceInstance(
        dedicated_environment_id=uuid.uuid4(),
        proxmox_node="runtime-node",
        proxmox_vm_id=20_011,
        vm_name=f"invalid-instance-environment-{uuid.uuid4().hex}",
        status=WorkspaceInstanceStatus.PROVISIONING,
    )
    with pytest.raises(CONSTRAINT_ERROR), mysql_session.begin_nested():
        mysql_session.add(invalid_instance_environment)
        mysql_session.flush()

    valid_lease = WorkspaceLease(
        workspace_instance_id=instance.id,
        remote_environment_id=environment.id,
        user_id=user.id,
        status=WorkspaceLeaseStatus.ACTIVE,
        started_at=utcnow(),
        expected_end_at=utcnow() + timedelta(hours=4),
    )
    mysql_session.add(valid_lease)
    mysql_session.flush()
    invalid_lease_instance = WorkspaceLease(
        workspace_instance_id=uuid.uuid4(),
        remote_environment_id=environment.id,
        user_id=user.id,
        status=WorkspaceLeaseStatus.ACTIVE,
        started_at=utcnow(),
        expected_end_at=utcnow() + timedelta(hours=4),
    )
    with pytest.raises(CONSTRAINT_ERROR), mysql_session.begin_nested():
        mysql_session.add(invalid_lease_instance)
        mysql_session.flush()

    invalid_slot = WorkspaceLeaseSlot(workspace_instance_id=uuid.uuid4(), lease_id=valid_lease.id)
    with pytest.raises(CONSTRAINT_ERROR), mysql_session.begin_nested():
        mysql_session.add(invalid_slot)
        mysql_session.flush()

    invalid_session = RemoteSession(
        lease_id=uuid.uuid4(),
        guacamole_session_id=f"invalid-session-{uuid.uuid4().hex}",
        connected_at=utcnow(),
    )
    with pytest.raises(CONSTRAINT_ERROR), mysql_session.begin_nested():
        mysql_session.add(invalid_session)
        mysql_session.flush()

    invalid_audit = AuditLog(
        actor_user_id=uuid.uuid4(),
        action="RUNTIME_TEST",
        object_type="runtime",
        result="REJECTED",
    )
    with pytest.raises(CONSTRAINT_ERROR), mysql_session.begin_nested():
        mysql_session.add(invalid_audit)
        mysql_session.flush()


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


def test_mysql_actual_insert_and_session_timezone_are_utc(mysql_engine: Engine) -> None:
    suffix = uuid.uuid4().hex
    user_id = str(uuid.uuid4())
    with mysql_engine.connect() as connection:
        transaction = connection.begin()
        try:
            session_timezone = connection.execute(text("SELECT @@session.time_zone")).scalar_one()
            assert session_timezone == "+00:00"
            connection.execute(
                text(
                    """
                    INSERT INTO users (id, feishu_user_id, name, role, status)
                    VALUES (UUID_TO_BIN(:user_id), :feishu_user_id, :name, 'OPERATOR', 'ACTIVE')
                    """
                ),
                {
                    "user_id": user_id,
                    "feishu_user_id": f"runtime-server-default-{suffix}",
                    "name": "Runtime Server Default",
                },
            )
            row = (
                connection.execute(
                    text(
                        """
                    SELECT created_at, updated_at, UTC_TIMESTAMP(6) AS utc_now
                    FROM users
                    WHERE id = UUID_TO_BIN(:user_id)
                    """
                    ),
                    {"user_id": user_id},
                )
                .mappings()
                .one()
            )
            assert row["created_at"] is not None
            assert row["updated_at"] is not None
            for column_name in ("created_at", "updated_at"):
                inserted_at = row[column_name]
                delta = abs((inserted_at - row["utc_now"]).total_seconds())
                assert delta < 5, (column_name, inserted_at, row["utc_now"])
                assert inserted_at.tzinfo is None
                assert inserted_at <= datetime.now(timezone.utc).replace(tzinfo=None)
        finally:
            transaction.rollback()


def test_mysql_lease_slot_concurrent_insert_has_one_winner(mysql_engine: Engine) -> None:
    seed_session = Session(mysql_engine)
    user, hospital, pool, environment, instance = _seed_runtime_rows(seed_session)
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
    seed_session.add_all([first, second])
    seed_session.flush()
    user_id = user.id
    hospital_id = hospital.id
    pool_id = pool.id
    environment_id = environment.id
    instance_id = instance.id
    first_id = first.id
    second_id = second.id
    seed_session.commit()
    seed_session.close()

    barrier = threading.Barrier(2)
    connection_ids: list[int] = []
    connection_ids_lock = threading.Lock()

    def attempt(lease_id: uuid.UUID) -> str:
        with Session(mysql_engine) as session:
            try:
                with session.begin():
                    session.execute(text("SET SESSION innodb_lock_wait_timeout = 10"))
                    connection_id = int(
                        session.execute(text("SELECT CONNECTION_ID()")).scalar_one()
                    )
                    with connection_ids_lock:
                        connection_ids.append(connection_id)
                    barrier.wait(timeout=15)
                    session.add(
                        WorkspaceLeaseSlot(workspace_instance_id=instance_id, lease_id=lease_id)
                    )
                    session.flush()
                return "won"
            except CONSTRAINT_ERROR:
                session.rollback()
                return "conflict"

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(attempt, (first_id, second_id)))
        assert len(set(connection_ids)) == 2
        assert sorted(outcomes) == ["conflict", "won"]
        with Session(mysql_engine) as verify_session:
            count = verify_session.scalar(
                select(func.count())
                .select_from(WorkspaceLeaseSlot)
                .where(WorkspaceLeaseSlot.workspace_instance_id == instance_id)
            )
            assert count == 1
    finally:
        with Session(mysql_engine) as cleanup:
            cleanup.execute(
                delete(WorkspaceLeaseSlot).where(
                    WorkspaceLeaseSlot.workspace_instance_id == instance_id
                )
            )
            cleanup.execute(
                delete(WorkspaceLease).where(WorkspaceLease.id.in_([first_id, second_id]))
            )
            cleanup.execute(delete(WorkspaceInstance).where(WorkspaceInstance.id == instance_id))
            cleanup.execute(delete(RemoteEnvironment).where(RemoteEnvironment.id == environment_id))
            cleanup.execute(delete(WorkspacePool).where(WorkspacePool.id == pool_id))
            cleanup.execute(delete(Hospital).where(Hospital.id == hospital_id))
            cleanup.execute(delete(User).where(User.id == user_id))
            cleanup.commit()


def test_mysql_acquire_service_two_connections_has_one_winner(mysql_engine: Engine) -> None:
    """Prove the real scheduler transaction, not only the slot table, races safely."""

    seed_session = Session(mysql_engine)
    user, hospital, pool, environment, instance = _seed_runtime_rows(seed_session)
    user_id = user.id
    hospital_id = hospital.id
    pool_id = pool.id
    environment_id = environment.id
    instance_id = instance.id
    seed_session.commit()
    seed_session.close()
    barrier = threading.Barrier(2)

    def attempt(idempotency_key: str) -> str:
        with Session(mysql_engine) as session:
            try:
                barrier.wait(timeout=15)
                lease = acquire_lease(
                    session,
                    environment_id=environment_id,
                    user_id=user_id,
                    duration_minutes=60,
                    reason="synthetic MySQL race",
                    idempotency_key=idempotency_key,
                )
                return str(lease.id)
            except Exception as exc:
                session.rollback()
                if isinstance(exc, Exception) and getattr(exc, "code", None) == "WORKSPACE_BUSY":
                    return "WORKSPACE_BUSY"
                raise

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(attempt, ("mysql-race-1", "mysql-race-2")))
        assert sum(item == "WORKSPACE_BUSY" for item in outcomes) == 1
        assert next(item for item in outcomes if item != "WORKSPACE_BUSY")
        with Session(mysql_engine) as verify_session:
            assert (
                verify_session.scalar(
                    select(func.count())
                    .select_from(WorkspaceLeaseSlot)
                    .where(WorkspaceLeaseSlot.workspace_instance_id == instance_id)
                )
                == 1
            )
            assert (
                verify_session.scalar(
                    select(func.count())
                    .select_from(WorkspaceLease)
                    .where(WorkspaceLease.workspace_instance_id == instance_id)
                )
                == 1
            )
    finally:
        with Session(mysql_engine) as cleanup:
            lease_ids = list(
                cleanup.scalars(
                    select(WorkspaceLease.id).where(
                        WorkspaceLease.workspace_instance_id == instance_id
                    )
                ).all()
            )
            cleanup.execute(
                delete(WorkspaceLeaseSlot).where(
                    WorkspaceLeaseSlot.workspace_instance_id == instance_id
                )
            )
            cleanup.execute(
                delete(WorkspaceLeaseAcquisition).where(
                    WorkspaceLeaseAcquisition.user_id == user_id
                )
            )
            cleanup.execute(delete(WorkspaceLease).where(WorkspaceLease.id.in_(lease_ids)))
            cleanup.execute(delete(AuditLog).where(AuditLog.actor_user_id == user_id))
            cleanup.execute(delete(WorkspaceInstance).where(WorkspaceInstance.id == instance_id))
            cleanup.execute(delete(RemoteEnvironment).where(RemoteEnvironment.id == environment_id))
            cleanup.execute(delete(WorkspacePool).where(WorkspacePool.id == pool_id))
            cleanup.execute(delete(Hospital).where(Hospital.id == hospital_id))
            cleanup.execute(delete(User).where(User.id == user_id))
            cleanup.commit()
