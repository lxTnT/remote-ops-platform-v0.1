from __future__ import annotations

import uuid
from datetime import timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.base import Base
from app.db.models import (
    EnvironmentType,
    GuacamoleLaunchClaim,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    Hospital,
    ProxmoxStatus,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    RemoteSession,
    User,
    UserRole,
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
from app.workspaces.resource_evaluator import evaluate_remote_environment


def _factory() -> sessionmaker[Session]:
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, class_=Session, expire_on_commit=False)


def _hospital() -> Hospital:
    return Hospital(
        id=uuid.uuid4(),
        external_hospital_id="fe012-hospital-redacted",
        feishu_record_id="fe012-record-redacted",
        name="脱敏医院",
        source_status="ACTIVE",
        enabled=True,
    )


def _safe_instance(**overrides: object) -> WorkspaceInstance:
    values: dict[str, object] = {
        "id": uuid.uuid4(),
        "proxmox_node": "redacted-node",
        "proxmox_vm_id": 1201,
        "vm_name": "脱敏工作空间",
        "guacamole_connection_id": "connection-redacted-1201",
        "status": WorkspaceInstanceStatus.AVAILABLE,
        "reuse_status": WorkspaceReuseStatus.READY,
        "proxmox_status": ProxmoxStatus.RUNNING,
        "proxmox_last_synced_at": utcnow(),
    }
    values.update(overrides)
    if "guacamole_connection_id" not in overrides and "proxmox_vm_id" in overrides:
        values["guacamole_connection_id"] = f"connection-redacted-{overrides['proxmox_vm_id']}"
    return WorkspaceInstance(**values)


def test_dedicated_evaluation_uses_only_safe_members() -> None:
    factory = _factory()
    try:
        with factory() as session:
            hospital = _hospital()
            environment = RemoteEnvironment(
                id=uuid.uuid4(),
                hospital=hospital,
                name="脱敏专属环境",
                environment_type=EnvironmentType.PRODUCTION,
                workspace_policy=WorkspacePolicy.DEDICATED,
                status=RemoteEnvironmentStatus.ENABLED,
            )
            safe = _safe_instance(dedicated_environment=environment)
            bad = _safe_instance(
                proxmox_vm_id=1202,
                dedicated_environment=environment,
                guacamole_connection_id=None,
            )
            session.add_all([hospital, environment, safe, bad])
            session.commit()

            evaluation = evaluate_remote_environment(session, environment.id)

            assert evaluation.requestable is True
            assert evaluation.computed_state.value == "READY"
            assert evaluation.safe_instance_ids == (safe.id,)
            bad_evaluation = next(item for item in evaluation.members if item.instance_id == bad.id)
            assert "INSTANCE_GUACAMOLE_MAPPING_INCOMPLETE" in bad_evaluation.reason_codes
    finally:
        Base.metadata.drop_all(factory.kw["bind"])
        factory.kw["bind"].dispose()


def test_pool_evaluation_excludes_incompatible_and_unavailable_members() -> None:
    factory = _factory()
    try:
        with factory() as session:
            hospital = _hospital()
            pool = WorkspacePool(
                id=uuid.uuid4(),
                name="脱敏共享池",
                pool_type="SHARED",
                compatibility_key="compat-redacted",
                enabled=True,
            )
            environment = RemoteEnvironment(
                id=uuid.uuid4(),
                hospital=hospital,
                name="脱敏共享环境",
                environment_type=EnvironmentType.PRODUCTION,
                workspace_policy=WorkspacePolicy.POOL,
                workspace_pool=pool,
                status=RemoteEnvironmentStatus.ENABLED,
            )
            safe = _safe_instance(
                pool=pool,
                compatibility_key="compat-redacted",
                proxmox_vm_id=1210,
            )
            incompatible = _safe_instance(
                pool=pool,
                compatibility_key="other-compat",
                proxmox_vm_id=1211,
            )
            busy = _safe_instance(
                pool=pool,
                compatibility_key="compat-redacted",
                proxmox_vm_id=1212,
                status=WorkspaceInstanceStatus.IN_USE,
            )
            session.add_all([hospital, pool, environment, safe, incompatible, busy])
            session.commit()

            evaluation = evaluate_remote_environment(session, environment.id)

            assert evaluation.requestable is True
            assert evaluation.safe_instance_ids == (safe.id,)
            busy_evaluation = next(
                item for item in evaluation.members if item.instance_id == busy.id
            )
            assert "INSTANCE_NOT_AVAILABLE" in busy_evaluation.reason_codes
            incompatible_evaluation = next(
                item for item in evaluation.members if item.instance_id == incompatible.id
            )
            assert "INSTANCE_COMPATIBILITY_MISMATCH" in incompatible_evaluation.reason_codes
    finally:
        Base.metadata.drop_all(factory.kw["bind"])
        factory.kw["bind"].dispose()


