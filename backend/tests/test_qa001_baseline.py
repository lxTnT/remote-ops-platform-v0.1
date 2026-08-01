"""QA-001 persistence invariants for the future workspace/lease workflows.

The workspace acquisition/release service is intentionally out of scope for
the current P1 batch.  These tests therefore exercise the persistence
invariants that must remain true when that service is added: documented state
values, lease timestamp checks, one current slot per instance, and safe
replacement of a released slot while keeping lease history.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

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
    utcnow,
)


@pytest.fixture
def qa_engine():
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(dbapi_connection: object, _connection_record: object) -> None:
        cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
        finally:
            cursor.close()

    Base.metadata.create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()


def _seed_workspace(session: Session) -> tuple[User, RemoteEnvironment, WorkspaceInstance]:
    suffix = uuid.uuid4().hex
    user = User(
        feishu_user_id=f"qa-user-{suffix}",
        name="脱敏测试用户",
        role=UserRole.OPERATOR,
        status=UserStatus.ACTIVE,
    )
    hospital = Hospital(
        external_hospital_id=f"qa-hospital-{suffix}",
        feishu_record_id=f"qa-record-{suffix}",
        name="脱敏测试医院",
        source_status="ACTIVE",
        enabled=True,
    )
    session.add_all([user, hospital])
    session.flush()
    environment = RemoteEnvironment(
        hospital_id=hospital.id,
        name="脱敏生产环境",
        environment_type=EnvironmentType.PRODUCTION,
        workspace_policy=WorkspacePolicy.DEDICATED,
        status=RemoteEnvironmentStatus.ENABLED,
    )
    session.add(environment)
    session.flush()
    instance = WorkspaceInstance(
        dedicated_environment_id=environment.id,
        proxmox_node="qa-node",
        proxmox_vm_id=100,
        vm_name="qa-vm",
        status=WorkspaceInstanceStatus.AVAILABLE,
    )
    session.add(instance)
    session.flush()
    return user, environment, instance


def _lease(
    user: User,
    environment: RemoteEnvironment,
    instance: WorkspaceInstance,
    *,
    status: WorkspaceLeaseStatus = WorkspaceLeaseStatus.ACTIVE,
    started_at=None,
    expected_end_at=None,
) -> WorkspaceLease:
    started = started_at or utcnow()
    return WorkspaceLease(
        workspace_instance_id=instance.id,
        remote_environment_id=environment.id,
        user_id=user.id,
        status=status,
        started_at=started,
        expected_end_at=expected_end_at or started + timedelta(hours=4),
    )


def test_workspace_and_lease_state_contract_matches_scheduler_design() -> None:
    assert {state.value for state in WorkspaceInstanceStatus} == {
        "PROVISIONING",
        "AVAILABLE",
        "LEASED",
        "IN_USE",
        "DISCONNECTED",
        "RELEASING",
        "MAINTENANCE",
        "OFFLINE",
        "ERROR",
    }
    assert {state.value for state in WorkspaceLeaseStatus} == {
        "LEASED",
        "IN_USE",
        "DISCONNECTED",
        "RELEASING",
        "RELEASED",
        "EXPIRED",
        "FORCE_RELEASED",
    }


def test_invalid_lease_time_ranges_are_rejected_by_database(qa_engine) -> None:
    with Session(qa_engine) as session:
        user, environment, instance = _seed_workspace(session)
        started = utcnow()
        invalid = _lease(
            user,
            environment,
            instance,
            started_at=started,
            expected_end_at=started - timedelta(seconds=1),
        )
        session.add(invalid)
        with pytest.raises(IntegrityError):
            session.flush()


def test_released_slot_can_be_replaced_without_deleting_lease_history(qa_engine) -> None:
    with Session(qa_engine) as session:
        user, environment, instance = _seed_workspace(session)
        first = _lease(user, environment, instance)
        session.add(first)
        session.flush()
        first_id = first.id
        session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=first.id))
        session.flush()

        second = _lease(user, environment, instance)
        session.add(second)
        session.flush()
        with pytest.raises(IntegrityError), session.begin_nested():
            session.add(
                WorkspaceLeaseSlot(
                    workspace_instance_id=instance.id,
                    lease_id=second.id,
                )
            )
            session.flush()

        # A release operation removes only the current slot; the historical
        # lease row remains available for audit and subsequent assertions.
        with Session(qa_engine) as verify:
            first = verify.get(WorkspaceLease, first_id)
            assert first is not None
            first.status = WorkspaceLeaseStatus.RELEASED
            first.released_at = utcnow()
            verify.flush()
            slot = verify.get(WorkspaceLeaseSlot, instance.id)
            assert slot is not None
            verify.delete(slot)
            verify.commit()

        with Session(qa_engine) as replacement:
            replacement_lease = _lease(user, environment, instance)
            replacement.add(replacement_lease)
            replacement.flush()
            replacement.add(
                WorkspaceLeaseSlot(
                    workspace_instance_id=instance.id,
                    lease_id=replacement_lease.id,
                )
            )
            replacement.commit()
            retained = replacement.get(WorkspaceLease, first_id)
            assert retained is not None
            assert retained.status == WorkspaceLeaseStatus.RELEASED


def test_release_timestamp_before_start_is_rejected(qa_engine) -> None:
    with Session(qa_engine) as session:
        user, environment, instance = _seed_workspace(session)
        started = utcnow()
        invalid = _lease(
            user,
            environment,
            instance,
            started_at=started,
            expected_end_at=started + timedelta(hours=1),
        )
        invalid.released_at = started - timedelta(seconds=1)
        invalid.status = WorkspaceLeaseStatus.RELEASED
        session.add(invalid)
        with pytest.raises(IntegrityError):
            session.flush()
