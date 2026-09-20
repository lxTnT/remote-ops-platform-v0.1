"""D-110 S1 regressions for the shared Proxmox refresh facade."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.api.errors import AppError
from app.db.base import Base
from app.db.models import (
    EnvironmentType,
    Hospital,
    ProxmoxStatus,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    User,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspacePolicy,
)
from app.proxmox.provider import (
    ProxmoxFailureReason,
    ProxmoxProviderError,
    ProxmoxVmSnapshot,
)
from app.proxmox.service import (
    _locked_instance,
    invalidate_observation_binding,
    refresh_workspace_instance,
)


@pytest.fixture
def facade_db(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'facade.db').as_posix()}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    instance_id = uuid4()
    actor_id = uuid4()
    with factory() as session:
        hospital = Hospital(
            name="synthetic",
            external_hospital_id=f"synthetic-{uuid4().hex}",
            feishu_record_id=f"record-{uuid4().hex}",
        )
        session.add_all([hospital, User(id=actor_id, name="synthetic")])
        session.flush()
        environment = RemoteEnvironment(
            hospital_id=hospital.id,
            name="synthetic",
            environment_type=EnvironmentType.TEST,
            workspace_policy=WorkspacePolicy.DEDICATED,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        session.add(environment)
        session.flush()
        session.add(
            WorkspaceInstance(
                id=instance_id,
                proxmox_node="synthetic-node",
                proxmox_vm_id=1,
                dedicated_environment_id=environment.id,
                vm_name="synthetic-vm",
                status=WorkspaceInstanceStatus.AVAILABLE,
            )
        )
        session.commit()
    try:
        yield factory, instance_id, actor_id
    finally:
        engine.dispose()


def _snapshot(status: ProxmoxStatus) -> ProxmoxVmSnapshot:
    return ProxmoxVmSnapshot(
        node="synthetic-node",
        vm_id=1,
        name="synthetic-pve-name",
        status=status,
        uptime_seconds=1,
        cpu_usage=0.1,
        memory_used_bytes=1,
        memory_max_bytes=2,
        collected_at=datetime.now(timezone.utc).replace(tzinfo=None),
    )


_OBSERVATION_FIELDS = (
    "proxmox_status",
    "proxmox_status_reason",
    "proxmox_observed_name",
    "proxmox_uptime_seconds",
    "proxmox_cpu_usage",
    "proxmox_memory_used_bytes",
    "proxmox_memory_max_bytes",
    "proxmox_last_synced_at",
    "proxmox_last_error_at",
    "proxmox_last_error_code",
    "observation_generation",
    "observation_applied_generation",
    "observation_settled_generation",
    "observation_binding_revision",
    "observation_started_at",
    "observation_received_at",
    "observation_deadline_at",
    "observation_binding_hash",
    "proxmox_refresh_claim_hash",
    "proxmox_refresh_claim_until",
    "proxmox_refresh_next_attempt_at",
    "proxmox_refresh_failure_count",
    "observation_result",
)


def _observation_state(instance: WorkspaceInstance) -> tuple[object, ...]:
    return tuple(getattr(instance, field) for field in _OBSERVATION_FIELDS)


class _ScenarioProvider:
    def __init__(self, result: str, status: ProxmoxStatus, before=None) -> None:
        self.result = result
        self.status = status
        self.before = before

    def get_vm_status(self, **kwargs) -> ProxmoxVmSnapshot:
        del kwargs
        if self.before is not None:
            self.before()
        if self.result == "failure":
            raise ProxmoxProviderError(ProxmoxFailureReason.TIMEOUT)
        if self.result == "generic":
            raise RuntimeError("synthetic provider failure")
        return _snapshot(self.status)


@pytest.mark.parametrize("newer_result", ["success", "failure"])
@pytest.mark.parametrize("old_result", ["success", "failure", "generic"])
def test_facade_completion_reloads_same_session_generation_for_both_paths(
    facade_db, newer_result: str, old_result: str
) -> None:
    """A stale facade result cannot replace a newer success or failure."""

    factory, instance_id, actor_id = facade_db
    newer_state: dict[str, tuple[object, ...]] = {}

    def run_newer() -> None:
        with factory() as newer_session:
            if newer_result == "failure":
                with pytest.raises(AppError) as error:
                    refresh_workspace_instance(
                        newer_session,
                        instance_id=instance_id,
                        actor_user_id=actor_id,
                        provider=_ScenarioProvider("failure", ProxmoxStatus.STOPPED),
                        timeout_seconds=8,
                    )
                assert error.value.code == "PROXMOX_UNAVAILABLE"
            else:
                newer = refresh_workspace_instance(
                    newer_session,
                    instance_id=instance_id,
                    actor_user_id=actor_id,
                    provider=_ScenarioProvider("success", ProxmoxStatus.STOPPED),
                    timeout_seconds=8,
                )
                assert newer.proxmox_status == ProxmoxStatus.STOPPED
        with factory() as check:
            current = check.get(WorkspaceInstance, instance_id)
            assert current is not None
            newer_state["value"] = _observation_state(current)

    provider = _ScenarioProvider(
        old_result,
        ProxmoxStatus.RUNNING,
        before=run_newer,
    )
    with factory() as session:
        with pytest.raises(AppError) as error:
            refresh_workspace_instance(
                session,
                instance_id=instance_id,
                actor_user_id=actor_id,
                provider=provider,
                timeout_seconds=8,
            )
        if old_result == "success":
            assert error.value.code == "PROXMOX_REFRESH_SUPERSEDED"
        else:
            assert error.value.code == "PROXMOX_UNAVAILABLE"

    with factory() as session:
        current = session.get(WorkspaceInstance, instance_id)
        assert current is not None
        assert _observation_state(current) == newer_state["value"]
        assert current.observation_generation == 2
        assert current.observation_applied_generation == 2
        assert current.observation_settled_generation == 2
        if newer_result == "success":
            assert current.proxmox_status == ProxmoxStatus.STOPPED
            assert current.observation_result == "SUCCESS"
            assert current.proxmox_refresh_failure_count == 0
        else:
            assert current.proxmox_status is None
            assert current.observation_result == "FAILURE"
            assert current.proxmox_last_error_code == "timeout"
            assert current.proxmox_refresh_failure_count == 1


def test_facade_completion_fences_binding_aba(facade_db) -> None:
    factory, instance_id, actor_id = facade_db

    def run_binding_aba() -> None:
        with factory() as first:
            instance = first.get(WorkspaceInstance, instance_id)
            assert instance is not None
            instance.proxmox_vm_id = 2
            invalidate_observation_binding(instance)
            first.commit()
        with factory() as second:
            instance = second.get(WorkspaceInstance, instance_id)
            assert instance is not None
            instance.proxmox_vm_id = 1
            invalidate_observation_binding(instance)
            second.commit()

    with factory() as session:
        with pytest.raises(AppError) as error:
            refresh_workspace_instance(
                session,
                instance_id=instance_id,
                actor_user_id=actor_id,
                provider=_ScenarioProvider(
                    "success", ProxmoxStatus.STOPPED, before=run_binding_aba
                ),
                timeout_seconds=8,
            )
        assert error.value.code == "PROXMOX_REFRESH_SUPERSEDED"

    with factory() as session:
        current = session.get(WorkspaceInstance, instance_id)
        assert current is not None
        assert current.proxmox_vm_id == 1
        assert current.observation_generation == 3
        assert current.observation_binding_revision == 2
        assert current.observation_applied_generation == 0
        assert current.observation_result is None
        assert current.proxmox_status is None
        assert current.proxmox_status_reason == "binding_changed"


def test_facade_keeps_newer_business_state_while_refreshing(facade_db) -> None:
    factory, instance_id, actor_id = facade_db

    def run_business_change() -> None:
        with factory() as business:
            instance = business.get(WorkspaceInstance, instance_id)
            assert instance is not None
            instance.status = WorkspaceInstanceStatus.IN_USE
            business.commit()
        with factory() as newer:
            refresh_workspace_instance(
                newer,
                instance_id=instance_id,
                actor_user_id=actor_id,
                provider=_ScenarioProvider("success", ProxmoxStatus.STOPPED),
                timeout_seconds=8,
            )

    with factory() as session:
        with pytest.raises(AppError) as error:
            refresh_workspace_instance(
                session,
                instance_id=instance_id,
                actor_user_id=actor_id,
                provider=_ScenarioProvider(
                    "success", ProxmoxStatus.RUNNING, before=run_business_change
                ),
                timeout_seconds=8,
            )
        assert error.value.code == "PROXMOX_REFRESH_SUPERSEDED"

    with factory() as session:
        current = session.scalar(
            select(WorkspaceInstance).where(WorkspaceInstance.id == instance_id)
        )
        assert current is not None
        assert current.status == WorkspaceInstanceStatus.IN_USE
        assert current.proxmox_status == ProxmoxStatus.STOPPED
        assert current.observation_generation == 2
        assert current.observation_applied_generation == 2


def test_locked_current_read_does_not_commit_pending_business_change(facade_db) -> None:
    factory, instance_id, _actor_id = facade_db

    with factory() as session:
        instance = session.get(WorkspaceInstance, instance_id)
        assert instance is not None
        instance.status = WorkspaceInstanceStatus.IN_USE
        locked = _locked_instance(session, instance_id)
        assert locked.status == WorkspaceInstanceStatus.IN_USE
        assert session.in_transaction()
        session.rollback()

    with factory() as check:
        current = check.get(WorkspaceInstance, instance_id)
        assert current is not None
        assert current.status == WorkspaceInstanceStatus.AVAILABLE