def test_enabled_environment_with_external_fault_is_not_requestable() -> None:
    factory = _factory()
    try:
        with factory() as session:
            hospital = _hospital()
            environment = RemoteEnvironment(
                id=uuid.uuid4(),
                hospital=hospital,
                name="脱敏状态环境",
                environment_type=EnvironmentType.PRODUCTION,
                workspace_policy=WorkspacePolicy.DEDICATED,
                status=RemoteEnvironmentStatus.ENABLED,
            )
            instance = _safe_instance(
                dedicated_environment=environment,
                proxmox_status=ProxmoxStatus.STOPPED,
                proxmox_last_synced_at=utcnow(),
            )
            session.add_all([hospital, environment, instance])
            session.commit()

            evaluation = evaluate_remote_environment(session, environment.id)

            assert evaluation.requestable is False
            assert evaluation.computed_state.value == "UNAVAILABLE"
            assert "INSTANCE_PROXMOX_NOT_RUNNING" in evaluation.reason_codes
            assert session.get(RemoteEnvironment, environment.id).status == (
                RemoteEnvironmentStatus.ENABLED
            )
    finally:
        Base.metadata.drop_all(factory.kw["bind"])
        factory.kw["bind"].dispose()


def test_stale_snapshot_is_not_safe() -> None:
    factory = _factory()
    try:
        with factory() as session:
            hospital = _hospital()
            environment = RemoteEnvironment(
                id=uuid.uuid4(),
                hospital=hospital,
                name="脱敏陈旧环境",
                environment_type=EnvironmentType.TEST,
                workspace_policy=WorkspacePolicy.DEDICATED,
                status=RemoteEnvironmentStatus.ENABLED,
            )
            instance = _safe_instance(
                dedicated_environment=environment,
                proxmox_last_synced_at=utcnow() - timedelta(hours=1),
            )
            session.add_all([hospital, environment, instance])
            session.commit()

            evaluation = evaluate_remote_environment(session, environment.id)

            assert evaluation.requestable is False
            assert "INSTANCE_PROXMOX_STALE" in evaluation.reason_codes
    finally:
        Base.metadata.drop_all(factory.kw["bind"])
        factory.kw["bind"].dispose()


def test_active_lease_slot_is_a_binding_protection_fact() -> None:
    factory = _factory()
    try:
        with factory() as session:
            hospital = _hospital()
            user = User(
                id=uuid.uuid4(),
                feishu_user_id="fe012-operator-redacted",
                name="脱敏运维",
                role=UserRole.OPERATOR,
            )
            environment = RemoteEnvironment(
                id=uuid.uuid4(),
                hospital=hospital,
                name="脱敏活动环境",
                environment_type=EnvironmentType.PRODUCTION,
                workspace_policy=WorkspacePolicy.DEDICATED,
                status=RemoteEnvironmentStatus.ENABLED,
            )
            instance = _safe_instance(dedicated_environment=environment)
            lease = WorkspaceLease(
                id=uuid.uuid4(),
                workspace_instance=instance,
                remote_environment=environment,
                user=user,
                status=WorkspaceLeaseStatus.LEASED,
                started_at=utcnow(),
                expected_end_at=utcnow() + timedelta(hours=1),
            )
            session.add_all([hospital, user, environment, instance, lease])
            session.flush()
            session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=lease.id))
            session.commit()

            evaluation = evaluate_remote_environment(session, environment.id)

            assert evaluation.requestable is False
            member = evaluation.members[0]
            assert member.safe is False
            assert "INSTANCE_ACTIVE_FACTS" in member.reason_codes
    finally:
        Base.metadata.drop_all(factory.kw["bind"])
        factory.kw["bind"].dispose()


