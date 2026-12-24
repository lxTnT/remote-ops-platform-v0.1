from __future__ import annotations

import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.remote_environments import WorkspaceOccupancyResponse, remote_environment_response
from app.db.base import Base
from app.db.models import (
    EnvironmentType,
    Hospital,
    ProxmoxStatus,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    ResourceOnboardingOperation,
    VmSnapshotOperation,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspacePolicy,
    WorkspacePool,
    WorkspaceReuseStatus,
)
from app.workspaces.resource_evaluator import evaluate_remote_environment
from app.workspaces.vm_power import VmPowerControl


def _factory() -> sessionmaker[Session]:
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(
        engine,
        tables=[
            Hospital.__table__,
            WorkspacePool.__table__,
            RemoteEnvironment.__table__,
            WorkspaceInstance.__table__,
            VmPowerControl.__table__,
            VmSnapshotOperation.__table__,
            ResourceOnboardingOperation.__table__,
        ],
    )
    return sessionmaker(bind=engine, class_=Session, expire_on_commit=False)


def _seed_pool(
    session: Session,
    *,
    now: datetime,
    instance_overrides: list[dict[str, object]] | None = None,
    environment_status: RemoteEnvironmentStatus = RemoteEnvironmentStatus.ENABLED,
    pool_enabled: bool = True,
) -> tuple[RemoteEnvironment, list[WorkspaceInstance]]:
    hospital = Hospital(
        id=uuid.uuid4(),
        external_hospital_id=f"fe012-summary-{uuid.uuid4().hex}",
        feishu_record_id=f"fe012-summary-{uuid.uuid4().hex}",
        name="脱敏摘要医院",
        source_status="ACTIVE",
        enabled=True,
    )
    pool = WorkspacePool(
        id=uuid.uuid4(),
        name="脱敏摘要共享池",
        pool_type="SHARED",
        compatibility_key="summary-compatible",
        enabled=pool_enabled,
    )
    environment = RemoteEnvironment(
        id=uuid.uuid4(),
        hospital=hospital,
        name="脱敏摘要环境",
        environment_type=EnvironmentType.TEST,
        workspace_policy=WorkspacePolicy.POOL,
        workspace_pool=pool,
        status=environment_status,
    )
    instances: list[WorkspaceInstance] = []
    for vm_id, overrides in enumerate(instance_overrides or [], start=1):
        values: dict[str, object] = {
            "id": uuid.uuid4(),
            "pool": pool,
            "proxmox_node": "summary-node",
            "proxmox_vm_id": vm_id,
            "vm_name": f"摘要工作空间-{vm_id}",
            "compatibility_key": "summary-compatible",
            "status": WorkspaceInstanceStatus.AVAILABLE,
            "reuse_status": WorkspaceReuseStatus.READY,
            "guacamole_connection_id": f"summary-connection-{vm_id}",
            "proxmox_status": ProxmoxStatus.RUNNING,
            "proxmox_last_synced_at": now - timedelta(seconds=30),
        }
        values.update(overrides)
        instances.append(WorkspaceInstance(**values))
    session.add_all([hospital, pool, environment, *instances])
    session.commit()
    return environment, instances


def _dispose_factory(factory: sessionmaker[Session]) -> None:
    Base.metadata.drop_all(
        factory.kw["bind"],
        tables=[
            WorkspaceInstance.__table__,
            RemoteEnvironment.__table__,
            WorkspacePool.__table__,
            Hospital.__table__,
            VmPowerControl.__table__,
            VmSnapshotOperation.__table__,
            ResourceOnboardingOperation.__table__,
        ],
    )
    factory.kw["bind"].dispose()


