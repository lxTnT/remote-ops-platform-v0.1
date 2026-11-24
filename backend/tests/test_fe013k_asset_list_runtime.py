from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.api.errors import AppError
from app.db.base import Base
from app.db.models import (
    EnvironmentType,
    Hospital,
    ProxmoxRefreshControl,
    ProxmoxStatus,
    RemoteEnvironment,
    RemoteEnvironmentAsset,
    RemoteEnvironmentStatus,
    User,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
    WorkspacePool,
    WorkspaceReuseStatus,
    utcnow,
)
from app.guacamole.service import _validate_lease_mapping
from app.tasks.proxmox_refresh_scheduler import coverage_metrics, eligibility_reason
from app.workspaces import registration
from app.workspaces.resource_evaluator import (
    evaluate_remote_environment,
    evaluate_remote_environments,
)
from app.workspaces.service import acquire_lease, release_lease, verify_workspace_reuse


def _environment(session: Session, name: str) -> RemoteEnvironment:
    hospital = Hospital(name=name, external_hospital_id=name, feishu_record_id=name)
    environment = RemoteEnvironment(
        hospital=hospital,
        name=name,
        environment_type=EnvironmentType.PRODUCTION,
        workspace_policy=WorkspacePolicy.DEDICATED,
        status=RemoteEnvironmentStatus.ENABLED,
        asset_list_enabled=True,
        file_upload_enabled=False,
        file_download_enabled=False,
    )
    session.add(environment)
    return environment


def _asset(pool: WorkspacePool, key: int, vm_id: int) -> WorkspaceInstance:
    return WorkspaceInstance(
        id=UUID(int=key),
        pool=pool,
        proxmox_node="test-node",
        proxmox_vm_id=vm_id,
        vm_name=f"test-asset-{vm_id}",
        guacamole_connection_id=f"test-connection-{vm_id}",
        status=WorkspaceInstanceStatus.AVAILABLE,
        reuse_status=WorkspaceReuseStatus.READY,
        proxmox_status=ProxmoxStatus.RUNNING,
        proxmox_last_synced_at=utcnow(),
    )


def _link(session: Session, environment: RemoteEnvironment, *assets: WorkspaceInstance) -> None:
    session.add_all(
        RemoteEnvironmentAsset(remote_environment_id=environment.id, workspace_instance_id=asset.id)
        for asset in assets
    )


def _acquire(session: Session, environment: RemoteEnvironment, user: User) -> WorkspaceLease:
    return acquire_lease(
        session,
        environment_id=environment.id,
        user_id=user.id,
        reason="test",
        idempotency_key=str(uuid4()),
    )


def test_overlapping_environment_lists_use_one_slot_and_restore_capacity_after_release() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        first, second = _environment(session, "test-first"), _environment(session, "test-second")
        operator_a, operator_b = User(name="test-a"), User(name="test-b")
        inventory = WorkspacePool(name="test-inventory", enabled=False)
        # Stable IDs make the common asset the first candidate in both lists.
        common, exclusive_a, exclusive_b = (
            _asset(inventory, key, 700 + key) for key in (1, 2, 3)
        )
        session.add_all([
            ProxmoxRefreshControl(id=1, enabled=False),
            operator_a, operator_b, common, exclusive_a, exclusive_b,
        ])
        session.flush()
        _link(session, first, common, exclusive_a)
        _link(session, second, common, exclusive_b)
        session.commit()

        batch = evaluate_remote_environments(session, [first.id, second.id])
        assert batch[first.id].availability_summary.capacity_total == 2
        assert batch[second.id].availability_summary.capacity_total == 2
        assert set(batch[first.id].safe_instance_ids) == {common.id, exclusive_a.id}
        assert set(batch[second.id].safe_instance_ids) == {common.id, exclusive_b.id}

        first_lease = _acquire(session, first, operator_a)
        assert first_lease.workspace_instance_id == common.id
        assert _validate_lease_mapping(session, lease=first_lease, instance=common).id == first.id
        with pytest.raises(AppError) as invalid:
            _validate_lease_mapping(session, lease=first_lease, instance=exclusive_b)
        assert invalid.value.code == "WORKSPACE_SESSION_INCONSISTENT"
        with pytest.raises(AppError) as active:
            verify_workspace_reuse(
                session, instance_id=common.id, actor_user_id=operator_a.id, idempotency_key="test"
            )
        assert active.value.code == "WORKSPACE_IN_USE"
        second_before = evaluate_remote_environment(session, second.id)
        assert second_before.safe_instance_ids == (exclusive_b.id,)
        second_lease = _acquire(session, second, operator_b)
        assert second_lease.workspace_instance_id == exclusive_b.id
        slots = list(session.scalars(select(WorkspaceLeaseSlot.workspace_instance_id)))
        assert set(slots) == {common.id, exclusive_b.id}

        # This lease never opened a remote session. The established no-launch
        # release gate still clears the slot and reports reuse from evidence.
        released = release_lease(session, lease_id=first_lease.id, user_id=operator_a.id)
        assert released.status == WorkspaceLeaseStatus.RELEASED
        assert evaluate_remote_environment(session, second.id).safe_instance_ids == (common.id,)
        assert eligibility_reason(session, common, utcnow()) is None
        assert coverage_metrics(session, utcnow())["eligible"] == 2

        # Removing a retired lease's original association retains the lease
        # history and does not quarantine the still-listed physical asset.
        link = session.get(RemoteEnvironmentAsset, (first.id, common.id))
        assert link is not None
        session.delete(link)
        session.commit()
        assert eligibility_reason(session, common, utcnow()) is None
        assert coverage_metrics(session, utcnow())["eligible"] == 2
        assert evaluate_remote_environment(session, first.id).safe_instance_ids == (exclusive_a.id,)
    engine.dispose()