def test_active_session_and_handoff_facts_block_rebinding() -> None:
    factory = _factory()
    try:
        with factory() as session:
            hospital = _hospital()
            user = User(
                id=uuid.uuid4(),
                feishu_user_id="fe012-facts-operator-redacted",
                name="脱敏运维",
                role=UserRole.OPERATOR,
            )
            environment = RemoteEnvironment(
                id=uuid.uuid4(),
                hospital=hospital,
                name="脱敏事实环境",
                environment_type=EnvironmentType.PRODUCTION,
                workspace_policy=WorkspacePolicy.DEDICATED,
                status=RemoteEnvironmentStatus.ENABLED,
            )
            instance = _safe_instance(dedicated_environment=environment)
            lease = WorkspaceLease(
                id=uuid.uuid4(),
                workspace_instance=instance,
                remote_environment=environment,
                user=user,
                status=WorkspaceLeaseStatus.LEASED,
                started_at=utcnow(),
                expected_end_at=utcnow() + timedelta(hours=1),
            )
            session.add_all([hospital, user, environment, instance, lease])
            session.commit()

            remote_session = RemoteSession(
                id=uuid.uuid4(),
                lease_id=lease.id,
                guacamole_session_id="session-redacted-facts",
                connected_at=utcnow(),
            )
            session.add(remote_session)
            session.commit()
            assert (
                "INSTANCE_ACTIVE_FACTS"
                in evaluate_remote_environment(session, environment.id).members[0].reason_codes
            )
            session.delete(remote_session)
            session.commit()

            intent = GuacamoleLaunchIntent(
                id=uuid.uuid4(),
                lease_id=lease.id,
                idempotency_key_hash="a" * 64,
                request_fingerprint="b" * 64,
                connection_id="connection-redacted-facts",
                launch_reference="launch-reference-redacted-facts",
                status=GuacamoleLaunchIntentStatus.PENDING,
                expires_at=utcnow() + timedelta(minutes=5),
            )
            session.add(intent)
            session.commit()
            assert (
                "INSTANCE_ACTIVE_FACTS"
                in evaluate_remote_environment(session, environment.id).members[0].reason_codes
            )
            intent.status = GuacamoleLaunchIntentStatus.CONNECTED
            session.commit()
            assert (
                "INSTANCE_ACTIVE_FACTS"
                in evaluate_remote_environment(session, environment.id).members[0].reason_codes
            )
            session.delete(intent)
            session.commit()

            claim = GuacamoleLaunchClaim(
                id=uuid.uuid4(),
                lease_id=lease.id,
                launch_reference="launch-reference-redacted-claim",
                redeem_attempt_id=uuid.uuid4(),
                operation="INITIAL_REDEEM",
                state="COMMITTED",
                claim_expires_at=utcnow() + timedelta(minutes=5),
            )
            session.add(claim)
            session.commit()
            assert (
                "INSTANCE_ACTIVE_FACTS"
                in evaluate_remote_environment(session, environment.id).members[0].reason_codes
            )
            claim.state = "CONSUMED"
            session.commit()
            assert (
                "INSTANCE_ACTIVE_FACTS"
                in evaluate_remote_environment(session, environment.id).members[0].reason_codes
            )
    finally:
        Base.metadata.drop_all(factory.kw["bind"])
        factory.kw["bind"].dispose()


def test_pool_candidate_ids_exclude_orphan_active_session_but_keep_safe_member() -> None:
    factory = _factory()
    try:
        with factory() as session:
            hospital = _hospital()
            user = User(
                id=uuid.uuid4(),
                feishu_user_id="fe012-orphan-operator-redacted",
                name="脱敏运维",
                role=UserRole.OPERATOR,
            )
            pool = WorkspacePool(
                id=uuid.uuid4(),
                name="脱敏孤立事实共享池",
                pool_type="SHARED",
                compatibility_key="compat-orphan-redacted",
                enabled=True,
            )
            environment = RemoteEnvironment(
                id=uuid.uuid4(),
                hospital=hospital,
                name="脱敏孤立事实共享环境",
                environment_type=EnvironmentType.PRODUCTION,
                workspace_policy=WorkspacePolicy.POOL,
                workspace_pool=pool,
                status=RemoteEnvironmentStatus.ENABLED,
            )
            orphan = _safe_instance(
                pool=pool,
                compatibility_key=pool.compatibility_key,
                proxmox_vm_id=1231,
            )
            safe = _safe_instance(
                pool=pool,
                compatibility_key=pool.compatibility_key,
                proxmox_vm_id=1232,
            )
            lease = WorkspaceLease(
                id=uuid.uuid4(),
                workspace_instance=orphan,
                remote_environment=environment,
                user=user,
                status=WorkspaceLeaseStatus.DISCONNECTED,
                started_at=utcnow(),
                expected_end_at=utcnow() + timedelta(hours=1),
            )
            session.add_all([hospital, user, pool, environment, orphan, safe, lease])
            session.flush()
            session.add(
                RemoteSession(
                    id=uuid.uuid4(),
                    lease_id=lease.id,
                    guacamole_session_id="session-redacted-orphan",
                    connected_at=utcnow(),
                )
            )
            session.commit()

            evaluation = evaluate_remote_environment(session, environment.id)

            assert orphan.id not in evaluation.candidate_instance_ids
            assert safe.id in evaluation.candidate_instance_ids
            assert safe.id in evaluation.safe_instance_ids
    finally:
        Base.metadata.drop_all(factory.kw["bind"])
        factory.kw["bind"].dispose()