def test_mixed_pool_summary_separates_confirmed_unknown_and_unavailable(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.workspaces.resource_evaluator._active_instance_ids",
        lambda _session, _instance_ids, *, for_update: set(),
    )
    factory = _factory()
    now = datetime(2026, 9, 12, 12, 0, 0)
    try:
        with factory() as session:
            hospital = Hospital(
                id=uuid.uuid4(),
                external_hospital_id="fe012-summary-hospital",
                feishu_record_id="fe012-summary-record",
                name="脱敏医院",
                source_status="ACTIVE",
                enabled=True,
            )
            pool = WorkspacePool(
                id=uuid.uuid4(),
                name="脱敏摘要共享池",
                pool_type="SHARED",
                compatibility_key="summary-compatible",
                enabled=True,
            )
            environment = RemoteEnvironment(
                id=uuid.uuid4(),
                hospital=hospital,
                name="脱敏摘要环境",
                environment_type=EnvironmentType.TEST,
                workspace_policy=WorkspacePolicy.POOL,
                workspace_pool=pool,
                status=RemoteEnvironmentStatus.ENABLED,
            )

            def instance(vm_id: int, **overrides: object) -> WorkspaceInstance:
                values: dict[str, object] = {
                    "id": uuid.uuid4(),
                    "pool": pool,
                    "proxmox_node": "summary-node",
                    "proxmox_vm_id": vm_id,
                    "vm_name": f"摘要工作空间-{vm_id}",
                    "compatibility_key": "summary-compatible",
                    "status": WorkspaceInstanceStatus.AVAILABLE,
                    "reuse_status": WorkspaceReuseStatus.READY,
                    "guacamole_connection_id": f"summary-connection-{vm_id}",
                    "proxmox_status": ProxmoxStatus.RUNNING,
                    "proxmox_last_synced_at": now - timedelta(seconds=30),
                }
                values.update(overrides)
                return WorkspaceInstance(**values)

            confirmed = instance(1)
            stale = instance(
                2,
                proxmox_last_synced_at=now - timedelta(hours=1),
            )
            failed = instance(
                3,
                proxmox_last_error_at=now,
                proxmox_last_error_code="PROVIDER_TIMEOUT",
            )
            stopped = instance(
                4,
                proxmox_status=ProxmoxStatus.STOPPED,
            )
            session.add_all([hospital, pool, environment, confirmed, stale, failed, stopped])
            session.commit()

            evaluation = evaluate_remote_environment(
                session,
                environment.id,
                now=now,
                max_age_seconds=900,
            )

            summary = evaluation.availability_summary
            assert summary.capacity_confirmed_available == 1
            assert summary.capacity_unknown == 2
            assert summary.capacity_unavailable == 1
            assert summary.capacity_total == 4
            assert summary.capacity_state == "PARTIAL"
            assert summary.observation_state == "MIXED"
            assert summary.state == "AVAILABLE"
            assert evaluation.safe_instance_ids == (confirmed.id,)

            response = remote_environment_response(
                environment,
                evaluation=evaluation,
                include_evaluation=True,
            )
            payload = response.model_dump(mode="json")
            assert payload["availability_summary"]["capacity_total"] == 4
            assert isinstance(payload["evaluation"]["member_count"], int)
            assert isinstance(payload["evaluation"]["safe_member_count"], int)

            legacy_payload = remote_environment_response(environment).model_dump(mode="json")
            assert legacy_payload["availability_summary"]["state"] == "PENDING_UPDATE"
            assert legacy_payload["availability_summary"]["capacity_state"] == "UNKNOWN"
    finally:
        Base.metadata.drop_all(
            factory.kw["bind"],
            tables=[
                WorkspaceInstance.__table__,
                RemoteEnvironment.__table__,
                WorkspacePool.__table__,
                Hospital.__table__,
            ],
        )
        factory.kw["bind"].dispose()


def test_summary_priority_keeps_environment_gates_and_reuse_busy_out_of_confirmed(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        "app.workspaces.resource_evaluator._active_instance_ids",
        lambda _session, _instance_ids, *, for_update: set(),
    )
    factory = _factory()
    now = datetime(2026, 9, 12, 12, 0, 0)
    try:
        with factory() as session:
            hospital = Hospital(
                id=uuid.uuid4(),
                external_hospital_id="fe012-summary-priority-hospital",
                feishu_record_id="fe012-summary-priority-record",
                name="脱敏医院",
                source_status="ACTIVE",
                enabled=True,
            )
            pool = WorkspacePool(
                id=uuid.uuid4(),
                name="脱敏优先级共享池",
                pool_type="SHARED",
                compatibility_key="summary-priority-compatible",
                enabled=False,
            )
            environment = RemoteEnvironment(
                id=uuid.uuid4(),
                hospital=hospital,
                name="脱敏优先级环境",
                environment_type=EnvironmentType.TEST,
                workspace_policy=WorkspacePolicy.POOL,
                workspace_pool=pool,
                status=RemoteEnvironmentStatus.ENABLED,
            )
            instance = WorkspaceInstance(
                id=uuid.uuid4(),
                pool=pool,
                proxmox_node="summary-priority-node",
                proxmox_vm_id=100,
                vm_name="优先级工作空间",
                compatibility_key="summary-priority-compatible",
                status=WorkspaceInstanceStatus.AVAILABLE,
                reuse_status=WorkspaceReuseStatus.READY,
                guacamole_connection_id="summary-priority-connection",
                proxmox_status=ProxmoxStatus.RUNNING,
                proxmox_last_synced_at=now,
            )
            session.add_all([hospital, pool, environment, instance])
            session.commit()

            gated = evaluate_remote_environment(
                session,
                environment.id,
                now=now,
                max_age_seconds=900,
            ).availability_summary
            assert gated.state == "CONFIGURATION_ERROR"
            assert (gated.capacity_confirmed_available, gated.capacity_unknown) == (0, 0)
            assert gated.capacity_unavailable == gated.capacity_total == 1

            pool.enabled = True
            instance.reuse_status = WorkspaceReuseStatus.CLEANUP_REQUIRED
            session.commit()
            busy = evaluate_remote_environment(
                session,
                environment.id,
                now=now,
                max_age_seconds=900,
            ).availability_summary
            assert busy.state == "BUSY_OR_BLOCKED"
            assert (busy.capacity_confirmed_available, busy.capacity_unknown) == (0, 0)
            assert busy.capacity_unavailable == busy.capacity_total == 1
    finally:
        Base.metadata.drop_all(
            factory.kw["bind"],
            tables=[
                WorkspaceInstance.__table__,
                RemoteEnvironment.__table__,
                WorkspacePool.__table__,
                Hospital.__table__,
            ],
        )
        factory.kw["bind"].dispose()