def test_empty_modern_list_does_not_fall_back_to_physical_dedicated_owner() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        environment = _environment(session, "test-empty")
        instance = _asset(WorkspacePool(name="test-unused", enabled=False), 1, 701)
        instance.pool = None
        instance.dedicated_environment = environment
        session.add(instance)
        session.commit()

        result = evaluate_remote_environment(session, environment.id)
        assert not result.requestable
        assert result.member_instance_ids == ()
        assert result.availability_summary.capacity_total == 0
        assert eligibility_reason(session, instance, utcnow()) == "ENVIRONMENT_DISABLED"

        _link(session, environment, instance)
        environment.status = RemoteEnvironmentStatus.CONFIGURING
        session.commit()
        result = evaluate_remote_environment(session, environment.id)
        assert result.availability_summary.capacity_total == 1
        assert result.availability_summary.capacity_confirmed_available == 0
        assert not result.requestable
    engine.dispose()


def test_migrated_disabled_pool_preserves_gate_until_explicit_edit() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        environment = _environment(session, "test-migrated")
        pool = WorkspacePool(name="test-old-pool", enabled=False, compatibility_key="test-match")
        instance = _asset(pool, 1, 701)
        instance.compatibility_key = pool.compatibility_key
        environment.workspace_policy = WorkspacePolicy.POOL
        environment.workspace_pool = pool
        session.add(instance)
        session.flush()
        _link(session, environment, instance)
        session.commit()

        before = evaluate_remote_environment(session, environment.id)
        assert not before.requestable
        assert before.availability_summary.capacity_total == 1
        assert before.availability_summary.capacity_confirmed_available == 0
        assert "WORKSPACE_POOL_DISABLED" in before.reason_codes
        assert eligibility_reason(session, instance, utcnow()) == "POOL_DISABLED"

        environment.workspace_policy = WorkspacePolicy.DEDICATED
        environment.workspace_pool = None
        session.commit()
        assert evaluate_remote_environment(session, environment.id).requestable
        assert eligibility_reason(session, instance, utcnow()) is None
    engine.dispose()


def test_legacy_dedicated_certificate_exception_does_not_extend_to_other_test_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = RemoteEnvironment(
        id=uuid4(),
        workspace_policy=WorkspacePolicy.DEDICATED,
        environment_type=EnvironmentType.TEST,
        asset_list_enabled=True,
    )
    other = RemoteEnvironment(
        id=uuid4(),
        workspace_policy=WorkspacePolicy.DEDICATED,
        environment_type=EnvironmentType.TEST,
        asset_list_enabled=True,
    )
    instance = WorkspaceInstance(
        dedicated_environment_id=original.id,
        proxmox_node="test-node",
        proxmox_vm_id=701,
        guacamole_connection_id="test-connection",
        registration_source_marker="test-origin",
    )
    source = SimpleNamespace(
        permits=lambda *_: True,
        declared=(
            {
                "connection_id": "test-connection",
                "certificate_policy": "TEST_DEDICATED_EXCEPTION",
            },
        ),
    )
    monkeypatch.setattr(registration, "current_source", lambda: source)

    assert registration.admission_reason(instance, environment=original) is None
    assert registration.admission_reason(instance, environment=other) == (
        "CATALOG_OPTION_SOURCE_UNAVAILABLE"
    )