def test_binding_changed_marker_keeps_old_snapshot_pending_until_new_result(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.workspaces.resource_evaluator._active_instance_ids",
        lambda _session, _instance_ids, *, for_update: set(),
    )
    factory = _factory()
    now = datetime(2026, 9, 12, 12, 0, 0)
    try:
        with factory() as session:
            hospital = Hospital(
                id=uuid.uuid4(),
                external_hospital_id="fe012-summary-binding-hospital",
                feishu_record_id="fe012-summary-binding-record",
                name="脱敏医院",
                source_status="ACTIVE",
                enabled=True,
            )
            environment = RemoteEnvironment(
                id=uuid.uuid4(),
                hospital=hospital,
                name="脱敏绑定环境",
                environment_type=EnvironmentType.TEST,
                workspace_policy=WorkspacePolicy.DEDICATED,
                status=RemoteEnvironmentStatus.ENABLED,
            )
            instance = WorkspaceInstance(
                id=uuid.uuid4(),
                dedicated_environment_id=environment.id,
                proxmox_node="summary-binding-node",
                proxmox_vm_id=200,
                vm_name="绑定工作空间",
                status=WorkspaceInstanceStatus.AVAILABLE,
                reuse_status=WorkspaceReuseStatus.READY,
                guacamole_connection_id="summary-binding-connection",
                proxmox_status=ProxmoxStatus.RUNNING,
                proxmox_last_synced_at=now,
                proxmox_status_reason="binding_changed",
            )
            session.add_all([hospital, environment, instance])
            session.commit()

            pending = evaluate_remote_environment(
                session,
                environment.id,
                now=now,
                max_age_seconds=900,
            )
            assert pending.availability_summary.state == "PENDING_UPDATE"
            assert pending.safe_instance_ids == ()
            assert "INSTANCE_PROXMOX_STALE" in pending.members[0].reason_codes

            instance.observation_result = "FAILURE"
            session.commit()
            failed = evaluate_remote_environment(
                session,
                environment.id,
                now=now,
                max_age_seconds=900,
            )
            assert failed.availability_summary.state == "CHECK_FAILED"

            instance.observation_result = "SUCCESS"
            instance.proxmox_status_reason = "provider_status"
            session.commit()
            recovered = evaluate_remote_environment(
                session,
                environment.id,
                now=now,
                max_age_seconds=900,
            )
            assert recovered.availability_summary.state == "AVAILABLE"
            assert recovered.safe_instance_ids == (instance.id,)
    finally:
        Base.metadata.drop_all(
            factory.kw["bind"],
            tables=[
                WorkspaceInstance.__table__,
                RemoteEnvironment.__table__,
                Hospital.__table__,
            ],
        )
        factory.kw["bind"].dispose()


def test_all_stale_members_are_unknown_and_never_confirmed(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.workspaces.resource_evaluator._active_instance_ids",
        lambda _session, _instance_ids, *, for_update: set(),
    )
    factory = _factory()
    now = datetime(2026, 9, 12, 12, 0, 0)
    try:
        with factory() as session:
            environment, instances = _seed_pool(
                session,
                now=now,
                instance_overrides=[
                    {"proxmox_last_synced_at": now - timedelta(minutes=16)},
                    {"proxmox_last_synced_at": now - timedelta(hours=4)},
                ],
            )

            evaluation = evaluate_remote_environment(
                session,
                environment.id,
                now=now,
                max_age_seconds=900,
            )

            summary = evaluation.availability_summary
            assert summary.state == "PENDING_UPDATE"
            assert summary.observation_state == "PENDING_UPDATE"
            assert (
                summary.capacity_confirmed_available,
                summary.capacity_unknown,
                summary.capacity_unavailable,
                summary.capacity_total,
                summary.capacity_state,
            ) == (0, len(instances), 0, len(instances), "UNKNOWN")
            assert evaluation.safe_instance_ids == ()
    finally:
        _dispose_factory(factory)


@pytest.mark.parametrize(
    "proxmox_status",
    [
        ProxmoxStatus.STOPPED,
        ProxmoxStatus.PAUSED,
        ProxmoxStatus.UNKNOWN,
        ProxmoxStatus.ERROR,
    ],
    ids=["stopped", "paused", "unknown", "persistent-error"],
)
def test_persistent_non_running_states_are_exactly_unavailable(
    monkeypatch,
    proxmox_status: ProxmoxStatus,
) -> None:
    monkeypatch.setattr(
        "app.workspaces.resource_evaluator._active_instance_ids",
        lambda _session, _instance_ids, *, for_update: set(),
    )
    factory = _factory()
    now = datetime(2026, 9, 12, 12, 0, 0)
    try:
        with factory() as session:
            environment, instances = _seed_pool(
                session,
                now=now,
                instance_overrides=[{"proxmox_status": proxmox_status}],
            )

            evaluation = evaluate_remote_environment(
                session,
                environment.id,
                now=now,
                max_age_seconds=900,
            )

            summary = evaluation.availability_summary
            assert summary.state == "NOT_RUNNING"
            assert summary.observation_state == "NOT_RUNNING"
            assert (
                summary.capacity_confirmed_available,
                summary.capacity_unknown,
                summary.capacity_unavailable,
                summary.capacity_total,
                summary.capacity_state,
            ) == (0, 0, 1, 1, "EXACT")
            assert evaluation.safe_instance_ids == ()
            assert "INSTANCE_PROXMOX_NOT_RUNNING" in evaluation.members[0].reason_codes
            assert instances[0].proxmox_status == proxmox_status
    finally:
        _dispose_factory(factory)


def test_disabled_environment_wins_over_member_observation_states(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.workspaces.resource_evaluator._active_instance_ids",
        lambda _session, _instance_ids, *, for_update: set(),
    )
    factory = _factory()
    now = datetime(2026, 9, 12, 12, 0, 0)
    try:
        with factory() as session:
            environment, instances = _seed_pool(
                session,
                now=now,
                environment_status=RemoteEnvironmentStatus.DISABLED,
                instance_overrides=[
                    {"proxmox_last_synced_at": now},
                    {"proxmox_last_synced_at": now - timedelta(hours=1)},
                ],
            )
            evaluation = evaluate_remote_environment(
                session,
                environment.id,
                now=now,
                max_age_seconds=900,
            )

            summary = evaluation.availability_summary
            assert summary.state == "DISABLED"
            assert summary.capacity_confirmed_available == 0
            assert summary.capacity_unknown == 0
            assert summary.capacity_unavailable == len(instances)
            assert summary.capacity_total == len(instances)
            assert summary.capacity_state == "EXACT"
            assert evaluation.computed_state.value == "DISABLED"
    finally:
        _dispose_factory(factory)


def test_empty_pool_is_exact_zero_and_configuration_error(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.workspaces.resource_evaluator._active_instance_ids",
        lambda _session, _instance_ids, *, for_update: set(),
    )
    factory = _factory()
    now = datetime(2026, 9, 12, 12, 0, 0)
    try:
        with factory() as session:
            environment, instances = _seed_pool(session, now=now)
            evaluation = evaluate_remote_environment(
                session,
                environment.id,
                now=now,
                max_age_seconds=900,
            )

            summary = evaluation.availability_summary
            assert instances == []
            assert summary.state == "CONFIGURATION_ERROR"
            assert (
                summary.capacity_confirmed_available,
                summary.capacity_unknown,
                summary.capacity_unavailable,
                summary.capacity_total,
                summary.capacity_state,
            ) == (0, 0, 0, 0, "EXACT")
            assert evaluation.safe_instance_ids == ()
    finally:
        _dispose_factory(factory)


def test_fresh_running_member_with_active_fact_is_busy_and_unavailable(monkeypatch) -> None:
    factory = _factory()
    now = datetime(2026, 9, 12, 12, 0, 0)
    try:
        with factory() as session:
            environment, instances = _seed_pool(
                session,
                now=now,
                instance_overrides=[{"proxmox_last_synced_at": now}],
            )
            monkeypatch.setattr(
                "app.workspaces.resource_evaluator._active_instance_ids",
                lambda _session, _instance_ids, *, for_update: {instances[0].id},
            )
            evaluation = evaluate_remote_environment(
                session,
                environment.id,
                now=now,
                max_age_seconds=900,
            )

            summary = evaluation.availability_summary
            assert summary.state == "BUSY_OR_BLOCKED"
            assert (
                summary.capacity_confirmed_available,
                summary.capacity_unknown,
                summary.capacity_unavailable,
                summary.capacity_total,
                summary.capacity_state,
            ) == (0, 0, 1, 1, "EXACT")
            assert evaluation.safe_instance_ids == ()
            assert "INSTANCE_ACTIVE_FACTS" in evaluation.members[0].reason_codes
    finally:
        _dispose_factory(factory)


def test_future_snapshot_is_pending_update_and_not_confirmed(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.workspaces.resource_evaluator._active_instance_ids",
        lambda _session, _instance_ids, *, for_update: set(),
    )
    factory = _factory()
    now = datetime(2026, 9, 12, 12, 0, 0)
    try:
        with factory() as session:
            environment, _instances = _seed_pool(
                session,
                now=now,
                instance_overrides=[
                    {"proxmox_last_synced_at": now + timedelta(seconds=5)},
                ],
            )
            evaluation = evaluate_remote_environment(
                session,
                environment.id,
                now=now,
                max_age_seconds=900,
            )

            summary = evaluation.availability_summary
            assert summary.state == "PENDING_UPDATE"
            assert summary.observation_state == "PENDING_UPDATE"
            assert summary.capacity_confirmed_available == 0
            assert summary.capacity_unknown == 1
            assert summary.capacity_unavailable == 0
            assert summary.capacity_state == "UNKNOWN"
            assert evaluation.safe_instance_ids == ()
    finally:
        _dispose_factory(factory)


def test_legacy_nullable_occupancy_capacity_fields_remain_nullable() -> None:
    factory = _factory()
    now = datetime(2026, 9, 12, 12, 0, 0)
    try:
        with factory() as session:
            environment, _instances = _seed_pool(session, now=now)
            occupancy = WorkspaceOccupancyResponse(
                state="AVAILABLE",
                observed_at=now,
                capacity_total=None,
                capacity_available=None,
            )
            payload = remote_environment_response(
                environment,
                occupancy=occupancy,
            ).model_dump(mode="json")

            assert payload["occupancy"]["capacity_total"] is None
            assert payload["occupancy"]["capacity_available"] is None
            assert isinstance(payload["availability_summary"]["capacity_total"], int)
            assert isinstance(payload["availability_summary"]["capacity_unknown"], int)
    finally:
        _dispose_factory(factory)


def test_generation_zero_legacy_observation_times_fall_back_to_snapshot(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.workspaces.resource_evaluator._active_instance_ids",
        lambda _session, _instance_ids, *, for_update: set(),
    )
    factory = _factory()
    now = datetime(2026, 9, 12, 12, 0, 0)
    legacy_synced_at = now - timedelta(minutes=5)
    try:
        with factory() as session:
            environment, instances = _seed_pool(
                session,
                now=now,
                instance_overrides=[
                    {
                        "proxmox_last_synced_at": legacy_synced_at,
                        "observation_generation": 0,
                        "observation_applied_generation": 0,
                        "observation_binding_revision": 0,
                        "observation_settled_generation": 0,
                        "observation_started_at": None,
                        "observation_received_at": None,
                        "observation_result": None,
                    },
                ],
            )
            evaluation = evaluate_remote_environment(
                session,
                environment.id,
                now=now,
                max_age_seconds=900,
            )

            member = evaluation.members[0]
            summary = evaluation.availability_summary
            assert instances[0].observation_generation == 0
            assert member.last_success_at == legacy_synced_at
            assert member.last_attempt_at == legacy_synced_at
            assert summary.last_success_at == legacy_synced_at
            assert summary.last_attempt_at == legacy_synced_at
    finally:
        _dispose_factory(factory)
