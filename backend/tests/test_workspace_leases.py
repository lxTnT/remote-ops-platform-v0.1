from __future__ import annotations

import hashlib
import threading
import time
import uuid
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

import app.workspaces.service as workspace_service
from app.api.auth import get_current_user, require_admin
from app.api.dependencies import get_db
from app.api.errors import AppError
from app.api.workspaces import _lease_response, get_proxmox_provider
from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.models import (
    AuditLog,
    EnvironmentType,
    FileTransferSetting,
    GuacamoleLaunchClaim,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    GuacamoleMaintenanceFence,
    GuacamoleRevokeOutbox,
    Hospital,
    HospitalAccessGrant,
    ProxmoxStatus,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    RemoteSession,
    User,
    UserRole,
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
from app.main import create_app
from app.onboarding_contract import OnboardingMode
from app.proxmox.provider import (
    FakeProxmoxProvider,
    ProxmoxFailureReason,
    ProxmoxProvider,
    ProxmoxProviderError,
    ProxmoxVmSnapshot,
)
from app.workspaces.onboarding import create_operation
from app.workspaces.reuse import (
    DIRECTORY_CLEANUP_FAILED,
    DIRECTORY_NOT_REQUIRED,
    FILE_TRANSFER_DISABLED_NO_DIRECTORY,
    LeaseDirectoryCleanupResult,
    NoopLeaseDirectoryCleaner,
    binding_fingerprint,
)
from app.workspaces.service import (
    acquire_lease,
    complete_release,
    expire_due_leases,
    mark_disconnected,
    mark_in_use,
)


@pytest.fixture
def workspace_db(tmp_path) -> Generator[sessionmaker[Session], None, None]:
    engine = create_engine(f"sqlite:///{(tmp_path / 'workspace.db').as_posix()}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def _seed(
    factory: sessionmaker[Session], *, pooled: bool = False
) -> tuple[User, User, RemoteEnvironment, WorkspaceInstance, WorkspaceInstance | None]:
    with factory() as session:
        operator = User(feishu_user_id=f"operator-{uuid.uuid4().hex}", name="脱敏操作员")
        admin = User(
            feishu_user_id=f"admin-{uuid.uuid4().hex}", name="脱敏管理员", role=UserRole.ADMIN
        )
        hospital = Hospital(
            external_hospital_id=f"hospital-{uuid.uuid4().hex}",
            feishu_record_id=f"record-{uuid.uuid4().hex}",
            name="脱敏医院",
        )
        pool = WorkspacePool(
            name=f"pool-{uuid.uuid4().hex}",
            compatibility_key="synthetic-compatible",
            enabled=True,
        )
        session.add_all([operator, admin, hospital, pool])
        session.flush()
        environment = RemoteEnvironment(
            hospital_id=hospital.id,
            name="脱敏生产环境",
            environment_type=EnvironmentType.PRODUCTION,
            workspace_policy=WorkspacePolicy.POOL if pooled else WorkspacePolicy.DEDICATED,
            workspace_pool_id=pool.id if pooled else None,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        session.add(environment)
        session.flush()
        instance = WorkspaceInstance(
            pool_id=pool.id if pooled else None,
            dedicated_environment_id=None if pooled else environment.id,
            proxmox_node="redacted-node",
            proxmox_vm_id=1000 + int(uuid.uuid4().hex[:4], 16),
            vm_name="redacted-workspace",
            vm_ip="192.0.2.10",
            guacamole_connection_id="redacted-guacamole-id",
            compatibility_key="synthetic-compatible" if pooled else None,
            status=WorkspaceInstanceStatus.AVAILABLE,
            proxmox_status=ProxmoxStatus.RUNNING,
            proxmox_last_synced_at=utcnow(),
        )
        second = None
        if pooled:
            second = WorkspaceInstance(
                pool_id=pool.id,
                proxmox_node="redacted-node",
                proxmox_vm_id=2000 + int(uuid.uuid4().hex[:4], 16),
                vm_name="redacted-workspace-2",
                guacamole_connection_id="redacted-guacamole-id-2",
                compatibility_key="synthetic-compatible",
                status=WorkspaceInstanceStatus.AVAILABLE,
                proxmox_status=ProxmoxStatus.RUNNING,
                proxmox_last_synced_at=utcnow(),
            )
        session.add_all([instance] + ([second] if second else []))
        session.commit()
        return operator, admin, environment, instance, second


def _client(
    factory: sessionmaker[Session],
    *,
    user: User,
    admin: User | None = None,
    proxmox_provider: ProxmoxProvider | None = None,
) -> TestClient:
    application = create_app()

    def override_db() -> Generator[Session, None, None]:
        with factory() as session:
            yield session

    application.dependency_overrides[get_db] = override_db
    application.dependency_overrides[get_current_user] = lambda: user
    if admin is None:

        def forbidden_admin() -> User:
            from app.api.errors import AppError

            raise AppError("FORBIDDEN", "Administrator permission required", 403)

        application.dependency_overrides[require_admin] = forbidden_admin
    else:
        application.dependency_overrides[require_admin] = lambda: admin
    if proxmox_provider is not None:
        application.dependency_overrides[get_proxmox_provider] = lambda: proxmox_provider
    return TestClient(application)


def test_maintenance_rejection_is_first_outcome_for_acquire(workspace_db) -> None:
    operator, admin, environment, _instance, _ = _seed(workspace_db)
    key = "fe013d-maintenance-first-outcome"
    with workspace_db() as session:
        operation = create_operation(
            session,
            actor_user_id=admin.id,
            operation_key=uuid.uuid4(),
            mode=OnboardingMode.CREATE,
            proxmox_node="maintenance-node",
            proxmox_vm_id=991_001,
            pve_selection_marker="a" * 64,
            pool_id=None,
            dedicated_environment_id=environment.id,
            compatibility_key=None,
            instance_id=None,
            retry_of=None,
        )
        session.add(
            GuacamoleMaintenanceFence(
                scope="GLOBAL",
                holder_operation_id=operation.id,
                generation=1,
                phase="APPLYING",
            )
        )
        session.commit()

    with workspace_db() as session:
        with pytest.raises(AppError) as first:
            acquire_lease(
                session,
                environment_id=environment.id,
                user_id=operator.id,
                duration_minutes=30,
                reason="maintenance first outcome",
                idempotency_key=key,
            )
        assert first.value.code == "WORKSPACE_CONFIGURATION_MAINTENANCE"
        record = session.scalar(
            select(WorkspaceLeaseAcquisition).where(
                WorkspaceLeaseAcquisition.user_id == operator.id
            )
        )
        assert record is not None
        assert record.result_error_code == "WORKSPACE_CONFIGURATION_MAINTENANCE"
        assert record.result_status_code == 409
        assert record.lease_id is None

    with workspace_db() as session:
        fence = session.get(GuacamoleMaintenanceFence, "GLOBAL")
        assert fence is not None
        fence.phase = "IDLE"
        fence.holder_operation_id = None
        fence.released_at = utcnow()
        session.commit()

    with workspace_db() as session:
        with pytest.raises(AppError) as replay:
            acquire_lease(
                session,
                environment_id=environment.id,
                user_id=operator.id,
                duration_minutes=30,
                reason="maintenance first outcome",
                idempotency_key=key,
            )
        assert replay.value.code == "WORKSPACE_CONFIGURATION_MAINTENANCE"

    with workspace_db() as session:
        lease = acquire_lease(
            session,
            environment_id=environment.id,
            user_id=operator.id,
            duration_minutes=30,
            reason="new key after maintenance",
            idempotency_key=f"{key}-new",
        )
        assert lease.user_id == operator.id


def test_file_transfer_settings_exposes_redacted_editor_name(workspace_db) -> None:
    operator, admin, _environment, _instance, _ = _seed(workspace_db)
    with workspace_db() as session:
        session.add(
            FileTransferSetting(
                id="global",
                kill_switch_enabled=False,
                state_version=4,
                updated_by=admin.id,
            )
        )
        session.commit()

    client = _client(workspace_db, user=operator, admin=admin)
    response = client.get("/api/v1/file-transfer/settings")

    assert response.status_code == 200
    body = response.json()
    assert body["state_version"] == 4
    assert body["updated_by"] == str(admin.id)
    assert body["updated_by_name"] == "脱敏管理员"


class _SequencedProxmoxProvider:
    def __init__(self, statuses: list[ProxmoxStatus]) -> None:
        self._statuses = statuses
        self._position = 0

    def get_vm_status(
        self, node: str, vm_id: int, *, timeout_seconds: float | None = None
    ) -> ProxmoxVmSnapshot:
        del timeout_seconds
        status = self._statuses[min(self._position, len(self._statuses) - 1)]
        self._position += 1
        return ProxmoxVmSnapshot(
            node=node,
            vm_id=vm_id,
            name="redacted-sequenced-workspace",
            status=status,
            uptime_seconds=600,
            cpu_usage=0.1,
            memory_used_bytes=1024,
            memory_max_bytes=2048,
            collected_at=utcnow(),
        )


class _RecoveringProxmoxProvider:
    """A read-only provider whose external state recovers between requests."""

    def __init__(self, *, node: str, vm_id: int) -> None:
        self._node = node
        self._vm_id = vm_id
        self._recovered = False

    def recover(self) -> None:
        self._recovered = True

    def get_vm_status(
        self, node: str, vm_id: int, *, timeout_seconds: float | None = None
    ) -> ProxmoxVmSnapshot:
        del timeout_seconds
        if not self._recovered:
            raise ProxmoxProviderError(ProxmoxFailureReason.TIMEOUT)
        return ProxmoxVmSnapshot(
            node=node,
            vm_id=vm_id,
            name="redacted-recovered-workspace",
            status=ProxmoxStatus.RUNNING,
            uptime_seconds=600,
            cpu_usage=0.1,
            memory_used_bytes=1024,
            memory_max_bytes=2048,
            collected_at=utcnow(),
        )


class _BlockingRecoveryProxmoxProvider(_RecoveringProxmoxProvider):
    """Expose only synchronization points needed to race two public calls."""

    def __init__(self, *, node: str, vm_id: int) -> None:
        super().__init__(node=node, vm_id=vm_id)
        self.recovery_started = threading.Event()
        self.release_recovery = threading.Event()

    def get_vm_status(
        self, node: str, vm_id: int, *, timeout_seconds: float | None = None
    ) -> ProxmoxVmSnapshot:
        snapshot = super().get_vm_status(
            node,
            vm_id,
            timeout_seconds=timeout_seconds,
        )
        self.recovery_started.set()
        if not self.release_recovery.wait(timeout=5):
            raise TimeoutError("synthetic recovery coordination timed out")
        return snapshot


class _BudgetBoundaryProxmoxProvider:
    """Return a safe state only if an over-budget second call is attempted."""

    def __init__(self) -> None:
        self._position = 0

    def get_vm_status(
        self, node: str, vm_id: int, *, timeout_seconds: float | None = None
    ) -> ProxmoxVmSnapshot:
        if timeout_seconds is None or timeout_seconds > 10:
            raise AssertionError("refresh call exceeded the fixed provider timeout")
        status = ProxmoxStatus.STOPPED if self._position == 0 else ProxmoxStatus.RUNNING
        self._position += 1
        if status == ProxmoxStatus.STOPPED:
            time.sleep(0.01)
        return ProxmoxVmSnapshot(
            node=node,
            vm_id=vm_id,
            name="redacted-budget-workspace",
            status=status,
            uptime_seconds=600,
            cpu_usage=0.1,
            memory_used_bytes=1024,
            memory_max_bytes=2048,
            collected_at=utcnow(),
        )


class _ExpiryBudgetRecordingProxmoxProvider:
    """Record the bounded timeout used by the expiry completion path."""

    def __init__(self) -> None:
        self.timeout_seconds: list[float | None] = []

    def get_vm_status(
        self, node: str, vm_id: int, *, timeout_seconds: float | None = None
    ) -> ProxmoxVmSnapshot:
        self.timeout_seconds.append(timeout_seconds)
        return ProxmoxVmSnapshot(
            node=node,
            vm_id=vm_id,
            name="redacted-expiry-budget-workspace",
            status=ProxmoxStatus.RUNNING,
            uptime_seconds=600,
            cpu_usage=0.1,
            memory_used_bytes=1024,
            memory_max_bytes=2048,
            collected_at=utcnow(),
        )


def test_failed_acquisition_retries_same_payload_after_provider_recovers(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    with workspace_db() as session:
        stored = session.get(WorkspaceInstance, instance.id)
        assert stored is not None
        stored.proxmox_last_synced_at = utcnow() - timedelta(hours=1)
        session.commit()
    provider = _RecoveringProxmoxProvider(
        node=instance.proxmox_node,
        vm_id=instance.proxmox_vm_id,
    )
    payload = {
        "idempotency_key": "fe009c-retryable-failure-1",
        "reason": "retry after external status recovery",
    }
    with _client(
        workspace_db,
        user=operator,
        admin=admin,
        proxmox_provider=provider,
    ) as client:
        first = client.post(f"/api/v1/remote-environments/{environment.id}/leases", json=payload)
        assert first.status_code == 409
        assert first.json()["error"]["code"] == "VM_EXTERNAL_STATUS_UNSAFE"

        provider.recover()
        second = client.post(f"/api/v1/remote-environments/{environment.id}/leases", json=payload)
        third = client.post(f"/api/v1/remote-environments/{environment.id}/leases", json=payload)

    assert second.status_code == 201
    assert third.status_code == 201
    assert third.json()["id"] == second.json()["id"]


def test_failed_acquisition_rejects_changed_payload_without_reopening_retry(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    with workspace_db() as session:
        stored = session.get(WorkspaceInstance, instance.id)
        assert stored is not None
        stored.proxmox_last_synced_at = utcnow() - timedelta(hours=1)
        session.commit()
    provider = _RecoveringProxmoxProvider(
        node=instance.proxmox_node,
        vm_id=instance.proxmox_vm_id,
    )
    payload = {
        "idempotency_key": "fe009c-retry-payload-1",
        "reason": "original retry payload",
    }
    with _client(
        workspace_db,
        user=operator,
        admin=admin,
        proxmox_provider=provider,
    ) as client:
        first = client.post(f"/api/v1/remote-environments/{environment.id}/leases", json=payload)
        changed = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={**payload, "reason": "changed retry payload"},
        )

    assert first.status_code == 409
    assert changed.status_code == 409
    assert changed.json()["error"]["code"] == "LEASE_ACQUISITION_IDEMPOTENCY_KEY_REUSED"


def test_first_preflight_error_is_replayed_after_environment_recovers(workspace_db) -> None:
    operator, admin, environment, _instance, _ = _seed(workspace_db)
    with workspace_db() as session:
        stored = session.get(RemoteEnvironment, environment.id)
        assert stored is not None
        stored.status = RemoteEnvironmentStatus.DISABLED
        session.commit()
    payload = {
        "idempotency_key": "fe009c-preflight-error-1",
        "reason": "stable preflight error",
    }
    with _client(workspace_db, user=operator, admin=admin) as client:
        first = client.post(f"/api/v1/remote-environments/{environment.id}/leases", json=payload)

        with workspace_db() as session:
            stored = session.get(RemoteEnvironment, environment.id)
            assert stored is not None
            stored.status = RemoteEnvironmentStatus.ENABLED
            session.commit()

        second = client.post(f"/api/v1/remote-environments/{environment.id}/leases", json=payload)

    assert first.status_code == 404
    assert first.json()["error"]["code"] == "REMOTE_ENVIRONMENT_NOT_FOUND"
    assert second.status_code == 404
    assert second.json()["error"]["code"] == "REMOTE_ENVIRONMENT_NOT_FOUND"


def test_retry_preflight_error_finishes_reopened_acquisition_record(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    with workspace_db() as session:
        stored = session.get(WorkspaceInstance, instance.id)
        assert stored is not None
        stored.proxmox_last_synced_at = utcnow() - timedelta(hours=1)
        session.commit()
    provider = _RecoveringProxmoxProvider(
        node=instance.proxmox_node,
        vm_id=instance.proxmox_vm_id,
    )
    payload = {
        "idempotency_key": "fe009c-retry-preflight-error-1",
        "reason": "retryable preflight error",
    }
    with _client(
        workspace_db,
        user=operator,
        admin=admin,
        proxmox_provider=provider,
    ) as client:
        first = client.post(f"/api/v1/remote-environments/{environment.id}/leases", json=payload)

        with workspace_db() as session:
            stored = session.get(RemoteEnvironment, environment.id)
            assert stored is not None
            stored.status = RemoteEnvironmentStatus.DISABLED
            session.commit()

        second = client.post(f"/api/v1/remote-environments/{environment.id}/leases", json=payload)

        with workspace_db() as session:
            stored = session.get(RemoteEnvironment, environment.id)
            assert stored is not None
            stored.status = RemoteEnvironmentStatus.ENABLED
            session.commit()
        provider.recover()
        third = client.post(f"/api/v1/remote-environments/{environment.id}/leases", json=payload)

    assert first.status_code == 409
    assert first.json()["error"]["code"] == "VM_EXTERNAL_STATUS_UNSAFE"
    assert second.status_code == 404
    assert second.json()["error"]["code"] == "REMOTE_ENVIRONMENT_NOT_FOUND"
    assert third.status_code == 404
    assert third.json()["error"]["code"] == "REMOTE_ENVIRONMENT_NOT_FOUND"


def test_concurrent_retry_has_one_public_winner_and_one_lease(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    with workspace_db() as session:
        stored = session.get(WorkspaceInstance, instance.id)
        assert stored is not None
        stored.proxmox_last_synced_at = utcnow() - timedelta(hours=1)
        session.commit()
    provider = _BlockingRecoveryProxmoxProvider(
        node=instance.proxmox_node,
        vm_id=instance.proxmox_vm_id,
    )
    payload = {
        "idempotency_key": "fe009c-concurrent-retry-1",
        "reason": "concurrent retry after recovery",
    }
    with (
        _client(
            workspace_db,
            user=operator,
            admin=admin,
            proxmox_provider=provider,
        ) as first_client,
        _client(
            workspace_db,
            user=operator,
            admin=admin,
            proxmox_provider=provider,
        ) as second_client,
    ):
        initial = first_client.post(
            f"/api/v1/remote-environments/{environment.id}/leases", json=payload
        )
        assert initial.status_code == 409
        provider.recover()
        with ThreadPoolExecutor(max_workers=1) as executor:
            first_retry = executor.submit(
                first_client.post,
                f"/api/v1/remote-environments/{environment.id}/leases",
                json=payload,
            )
            assert provider.recovery_started.wait(timeout=5)
            second_retry = second_client.post(
                f"/api/v1/remote-environments/{environment.id}/leases", json=payload
            )
            provider.release_recovery.set()
            winner = first_retry.result(timeout=10)

        assert winner.status_code == 201
        assert second_retry.status_code == 409
        replay = first_client.post(
            f"/api/v1/remote-environments/{environment.id}/leases", json=payload
        )
        mine = first_client.get("/api/v1/leases/mine")

    assert replay.status_code == 201
    assert replay.json()["id"] == winner.json()["id"]
    assert mine.status_code == 200
    assert mine.json()["total"] == 1


def test_refresh_budget_stops_before_a_second_public_provider_attempt(
    workspace_db, monkeypatch
) -> None:
    operator, admin, environment, first, second = _seed(workspace_db, pooled=True)
    assert second is not None
    with workspace_db() as session:
        for member in session.scalars(
            select(WorkspaceInstance).where(WorkspaceInstance.pool_id == first.pool_id)
        ):
            member.proxmox_last_synced_at = utcnow() - timedelta(hours=1)
        session.commit()
    settings = Settings(
        database_url="sqlite://",
        proxmox_timeout_seconds=10,
        proxmox_refresh_budget_seconds=0.001,
    )
    monkeypatch.setattr(workspace_service, "get_settings", lambda: settings)
    provider = _BudgetBoundaryProxmoxProvider()
    with _client(
        workspace_db,
        user=operator,
        admin=admin,
        proxmox_provider=provider,
    ) as client:
        response = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={
                "idempotency_key": "fe009c-refresh-budget-1",
                "reason": "refresh budget boundary",
            },
        )
        mine = client.get("/api/v1/leases/mine")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "VM_EXTERNAL_STATUS_UNSAFE"
    assert mine.status_code == 200
    assert mine.json()["total"] == 0


def test_fixed_acquire_and_safe_instance_response(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    with _client(workspace_db, user=operator, admin=admin) as client:
        missing_reason = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={"idempotency_key": "missing-reason"},
        )
        assert missing_reason.status_code == 422
        missing_key = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={"reason": "synthetic missing key"},
        )
        assert missing_key.status_code == 422
        response = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={
                "idempotency_key": "fixed-acquire-1",
                "reason": "synthetic test",
                "duration_minutes": 60,
            },
        )
        assert response.status_code == 201
        lease = response.json()
        assert lease["status"] == "LEASED"
        assert lease["workspace_instance_id"] == str(instance.id)
        assert lease["hospital_name"] == "脱敏医院"
        assert lease["environment_name"] == "脱敏生产环境"
        assert lease["workspace_name"] == "redacted-workspace"

        mine = client.get("/api/v1/leases/mine")
        assert mine.status_code == 200
        assert mine.json()["offset"] == 0
        assert mine.json()["limit"] == 50
        assert mine.json()["total"] == 1
        assert mine.json()["freshness"]["server_time"].endswith("Z")
        assert mine.json()["freshness"]["last_successful_refresh_at"].endswith("Z")
        assert mine.json()["items"][0]["hospital_name"] == "脱敏医院"
        assert mine.json()["items"][0]["environment_name"] == "脱敏生产环境"
        assert mine.json()["items"][0]["workspace_name"] == "redacted-workspace"

        detail = client.get(f"/api/v1/workspace-instances/{instance.id}")
        assert detail.status_code == 200
        body = detail.json()
        assert body["vm_name"] == "redacted-workspace"
        assert body["vm_ip_configured"] is True
        assert "vm_ip" not in body
        assert "proxmox_node" not in body
        assert "proxmox_vm_id" not in body
        assert "guacamole_connection_id" not in body

    with workspace_db() as session:
        loaded = session.get(WorkspaceInstance, instance.id)
    assert loaded is not None
    assert loaded.status == WorkspaceInstanceStatus.LEASED


def test_my_leases_scope_filters_before_count_and_pagination(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    now = utcnow()
    with workspace_db() as session:
        session.add_all(
            [
                WorkspaceLease(
                    workspace_instance_id=instance.id,
                    remote_environment_id=environment.id,
                    user_id=operator.id,
                    status=WorkspaceLeaseStatus.IN_USE,
                    reason="当前记录",
                    started_at=now - timedelta(minutes=10),
                    expected_end_at=now + timedelta(hours=1),
                ),
                WorkspaceLease(
                    workspace_instance_id=instance.id,
                    remote_environment_id=environment.id,
                    user_id=operator.id,
                    status=WorkspaceLeaseStatus.RELEASED,
                    reason="历史记录一",
                    started_at=now - timedelta(hours=3),
                    expected_end_at=now - timedelta(hours=2),
                    released_at=now - timedelta(hours=2),
                    release_reason="completed",
                ),
                WorkspaceLease(
                    workspace_instance_id=instance.id,
                    remote_environment_id=environment.id,
                    user_id=operator.id,
                    status=WorkspaceLeaseStatus.EXPIRED,
                    reason="历史记录二",
                    started_at=now - timedelta(hours=5),
                    expected_end_at=now - timedelta(hours=4),
                    released_at=now - timedelta(hours=4),
                    release_reason="expired",
                ),
            ]
        )
        session.commit()

    with _client(workspace_db, user=operator, admin=admin) as client:
        current = client.get(
            "/api/v1/leases/mine", params={"scope": "current", "offset": 0, "limit": 1}
        )
        history = client.get(
            "/api/v1/leases/mine", params={"scope": "history", "offset": 0, "limit": 1}
        )
        history_page = client.get(
            "/api/v1/leases/mine", params={"scope": "history", "offset": 1, "limit": 1}
        )
        legacy = client.get("/api/v1/leases/mine", params={"offset": 0, "limit": 10})
        invalid = client.get("/api/v1/leases/mine", params={"scope": "unexpected"})

    assert current.status_code == 200
    assert current.json()["total"] == 1
    assert [item["status"] for item in current.json()["items"]] == ["IN_USE"]
    assert history.status_code == 200
    assert history.json()["total"] == 2
    assert len(history.json()["items"]) == 1
    assert history_page.status_code == 200
    assert history_page.json()["total"] == 2
    assert len(history_page.json()["items"]) == 1
    assert history_page.json()["items"][0]["status"] == "EXPIRED"
    assert legacy.status_code == 200
    assert legacy.json()["total"] == 3
    assert invalid.status_code == 422


def test_my_leases_expose_navigation_only_for_the_owners_visible_hospital(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    now = utcnow()
    with workspace_db() as session:
        for user in (operator, admin):
            session.add(
                WorkspaceLease(
                    workspace_instance_id=instance.id,
                    remote_environment_id=environment.id,
                    user_id=user.id,
                    status=WorkspaceLeaseStatus.RELEASED,
                    reason="navigation projection",
                    started_at=now - timedelta(hours=2),
                    expected_end_at=now - timedelta(hours=1),
                    released_at=now - timedelta(hours=1),
                )
            )
        session.commit()

    with _client(workspace_db, user=operator, admin=admin) as client:
        visible = client.get("/api/v1/leases/mine", params={"scope": "all"})
        assert visible.status_code == 200
        assert visible.json()["total"] == 1
        (item,) = visible.json()["items"]
        assert item["user_id"] == str(operator.id)
        assert item["hospital_id"] == str(environment.hospital_id)
        assert item["remote_environment_id"] == str(environment.id)

        with workspace_db() as session:
            old_environment = session.get(RemoteEnvironment, environment.id)
            assert old_environment is not None
            old_environment.status = RemoteEnvironmentStatus.DISABLED
            session.commit()

        hidden = client.get("/api/v1/leases/mine", params={"scope": "all"})
        assert hidden.status_code == 200
        assert hidden.json()["items"][0]["hospital_id"] is None
        assert client.get(f"/api/v1/hospitals/{environment.hospital_id}").status_code == 404

        with workspace_db() as session:
            session.add(
                RemoteEnvironment(
                    hospital_id=environment.hospital_id,
                    name="同院的另一启用环境",
                    environment_type=EnvironmentType.TEST,
                    workspace_policy=WorkspacePolicy.DEDICATED,
                    status=RemoteEnvironmentStatus.ENABLED,
                )
            )
            session.commit()

        sibling_visible = client.get("/api/v1/leases/mine", params={"scope": "all"})
        assert sibling_visible.status_code == 200
        assert sibling_visible.json()["items"][0]["hospital_id"] == str(environment.hospital_id)
        assert sibling_visible.json()["items"][0]["remote_environment_id"] == str(environment.id)
        assert client.get(f"/api/v1/hospitals/{environment.hospital_id}").status_code == 200

        with workspace_db() as session:
            hospital = session.get(Hospital, environment.hospital_id)
            assert hospital is not None
            hospital.enabled = False
            session.commit()

        disabled = client.get("/api/v1/leases/mine", params={"scope": "all"})
        assert disabled.status_code == 200
        assert disabled.json()["items"][0]["hospital_id"] is None

        with workspace_db() as session:
            hospital = session.get(Hospital, environment.hospital_id)
            assert hospital is not None
            hospital.enabled = True
            hospital.feishu_record_id = None
            session.commit()

        unlinked = client.get("/api/v1/leases/mine", params={"scope": "all"})
        assert unlinked.status_code == 200
        assert unlinked.json()["items"][0]["hospital_id"] is None


def test_scoped_lease_history_and_cleanup_redact_revoked_resource_details(
    workspace_db, monkeypatch
) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    monkeypatch.setattr(get_settings(), "hospital_access_enforced", True)
    now = utcnow()
    with workspace_db() as session:
        grant = HospitalAccessGrant(hospital_id=environment.hospital_id, user_id=operator.id)
        historical = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASED,
            reason="Synthetic protected reason",
            ticket_no="Synthetic protected ticket",
            started_at=now - timedelta(hours=2),
            expected_end_at=now - timedelta(hours=1),
            released_at=now - timedelta(hours=1),
            release_reason="Synthetic protected release detail",
            file_upload_enabled=True,
        )
        pending = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.LEASED,
            reason="Synthetic protected active reason",
            started_at=now,
            expected_end_at=now + timedelta(hours=1),
        )
        session.add_all([grant, historical, pending])
        session.flush()
        managed_instance = session.get(WorkspaceInstance, instance.id)
        assert managed_instance is not None
        managed_instance.status = WorkspaceInstanceStatus.LEASED
        session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=pending.id))
        session.commit()

    with _client(
        workspace_db, user=operator, proxmox_provider=FakeProxmoxProvider()
    ) as client:
        visible = client.get("/api/v1/leases/mine", params={"scope": "history"})
        assert visible.status_code == 200
        assert visible.json()["items"][0]["hospital_id"] == str(environment.hospital_id)
        assert visible.json()["items"][0]["hospital_access_revoked"] is False
        assert client.get("/api/v1/workspace-instances").status_code == 403
        assert client.get(f"/api/v1/workspace-instances/{instance.id}").status_code == 403

        with workspace_db() as session:
            stored_grant = session.get(HospitalAccessGrant, grant.id)
            assert stored_grant is not None
            session.delete(stored_grant)
            session.commit()

        def assert_redacted(item: dict) -> None:
            assert item["hospital_access_revoked"] is True
            assert item["collaboration_available"] is False
            assert item["file_transfer_available"] is False
            for key in (
                "hospital_id", "hospital_name", "remote_environment_id", "environment_name",
                "workspace_instance_id", "workspace_name", "workspace_policy",
                "file_transfer_drive_path", "reason", "ticket_no", "release_reason",
            ):
                assert item[key] is None, key

        redacted = client.get("/api/v1/leases/mine", params={"scope": "history"})
        assert redacted.status_code == 200
        assert redacted.headers["cache-control"] == "no-store"
        assert redacted.json()["total"] == 1
        (receipt,) = redacted.json()["items"]
        assert receipt["id"] == str(historical.id)
        assert receipt["status"] == "RELEASED"
        assert receipt["released_at"]
        assert_redacted(receipt)
        current = client.get("/api/v1/leases/mine", params={"scope": "current"})
        (active,) = current.json()["items"]
        assert active["id"] == str(pending.id)
        assert_redacted(active)
        release = client.post(f"/api/v1/leases/{pending.id}/release")
        assert release.status_code == 200
        assert release.json()["status"] in {"RELEASED", "RELEASING"}
        assert_redacted(release.json())

    with _client(workspace_db, user=admin, admin=admin) as client:
        assert client.get("/api/v1/workspace-instances").status_code == 200
        assert client.get(f"/api/v1/workspace-instances/{instance.id}").status_code == 200


def test_scoped_gateway_transfer_policy_and_status_follow_live_grant(
    workspace_db, monkeypatch
) -> None:
    operator, _admin, environment, instance, _ = _seed(workspace_db)
    monkeypatch.setattr(get_settings(), "hospital_access_enforced", True)
    monkeypatch.setattr(get_settings(), "guacamole_control_key", SecretStr("synthetic-control-key"))
    now = utcnow()
    with workspace_db() as session:
        grant = HospitalAccessGrant(hospital_id=environment.hospital_id, user_id=operator.id)
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.LEASED,
            started_at=now,
            expected_end_at=now + timedelta(hours=1),
            file_upload_enabled=True,
        )
        session.add_all([grant, lease])
        session.flush()
        launch = GuacamoleLaunchIntent(
            lease_id=lease.id,
            idempotency_key_hash="synthetic-idempotency",
            request_fingerprint="synthetic-fingerprint",
            connection_id="synthetic-connection",
            launch_reference=f"remote-launch:{uuid.uuid4()}",
            status=GuacamoleLaunchIntentStatus.PENDING,
            expires_at=now + timedelta(minutes=3),
        )
        session.add_all([
            launch,
            FileTransferSetting(id="global", kill_switch_enabled=False, state_version=7),
        ])
        session.commit()

    body = {"lease_id": str(lease.id), "launch_reference": launch.launch_reference}
    headers = {"X-Guacamole-Control-Key": "synthetic-control-key"}
    with _client(workspace_db, user=operator) as client:
        policy = client.post("/api/v1/guacamole/transfer-policy", json=body, headers=headers)
        status = client.post("/api/v1/guacamole/transfer-status", json=body, headers=headers)
        assert policy.status_code == status.status_code == 200
        assert policy.json()["file_upload_enabled"] is True
        assert status.json()["lease_transfer_allowed"] is True

        with workspace_db() as session:
            stored_grant = session.get(HospitalAccessGrant, grant.id)
            assert stored_grant is not None
            session.delete(stored_grant)
            session.commit()

        revoked_policy = client.post(
            "/api/v1/guacamole/transfer-policy", json=body, headers=headers
        )
        revoked_status = client.post(
            "/api/v1/guacamole/transfer-status", json=body, headers=headers
        )
        assert revoked_policy.status_code == 404
        assert "file_transfer_drive_path" not in revoked_policy.json()
        assert revoked_status.status_code == 200
        result = revoked_status.json()
        assert result["scope"] == "LEASE"
        assert result["lease_transfer_allowed"] is False
        assert result["reason_code"] == "HOSPITAL_ACCESS_REVOKED"
        assert result["state_version"] == 7


def test_my_leases_history_status_and_utc_end_date_filters(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    now = utcnow()
    with workspace_db() as session:
        session.add_all(
            [
                WorkspaceLease(
                    workspace_instance_id=instance.id,
                    remote_environment_id=environment.id,
                    user_id=operator.id,
                    status=WorkspaceLeaseStatus.RELEASED,
                    reason="近期释放",
                    started_at=now - timedelta(hours=3),
                    expected_end_at=now - timedelta(hours=2),
                    released_at=now - timedelta(hours=2),
                    release_reason="completed",
                ),
                WorkspaceLease(
                    workspace_instance_id=instance.id,
                    remote_environment_id=environment.id,
                    user_id=operator.id,
                    status=WorkspaceLeaseStatus.RELEASED,
                    reason="较早释放",
                    started_at=now - timedelta(days=5, hours=3),
                    expected_end_at=now - timedelta(days=5, hours=2),
                    released_at=now - timedelta(days=5, hours=2),
                    release_reason="completed",
                ),
                WorkspaceLease(
                    workspace_instance_id=instance.id,
                    remote_environment_id=environment.id,
                    user_id=operator.id,
                    status=WorkspaceLeaseStatus.FORCE_RELEASED,
                    reason="缺少实际结束时间",
                    started_at=now - timedelta(days=1),
                    expected_end_at=now - timedelta(hours=20),
                    released_at=None,
                    release_reason="operator_recovery",
                ),
            ]
        )
        session.commit()

    recent_from = (now - timedelta(days=1)).date().isoformat()
    recent_to = now.date().isoformat()
    with _client(workspace_db, user=operator, admin=admin) as client:
        history = client.get("/api/v1/leases/mine", params={"scope": "history", "limit": 20})
        released = client.get(
            "/api/v1/leases/mine",
            params={"scope": "history", "status": "RELEASED", "limit": 20},
        )
        recent = client.get(
            "/api/v1/leases/mine",
            params={
                "scope": "history",
                "status": "RELEASED",
                "ended_from": recent_from,
                "ended_to": recent_to,
                "limit": 20,
            },
        )
        reversed_dates = client.get(
            "/api/v1/leases/mine",
            params={
                "scope": "history",
                "ended_from": recent_to,
                "ended_to": recent_from,
            },
        )
        current_terminal = client.get(
            "/api/v1/leases/mine",
            params={"scope": "current", "status": "RELEASED"},
        )
        history_current = client.get(
            "/api/v1/leases/mine",
            params={"scope": "history", "status": "IN_USE"},
        )
        mysql_date_min = client.get(
            "/api/v1/leases/mine",
            params={"scope": "history", "ended_to": "0001-01-01"},
        )

    assert history.status_code == 200
    assert history.json()["total"] == 3
    assert released.status_code == 200
    assert released.json()["total"] == 2
    assert recent.status_code == 200
    assert recent.json()["total"] == 1
    assert recent.json()["items"][0]["reason"] == "近期释放"
    assert reversed_dates.status_code == 422
    assert reversed_dates.json()["error"]["code"] == "INVALID_LEASE_FILTER"
    assert current_terminal.status_code == 422
    assert history_current.status_code == 422
    assert mysql_date_min.status_code == 422
    assert mysql_date_min.json()["error"]["code"] == "INVALID_LEASE_FILTER"


def test_my_leases_history_supports_timezone_qualified_half_open_timestamps(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    lower = datetime(2026, 7, 31, 16)
    upper = lower + timedelta(days=1)
    with workspace_db() as session:
        for reason, owner, ended_at in (
            ("before", operator, lower - timedelta(microseconds=1)),
            ("included-lower", operator, lower),
            ("included-last", operator, upper - timedelta(microseconds=1)),
            ("excluded-upper", operator, upper),
            ("other-owner", admin, lower + timedelta(hours=1)),
            ("unknown-end", operator, None),
        ):
            session.add(WorkspaceLease(
                workspace_instance_id=instance.id,
                remote_environment_id=environment.id,
                user_id=owner.id,
                status=WorkspaceLeaseStatus.RELEASED,
                reason=reason,
                started_at=lower - timedelta(days=2),
                expected_end_at=upper,
                released_at=ended_at,
            ))
        session.commit()

    endpoint = "/api/v1/leases/mine"
    params = {
        "scope": "history",
        "ended_at_from": "2026-08-01T00:00:00+08:00",
        "ended_at_before": "2026-08-02T00:00:00+08:00",
        "limit": 1,
    }
    with _client(workspace_db, user=operator, admin=admin) as client:
        for offset, reason in enumerate(("included-last", "included-lower")):
            response = client.get(endpoint, params={**params, "offset": offset})
            assert response.status_code == 200
            assert response.json()["total"] == 2
            assert [item["reason"] for item in response.json()["items"]] == [reason]

        for changed in (
            {"ended_from": "2026-08-01"},
            {"scope": "current"},
            {"ended_at_before": "2026-07-31T16:00:00Z"},
            {"ended_at_from": "2026-08-01T00:00:00"},
            {"ended_at_from": "2026-08-01T00:00:00+00:60"},
            {"ended_at_from": "1000-01-01T00:00:00+08:00"},
            {"ended_at_before": "9999-12-31T23:59:59-08:00"},
        ):
            assert client.get(endpoint, params={**params, **changed}).status_code == 422


def test_my_leases_supports_all_scope_date_max_and_missing_end_date(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    now = utcnow()
    with workspace_db() as session:
        session.add_all(
            [
                WorkspaceLease(
                    workspace_instance_id=instance.id,
                    remote_environment_id=environment.id,
                    user_id=operator.id,
                    status=WorkspaceLeaseStatus.RELEASED,
                    reason="全量筛选",
                    started_at=now - timedelta(hours=3),
                    expected_end_at=now - timedelta(hours=2),
                    released_at=now - timedelta(hours=2),
                    release_reason="completed",
                ),
                WorkspaceLease(
                    workspace_instance_id=instance.id,
                    remote_environment_id=environment.id,
                    user_id=operator.id,
                    status=WorkspaceLeaseStatus.FORCE_RELEASED,
                    reason="无实际结束时间",
                    started_at=now - timedelta(hours=1),
                    expected_end_at=now,
                    released_at=None,
                    release_reason="operator_recovery",
                ),
            ]
        )
        session.commit()

    with _client(workspace_db, user=operator, admin=admin) as client:
        all_filtered = client.get(
            "/api/v1/leases/mine",
            params={
                "scope": "all",
                "status": "RELEASED",
                "ended_from": (now - timedelta(days=1)).date().isoformat(),
                "ended_to": "9999-12-31",
                "limit": 20,
            },
        )
        history_to_max = client.get(
            "/api/v1/leases/mine",
            params={"scope": "history", "ended_to": "9999-12-31", "limit": 20},
        )

    assert all_filtered.status_code == 200
    assert all_filtered.json()["total"] == 1
    assert all_filtered.json()["items"][0]["reason"] == "全量筛选"
    assert history_to_max.status_code == 200
    assert history_to_max.json()["total"] == 1
    assert history_to_max.json()["items"][0]["reason"] == "全量筛选"


def test_unknown_persisted_lease_status_is_visible_and_read_only(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    now = utcnow()
    with workspace_db() as session:
        other_operator = User(
            feishu_user_id=f"other-operator-{uuid.uuid4().hex}", name="另一位操作员"
        )
        session.add(other_operator)
        session.flush()
        known_current = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.IN_USE,
            reason="当前已知状态",
            started_at=now - timedelta(hours=2),
            expected_end_at=now + timedelta(hours=1),
        )
        unknown = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASED,
            reason="兼容诊断",
            started_at=now - timedelta(hours=1),
            expected_end_at=now,
            released_at=None,
            release_reason="legacy",
        )
        other_unknown = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=other_operator.id,
            status=WorkspaceLeaseStatus.RELEASED,
            reason="其他用户未知状态",
            started_at=now,
            expected_end_at=now + timedelta(hours=1),
            released_at=None,
            release_reason="legacy",
        )
        session.add_all([known_current, unknown, other_unknown])
        session.flush()
        session.execute(text("PRAGMA ignore_check_constraints = ON"))
        session.execute(
            text("UPDATE workspace_leases SET status = :status WHERE id IN (:id, :other_id)"),
            {
                "status": "FUTURE_STATE",
                "id": unknown.id.bytes,
                "other_id": other_unknown.id.bytes,
            },
        )
        session.commit()

    with _client(workspace_db, user=operator, admin=admin) as client:
        current_page = client.get("/api/v1/leases/mine", params={"scope": "current", "limit": 1})
        current_next_page = client.get(
            "/api/v1/leases/mine",
            params={"scope": "current", "offset": 1, "limit": 1},
        )
        history = client.get("/api/v1/leases/mine", params={"scope": "history"})
        all_leases = client.get("/api/v1/leases/mine", params={"scope": "all"})

    assert current_page.status_code == 200
    assert current_page.json()["total"] == 2
    assert len(current_page.json()["items"]) == 1
    assert current_next_page.status_code == 200
    assert current_next_page.json()["total"] == 2
    assert len(current_next_page.json()["items"]) == 1
    assert {
        current_page.json()["items"][0]["status"],
        current_next_page.json()["items"][0]["status"],
    } == {"IN_USE", "UNKNOWN"}
    assert history.status_code == 200
    assert history.json()["total"] == 0
    assert history.json()["items"] == []
    assert all_leases.status_code == 200
    assert all_leases.json()["total"] == 2
    assert {item["status"] for item in all_leases.json()["items"]} == {"IN_USE", "UNKNOWN"}


def test_unknown_lease_status_response_maps_to_conservative_diagnostic() -> None:
    from types import SimpleNamespace

    now = utcnow()
    response = _lease_response(
        SimpleNamespace(
            id=uuid.uuid4(),
            workspace_instance_id=uuid.uuid4(),
            remote_environment_id=uuid.uuid4(),
            user_id=uuid.uuid4(),
            status="FUTURE_STATE",
            reason=None,
            ticket_no=None,
            started_at=now,
            expected_end_at=now + timedelta(hours=1),
            last_activity_at=None,
            released_at=None,
            release_reason=None,
            disconnect_requested_at=None,
            version=1,
            file_upload_enabled=False,
            file_download_enabled=False,
            remote_environment=None,
            workspace_instance=None,
        )
    )

    assert response.status == "UNKNOWN"


def test_dedicated_expired_snapshot_is_refreshed_before_acquisition(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    with workspace_db() as session:
        stored = session.get(WorkspaceInstance, instance.id)
        assert stored is not None
        stored.proxmox_last_synced_at = None
        session.commit()
    provider = FakeProxmoxProvider(
        {
            (instance.proxmox_node, instance.proxmox_vm_id): ProxmoxVmSnapshot(
                node=instance.proxmox_node,
                vm_id=instance.proxmox_vm_id,
                name=instance.vm_name,
                status=ProxmoxStatus.RUNNING,
                uptime_seconds=600,
                cpu_usage=0.1,
                memory_used_bytes=1024,
                memory_max_bytes=2048,
                collected_at=utcnow(),
            )
        }
    )
    with _client(
        workspace_db,
        user=operator,
        admin=admin,
        proxmox_provider=provider,
    ) as client:
        response = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={
                "idempotency_key": "fe009c-dedicated-refresh-1",
                "reason": "synthetic expired snapshot refresh",
            },
        )
    assert response.status_code == 201
    assert response.json()["workspace_instance_id"] == str(instance.id)


def test_fresh_running_snapshot_skips_provider_during_acquisition(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    provider = FakeProxmoxProvider(
        failures={(instance.proxmox_node, instance.proxmox_vm_id): ProxmoxFailureReason.TIMEOUT}
    )
    with _client(
        workspace_db,
        user=operator,
        admin=admin,
        proxmox_provider=provider,
    ) as client:
        response = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={"idempotency_key": "fe009c-fresh-running-1", "reason": "fresh snapshot"},
        )
    assert response.status_code == 201
    assert response.json()["workspace_instance_id"] == str(instance.id)


@pytest.mark.parametrize("status", [ProxmoxStatus.STOPPED, ProxmoxStatus.UNKNOWN])
def test_fresh_unsafe_snapshot_is_refreshed_before_allocation(workspace_db, status) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    with workspace_db() as session:
        stored = session.get(WorkspaceInstance, instance.id)
        assert stored is not None
        stored.proxmox_status = status
        session.commit()
    provider = FakeProxmoxProvider(
        snapshots={
            (instance.proxmox_node, instance.proxmox_vm_id): ProxmoxVmSnapshot(
                node=instance.proxmox_node,
                vm_id=instance.proxmox_vm_id,
                name=instance.vm_name,
                status=ProxmoxStatus.RUNNING,
                uptime_seconds=600,
                cpu_usage=0.1,
                memory_used_bytes=1024,
                memory_max_bytes=2048,
                collected_at=utcnow(),
            )
        }
    )
    with _client(
        workspace_db,
        user=operator,
        admin=admin,
        proxmox_provider=provider,
    ) as client:
        response = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={
                "idempotency_key": f"fe009c-fresh-{status.value.lower()}-1",
                "reason": "unsafe snapshot",
            },
        )
    assert response.status_code == 201
    assert response.json()["workspace_instance_id"] == str(instance.id)
    assert provider.calls == [(instance.proxmox_node, instance.proxmox_vm_id)]


@pytest.mark.parametrize(
    "failure",
    [ProxmoxFailureReason.TIMEOUT, ProxmoxFailureReason.MALFORMED_RESPONSE],
)
def test_expired_provider_failure_is_fail_closed_without_a_lease(workspace_db, failure) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    with workspace_db() as session:
        stored = session.get(WorkspaceInstance, instance.id)
        assert stored is not None
        stored.proxmox_last_synced_at = utcnow() - timedelta(hours=1)
        session.commit()
    provider = FakeProxmoxProvider(
        failures={(instance.proxmox_node, instance.proxmox_vm_id): failure}
    )
    with _client(
        workspace_db,
        user=operator,
        admin=admin,
        proxmox_provider=provider,
    ) as client:
        response = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={
                "idempotency_key": f"fe009c-provider-{failure.value}-1",
                "reason": "provider failure",
            },
        )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "VM_EXTERNAL_STATUS_UNSAFE"
    assert "redacted-node" not in response.text
    assert str(instance.proxmox_vm_id) not in response.text


def test_pool_stops_refreshing_after_first_safe_candidate(workspace_db) -> None:
    operator, admin, environment, first, second = _seed(workspace_db, pooled=True)
    assert second is not None
    with workspace_db() as session:
        for member in session.scalars(
            select(WorkspaceInstance).where(WorkspaceInstance.pool_id == first.pool_id)
        ):
            member.proxmox_last_synced_at = utcnow() - timedelta(hours=1)
        session.commit()
    provider = _SequencedProxmoxProvider([ProxmoxStatus.RUNNING, ProxmoxStatus.STOPPED])
    with _client(
        workspace_db,
        user=operator,
        admin=admin,
        proxmox_provider=provider,
    ) as client:
        response = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={"idempotency_key": "fe009c-pool-stop-1", "reason": "pool refresh stop"},
        )
    assert response.status_code == 201


def test_pool_refreshes_at_most_two_candidates_when_none_is_safe(workspace_db) -> None:
    operator, admin, environment, first, second = _seed(workspace_db, pooled=True)
    assert second is not None
    with workspace_db() as session:
        session.add(
            WorkspaceInstance(
                pool_id=first.pool_id,
                proxmox_node="redacted-node",
                proxmox_vm_id=3000,
                vm_name="redacted-workspace-3",
                compatibility_key="synthetic-compatible",
                status=WorkspaceInstanceStatus.AVAILABLE,
                proxmox_status=ProxmoxStatus.RUNNING,
                proxmox_last_synced_at=utcnow() - timedelta(hours=1),
            )
        )
        for member in session.scalars(
            select(WorkspaceInstance).where(WorkspaceInstance.pool_id == first.pool_id)
        ):
            member.proxmox_last_synced_at = utcnow() - timedelta(hours=1)
        session.commit()
    provider = _SequencedProxmoxProvider(
        [ProxmoxStatus.STOPPED, ProxmoxStatus.UNKNOWN, ProxmoxStatus.RUNNING]
    )
    with _client(
        workspace_db,
        user=operator,
        admin=admin,
        proxmox_provider=provider,
    ) as client:
        response = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={"idempotency_key": "fe009c-pool-limit-1", "reason": "pool refresh limit"},
        )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "VM_EXTERNAL_STATUS_UNSAFE"


def test_refreshed_acquisition_retry_reuses_idempotency_without_provider_call(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    with workspace_db() as session:
        stored = session.get(WorkspaceInstance, instance.id)
        assert stored is not None
        stored.proxmox_last_synced_at = utcnow() - timedelta(hours=1)
        session.commit()
    provider = _SequencedProxmoxProvider([ProxmoxStatus.RUNNING])
    payload = {
        "idempotency_key": "fe009c-refresh-retry-1",
        "reason": "refresh retry",
    }
    with _client(
        workspace_db,
        user=operator,
        admin=admin,
        proxmox_provider=provider,
    ) as client:
        first = client.post(f"/api/v1/remote-environments/{environment.id}/leases", json=payload)
        second = client.post(f"/api/v1/remote-environments/{environment.id}/leases", json=payload)
    assert first.status_code == 201
    assert second.status_code == 201
    assert second.json()["id"] == first.json()["id"]


def test_pool_two_users_cannot_oversell_one_refreshed_candidate(workspace_db) -> None:
    operator, admin, environment, first, second = _seed(workspace_db, pooled=True)
    assert second is not None
    other = User(feishu_user_id=f"other-{uuid.uuid4().hex}", name="脱敏并发用户")
    with workspace_db() as session:
        session.add(other)
        first_row = session.get(WorkspaceInstance, first.id)
        second_row = session.get(WorkspaceInstance, second.id)
        assert first_row is not None and second_row is not None
        first_row.proxmox_last_synced_at = utcnow() - timedelta(hours=1)
        second_row.status = WorkspaceInstanceStatus.MAINTENANCE
        session.commit()
    provider_one = _SequencedProxmoxProvider([ProxmoxStatus.RUNNING])
    provider_two = _SequencedProxmoxProvider([ProxmoxStatus.RUNNING])
    client_one = _client(
        workspace_db,
        user=operator,
        admin=admin,
        proxmox_provider=provider_one,
    )
    client_two = _client(
        workspace_db,
        user=other,
        admin=admin,
        proxmox_provider=provider_two,
    )
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            responses = list(
                executor.map(
                    lambda args: args[0].post(
                        f"/api/v1/remote-environments/{environment.id}/leases",
                        json={"idempotency_key": args[1], "reason": "pool concurrency"},
                    ),
                    (
                        (client_one, "fe009c-pool-concurrency-1"),
                        (client_two, "fe009c-pool-concurrency-2"),
                    ),
                )
            )
        mine_one = client_one.get("/api/v1/leases/mine")
        mine_two = client_two.get("/api/v1/leases/mine")
    finally:
        client_one.close()
        client_two.close()
    assert sorted(response.status_code for response in responses) == [201, 409]
    assert sum(response.status_code == 201 for response in responses) == 1
    assert mine_one.status_code == 200
    assert mine_two.status_code == 200
    assert mine_one.json()["total"] + mine_two.json()["total"] == 1


def test_acquire_is_idempotent_and_replays_first_lease(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    payload = {
        "idempotency_key": "acquire-replay-1",
        "reason": "synthetic acquisition retry",
        "duration_minutes": 60,
    }
    with _client(workspace_db, user=operator, admin=admin) as client:
        first = client.post(f"/api/v1/remote-environments/{environment.id}/leases", json=payload)
        assert first.status_code == 201
        second = client.post(f"/api/v1/remote-environments/{environment.id}/leases", json=payload)
        assert second.status_code == 201
        assert second.json()["id"] == first.json()["id"]
        reused = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={**payload, "duration_minutes": 120},
        )
        assert reused.status_code == 409
        assert reused.json()["error"]["code"] == "LEASE_ACQUISITION_IDEMPOTENCY_KEY_REUSED"
        first_lease_id = uuid.UUID(first.json()["id"])
    with workspace_db() as session:
        assert (
            session.scalar(
                select(WorkspaceLeaseAcquisition).where(
                    WorkspaceLeaseAcquisition.user_id == operator.id,
                    WorkspaceLeaseAcquisition.lease_id == first_lease_id,
                )
            )
            is not None
        )
        acquisition = session.scalar(
            select(WorkspaceLeaseAcquisition).where(
                WorkspaceLeaseAcquisition.user_id == operator.id
            )
        )
        assert acquisition is not None
        assert acquisition.lease_id == first_lease_id
        leases = list(
            session.scalars(
                select(WorkspaceLease).where(WorkspaceLease.workspace_instance_id == instance.id)
            )
        )
        assert len(leases) == 1
        assert leases[0].allocated_proxmox_vm_id == instance.proxmox_vm_id
        assert leases[0].allocated_vm_name == instance.vm_name


def test_instance_maintenance_is_admin_only_and_returns_admin_readback(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    payload = {
        "status": "OFFLINE",
        "vm_ip": "198.51.100.23",
        "guacamole_connection_id": instance.guacamole_connection_id,
    }
    with _client(workspace_db, user=operator) as client:
        forbidden = client.patch(f"/api/v1/workspace-instances/{instance.id}", json=payload)
        assert forbidden.status_code == 403
    with _client(workspace_db, user=operator, admin=admin) as client:
        rejected=client.patch(f"/api/v1/workspace-instances/{instance.id}",json={"guacamole_connection_id":"synthetic-new-binding"})
        assert rejected.status_code==409
        response = client.patch(f"/api/v1/workspace-instances/{instance.id}", json=payload)
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "OFFLINE"
        assert body["vm_ip"] == "198.51.100.23"
        assert body["guacamole_connection_id"] == instance.guacamole_connection_id
        assert body["compatibility_marker"] == "UNCONFIGURED"
        assert body["proxmox_node"] == "redacted-node"
        assert body["proxmox_vm_id"] == instance.proxmox_vm_id
    with workspace_db() as session:
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.object_id == instance.id,
                AuditLog.action == "WORKSPACE_INSTANCE_UPDATED",
            )
        )
        assert audit is not None
        assert audit.change_summary == {"fields": ["guacamole_connection_id", "status", "vm_ip"]}


def test_admin_workspace_instance_routes_return_actual_values_and_preserve_shared_no_leak(
    workspace_db,
) -> None:
    operator, admin, _environment, first, second = _seed(workspace_db, pooled=True)
    assert second is not None

    with _client(workspace_db, user=operator, admin=admin) as client:
        listed = client.get(
            "/api/v1/admin/workspace-instances",
            params={"pool_id": str(first.pool_id), "offset": 0, "limit": 100},
        )
        paged = client.get(
            "/api/v1/admin/workspace-instances",
            params={"offset": 1, "limit": 1, "include_freshness": "true"},
        )
        detail = client.get(f"/api/v1/admin/workspace-instances/{first.id}")
        shared = client.get(
            f"/api/v1/workspace-instances/{first.id}",
            params={"include_freshness": "true"},
        )

    assert listed.status_code == 200
    assert len(listed.json()) == 2
    body = next(item for item in listed.json() if item["id"] == str(first.id))
    assert body["id"] == str(first.id)
    assert body["workspace_instance_id"] == str(first.id)
    assert body["proxmox_node"] == "redacted-node"
    assert body["proxmox_vm_id"] == first.proxmox_vm_id
    assert body["vm_ip"] == "192.0.2.10"
    assert body["guacamole_connection_id"] == "redacted-guacamole-id"
    assert body["compatibility_key"] == "synthetic-compatible"
    assert body["compatibility_marker"] == "MATCHED"
    assert paged.status_code == 200
    assert len(paged.json()["items"]) == 1
    assert paged.json()["freshness"]["server_time"]
    assert detail.status_code == 200
    assert detail.json()["workspace_instance_id"] == str(first.id)
    assert shared.status_code == 200
    shared_body = shared.json()
    for field in (
        "workspace_instance_id",
        "proxmox_node",
        "proxmox_vm_id",
        "vm_ip",
        "guacamole_connection_id",
        "compatibility_key",
        "compatibility_marker",
    ):
        assert field not in shared_body

    with _client(workspace_db, user=operator) as client:
        forbidden = client.get("/api/v1/admin/workspace-instances")
        forbidden_detail = client.get(f"/api/v1/admin/workspace-instances/{first.id}")
    assert forbidden.status_code == 403
    assert forbidden_detail.status_code == 403

    with _client(workspace_db, user=operator, admin=admin) as client:
        missing = client.get(f"/api/v1/admin/workspace-instances/{uuid.uuid4()}")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "WORKSPACE_NOT_FOUND"

    application = create_app()

    def override_db() -> Generator[Session, None, None]:
        with workspace_db() as session:
            yield session

    application.dependency_overrides[get_db] = override_db
    with TestClient(application) as client:
        anonymous = client.get("/api/v1/admin/workspace-instances")
        anonymous_detail = client.get(f"/api/v1/admin/workspace-instances/{first.id}")
    assert anonymous.status_code == 401
    assert anonymous_detail.status_code == 401


def test_admin_workspace_instance_list_has_stable_pages_and_filters(workspace_db) -> None:
    operator, admin, _pool_environment, first, second = _seed(workspace_db, pooled=True)
    assert second is not None

    with workspace_db() as session:
        dedicated_environment = RemoteEnvironment(
            hospital_id=_pool_environment.hospital_id,
            name=f"dedicated-filter-{uuid.uuid4().hex}",
            environment_type=EnvironmentType.PRODUCTION,
            workspace_policy=WorkspacePolicy.DEDICATED,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        session.add(dedicated_environment)
        session.flush()
        dedicated = WorkspaceInstance(
            dedicated_environment_id=dedicated_environment.id,
            proxmox_node="redacted-dedicated-node",
            proxmox_vm_id=3000,
            vm_name="redacted-dedicated-workspace",
            vm_ip="192.0.2.44",
            guacamole_connection_id=f"dedicated-guac-{uuid.uuid4().hex}",
            status=WorkspaceInstanceStatus.AVAILABLE,
            proxmox_status=ProxmoxStatus.RUNNING,
            proxmox_last_synced_at=utcnow(),
        )
        session.add(dedicated)
        session.flush()
        first_row = session.get(WorkspaceInstance, first.id)
        second_row = session.get(WorkspaceInstance, second.id)
        dedicated_row = session.get(WorkspaceInstance, dedicated.id)
        assert first_row is not None
        assert second_row is not None
        assert dedicated_row is not None
        first_row.status = WorkspaceInstanceStatus.MAINTENANCE
        second_row.status = WorkspaceInstanceStatus.OFFLINE
        dedicated_row.status = WorkspaceInstanceStatus.AVAILABLE
        session.commit()

    with _client(workspace_db, user=operator, admin=admin) as client:
        full = client.get("/api/v1/admin/workspace-instances", params={"limit": 100})
        first_page = client.get(
            "/api/v1/admin/workspace-instances", params={"offset": 0, "limit": 2}
        )
        second_page = client.get(
            "/api/v1/admin/workspace-instances", params={"offset": 2, "limit": 2}
        )
        offline = client.get("/api/v1/admin/workspace-instances", params={"status": "OFFLINE"})
        dedicated_filter = client.get(
            "/api/v1/admin/workspace-instances",
            params={"dedicated_environment_id": str(dedicated_environment.id)},
        )

    assert full.status_code == 200
    all_ids = [item["id"] for item in full.json()]
    assert all_ids == sorted(all_ids)
    assert first_page.status_code == second_page.status_code == 200
    first_page_ids = [item["id"] for item in first_page.json()]
    second_page_ids = [item["id"] for item in second_page.json()]
    assert set(first_page_ids).isdisjoint(second_page_ids)
    assert first_page_ids + second_page_ids == all_ids
    assert offline.status_code == 200
    assert [item["id"] for item in offline.json()] == [str(second.id)]
    assert all(item["status"] == "OFFLINE" for item in offline.json())
    assert dedicated_filter.status_code == 200
    assert [item["id"] for item in dedicated_filter.json()] == [str(dedicated.id)]


@pytest.mark.parametrize("historic_flag", [False, True])
def test_admin_patch_retired_collaboration_flag_is_a_noop(workspace_db, historic_flag) -> None:
    operator, admin, _environment, instance, _ = _seed(workspace_db)
    with workspace_db() as session:
        row = session.get(WorkspaceInstance, instance.id)
        assert row is not None
        row.collaboration_enabled = historic_flag
        session.commit()

    endpoint = f"/api/v1/workspace-instances/{instance.id}"
    with _client(workspace_db, user=operator, admin=admin) as client:
        response = client.patch(endpoint, json={"collaboration_enabled": not historic_flag})
        assert response.status_code == 200
        assert response.json()["collaboration_enabled"] is historic_flag
        assert client.patch(endpoint, json={"collaboration_enabled": None}).status_code == 422

    with workspace_db() as session:
        assert session.scalar(
            select(AuditLog).where(
                AuditLog.object_id == instance.id,
                AuditLog.action == "WORKSPACE_INSTANCE_UPDATED",
            )
        ) is None


def test_admin_instance_patch_null_and_blank_optional_fields_preserve_values(workspace_db) -> None:
    operator, admin, _environment, instance, _ = _seed(workspace_db, pooled=True)
    assert instance.compatibility_key == "synthetic-compatible"
    with _client(workspace_db, user=operator, admin=admin) as client:
        patched = client.patch(
            f"/api/v1/workspace-instances/{instance.id}",
            json={
                "status": "OFFLINE",
                "vm_ip": None,
                "guacamole_connection_id": "",
                "compatibility_key": None,
            },
        )
        readback = client.get(f"/api/v1/admin/workspace-instances/{instance.id}")

    assert patched.status_code == 200
    assert readback.status_code == 200
    body = readback.json()
    assert body["status"] == "OFFLINE"
    assert body["proxmox_node"] == instance.proxmox_node
    assert body["proxmox_vm_id"] == instance.proxmox_vm_id
    assert body["vm_ip"] == instance.vm_ip
    assert body["guacamole_connection_id"] == instance.guacamole_connection_id
    assert body["compatibility_key"] == instance.compatibility_key


def test_admin_workspace_instance_compatibility_marker_is_derived_from_current_values(
    workspace_db,
) -> None:
    operator, admin, _environment, first, second = _seed(workspace_db, pooled=True)
    assert second is not None
    with workspace_db() as session:
        loaded = session.get(WorkspaceInstance, second.id)
        assert loaded is not None
        loaded.compatibility_key = "different-compatible"
        session.commit()

    with _client(workspace_db, user=operator, admin=admin) as client:
        mismatched = client.get(f"/api/v1/admin/workspace-instances/{second.id}")
        with workspace_db() as session:
            loaded = session.get(WorkspaceInstance, first.id)
            assert loaded is not None
            loaded.compatibility_key = None
            session.commit()
        unconfigured = client.get(f"/api/v1/admin/workspace-instances/{first.id}")

    assert mismatched.status_code == 200
    assert mismatched.json()["compatibility_marker"] == "MISMATCHED"
    assert unconfigured.status_code == 200
    assert unconfigured.json()["compatibility_marker"] == "UNCONFIGURED"


def test_legacy_free_text_create_requires_c2_source_markers(workspace_db) -> None:
    operator, admin, environment, _instance, _ = _seed(workspace_db)
    payload = {
        "dedicated_environment_id": str(environment.id),
        "proxmox_node": "redacted-node-created",
        "proxmox_vm_id": 424242,
        "vm_name": "redacted-created-workspace",
        "vm_ip": "192.0.2.44",
        "guacamole_connection_id": "redacted-created-guacamole-id",
        "status": "OFFLINE",
    }
    with _client(workspace_db, user=operator, admin=admin) as client:
        response = client.post("/api/v1/workspace-instances", json=payload)

    assert response.status_code == 422
    with workspace_db() as session:
        assert session.scalar(select(WorkspaceInstance).where(WorkspaceInstance.proxmox_vm_id==payload['proxmox_vm_id'])) is None


def test_admin_cannot_create_or_update_runtime_lease_states(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    runtime_payload = {
        "dedicated_environment_id": str(environment.id),
        "proxmox_node": "redacted-node-2",
        "proxmox_vm_id": 4242,
        "vm_name": "redacted-runtime-state",
        "status": "LEASED",
    }
    with _client(workspace_db, user=operator, admin=admin) as client:
        created = client.post("/api/v1/workspace-instances", json=runtime_payload)
        assert created.status_code == 422
        patched = client.patch(
            f"/api/v1/workspace-instances/{instance.id}", json={"status": "IN_USE"}
        )
        assert patched.status_code == 409
        assert patched.json()["error"]["code"] == "WORKSPACE_INSTANCE_STATUS_CONFLICT"


def test_shared_pool_rejects_incompatible_instances(workspace_db) -> None:
    operator, admin, environment, first, second = _seed(workspace_db, pooled=True)
    assert second is not None
    with workspace_db() as session:
        for pooled_instance in session.scalars(
            select(WorkspaceInstance).where(WorkspaceInstance.pool_id == first.pool_id)
        ):
            pooled_instance.compatibility_key = "different-compatibility"
        session.commit()
    with _client(workspace_db, user=operator, admin=admin) as client:
        response = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={
                "idempotency_key": "incompatible-acquire-1",
                "reason": "synthetic compatibility check",
            },
        )
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "WORKSPACE_INCOMPATIBLE"
    with workspace_db() as session:
        audit = session.scalar(select(AuditLog).where(AuditLog.action == "LEASE_ACQUIRE_FAILED"))
        assert audit is not None
        assert audit.object_type == "REMOTE_ENVIRONMENT"
        assert audit.object_id == environment.id


def test_acquire_excludes_orphan_active_session_member(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    with workspace_db() as session:
        started_at = utcnow() - timedelta(hours=2)
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASED,
            started_at=started_at,
            expected_end_at=started_at + timedelta(hours=1),
            released_at=started_at + timedelta(minutes=30),
        )
        session.add(lease)
        session.flush()
        session.add(
            RemoteSession(lease_id=lease.id, guacamole_session_id="synthetic-orphan-session")
        )
        instance.status = WorkspaceInstanceStatus.AVAILABLE
        session.commit()
        orphan_lease_id = lease.id
    with _client(workspace_db, user=operator, admin=admin) as client:
        payload = {
            "idempotency_key": "orphan-session-acquire-1",
            "reason": "synthetic orphan session check",
        }
        first = client.post(f"/api/v1/remote-environments/{environment.id}/leases", json=payload)
        assert first.status_code == 409
        assert first.json()["error"]["code"] == "WORKSPACE_BUSY"
        repeated = client.post(f"/api/v1/remote-environments/{environment.id}/leases", json=payload)
        assert repeated.status_code == 409
        assert repeated.json()["error"]["code"] == "WORKSPACE_BUSY"
    with workspace_db() as session:
        loaded_instance = session.get(WorkspaceInstance, instance.id)
        assert loaded_instance is not None
        assert loaded_instance.status == WorkspaceInstanceStatus.AVAILABLE
        assert session.scalar(select(WorkspaceLease).where(WorkspaceLease.id == orphan_lease_id))
        acquisition = session.scalar(
            select(WorkspaceLeaseAcquisition).where(
                WorkspaceLeaseAcquisition.user_id == operator.id
            )
        )
        assert acquisition is not None
        assert acquisition.result_error_code == "WORKSPACE_BUSY"


def test_pool_acquisition_skips_orphan_member_and_uses_safe_member(workspace_db) -> None:
    operator, admin, environment, first, second = _seed(workspace_db, pooled=True)
    assert second is not None
    with workspace_db() as session:
        started_at = utcnow() - timedelta(hours=2)
        orphan_lease = WorkspaceLease(
            workspace_instance_id=first.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASED,
            started_at=started_at,
            expected_end_at=started_at + timedelta(hours=1),
            released_at=started_at + timedelta(minutes=30),
        )
        session.add(orphan_lease)
        session.flush()
        session.add(
            RemoteSession(lease_id=orphan_lease.id, guacamole_session_id="synthetic-pool-orphan")
        )
        first.status = WorkspaceInstanceStatus.AVAILABLE
        session.commit()

    with _client(workspace_db, user=operator, admin=admin) as client:
        response = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={"idempotency_key": "pool-orphan-safe-1", "reason": "synthetic pool orphan"},
        )
        assert response.status_code == 201
        assert response.json()["workspace_instance_id"] == str(second.id)


def test_acquire_integrity_error_classification_is_slot_specific() -> None:
    slot_error = IntegrityError(
        "INSERT INTO workspace_lease_slots ...", {}, ValueError("Duplicate entry")
    )
    other_error = IntegrityError(
        "INSERT INTO workspace_leases ...", {}, ValueError("Duplicate entry")
    )
    assert workspace_service._is_lease_slot_conflict(slot_error) is True
    assert workspace_service._is_lease_slot_conflict(other_error) is False


def test_renew_returns_stable_lease_shape_and_offline_is_not_allocated(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    with _client(workspace_db, user=operator, admin=admin) as client:
        acquired = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={"idempotency_key": "renew-acquire-1", "reason": "synthetic renewal"},
        )
        assert acquired.status_code == 201
        lease = acquired.json()
        assert lease["started_at"].endswith("Z")
        assert lease["expected_end_at"].endswith("Z")
        requested_end = (
            datetime.fromisoformat(lease["expected_end_at"].replace("Z", "+00:00"))
            + timedelta(hours=1)
        ).isoformat()
        renewed = client.post(
            f"/api/v1/leases/{lease['id']}/renew",
            json={"expected_end_at": requested_end, "idempotency_key": "renew-1"},
        )
        assert renewed.status_code == 200
        assert renewed.json()["expected_end_at"] > lease["expected_end_at"]
        repeated = client.post(
            f"/api/v1/leases/{lease['id']}/renew",
            json={"expected_end_at": requested_end, "idempotency_key": "renew-1"},
        )
        assert repeated.status_code == 200
        assert repeated.json()["expected_end_at"] == renewed.json()["expected_end_at"]
        reused = client.post(
            f"/api/v1/leases/{lease['id']}/renew",
            json={
                "duration_minutes": 30,
                "expected_end_at": requested_end,
                "idempotency_key": "renew-1",
            },
        )
        assert reused.status_code == 409
        assert reused.json()["error"]["code"] == "LEASE_IDEMPOTENCY_KEY_REUSED"
        relative = client.post(
            f"/api/v1/leases/{lease['id']}/renew",
            json={"duration_minutes": 30, "idempotency_key": "renew-relative-1"},
        )
        assert relative.status_code == 200
        relative_retry = client.post(
            f"/api/v1/leases/{lease['id']}/renew",
            json={"duration_minutes": 30, "idempotency_key": "renew-relative-1"},
        )
        assert relative_retry.status_code == 200
        assert relative_retry.json()["expected_end_at"] == relative.json()["expected_end_at"]
    with _client(workspace_db, user=operator, admin=admin) as client:
        # The active lease is released first; the administrator then marks the
        # VM offline, which must never be selected by a subsequent acquisition.
        assert client.post(f"/api/v1/leases/{lease['id']}/release", json={}).status_code == 200
        assert (
            client.patch(
                f"/api/v1/workspace-instances/{instance.id}", json={"status": "OFFLINE"}
            ).status_code
            == 200
        )
        unavailable = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={"idempotency_key": "offline-acquire-1", "reason": "synthetic offline check"},
        )
        assert unavailable.status_code == 409
        assert unavailable.json()["error"]["code"] == "VM_OFFLINE"


def test_shared_pool_uses_available_candidate_and_reports_busy(workspace_db) -> None:
    operator, admin, environment, first, second = _seed(workspace_db, pooled=True)
    assert second is not None
    with workspace_db() as session:
        session.add(
            WorkspaceInstance(
                pool_id=first.pool_id,
                proxmox_node="redacted-node",
                proxmox_vm_id=3000,
                vm_name="redacted-workspace-3",
                compatibility_key="synthetic-compatible",
                status=WorkspaceInstanceStatus.MAINTENANCE,
                proxmox_status=ProxmoxStatus.RUNNING,
                proxmox_last_synced_at=utcnow(),
            )
        )
        session.commit()
    with _client(workspace_db, user=operator, admin=admin) as client:
        first_response = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={"idempotency_key": "pool-acquire-1", "reason": "synthetic pool check"},
        )
        assert first_response.status_code == 201
        second_response = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={"idempotency_key": "pool-acquire-2", "reason": "synthetic pool check"},
        )
        assert second_response.status_code == 201
        busy = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={"idempotency_key": "pool-acquire-3", "reason": "synthetic pool check"},
        )
        assert busy.status_code == 409
        assert busy.json()["error"]["code"] == "WORKSPACE_BUSY"
        busy_retry = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={"idempotency_key": "pool-acquire-3", "reason": "synthetic pool check"},
        )
        assert busy_retry.status_code == 409
        assert busy_retry.json()["error"]["code"] == "WORKSPACE_BUSY"


def test_release_is_idempotent_and_other_user_cannot_release(workspace_db) -> None:
    operator, admin, environment, _, _ = _seed(workspace_db)
    other = User(feishu_user_id=f"other-{uuid.uuid4().hex}", name="脱敏其他用户")
    with workspace_db() as session:
        session.add(other)
        session.commit()
    with _client(workspace_db, user=operator, admin=admin) as client:
        lease_response = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={"idempotency_key": "release-acquire-1", "reason": "synthetic release check"},
        )
        lease_id = lease_response.json()["id"]
    with _client(workspace_db, user=other, admin=admin) as client:
        forbidden = client.post(f"/api/v1/leases/{lease_id}/release", json={})
        assert forbidden.status_code == 403
        assert forbidden.json()["error"]["code"] == "LEASE_FORBIDDEN"
    with _client(workspace_db, user=operator, admin=admin) as client:
        assert client.post(f"/api/v1/leases/{lease_id}/release", json={}).status_code == 200
        assert client.post(f"/api/v1/leases/{lease_id}/release", json={}).status_code == 200
    with workspace_db() as session:
        lease = session.get(WorkspaceLease, uuid.UUID(lease_id))
        assert lease is not None
        assert lease.status == WorkspaceLeaseStatus.RELEASED
        assert session.scalar(select(AuditLog).where(AuditLog.object_id == lease.id)) is not None


def test_force_release_requires_reason_and_is_admin_only(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    with _client(workspace_db, user=operator, admin=admin) as client:
        lease_id = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={
                "idempotency_key": "force-acquire-1",
                "reason": "synthetic force release check",
            },
        ).json()["id"]
    with _client(workspace_db, user=operator) as client:
        forbidden = client.post(f"/api/v1/leases/{lease_id}/force-release", json={"reason": "x"})
        assert forbidden.status_code == 403
    with _client(workspace_db, user=operator, admin=admin) as client:
        missing_reason = client.post(f"/api/v1/leases/{lease_id}/force-release", json={})
        assert missing_reason.status_code == 422
        released = client.post(
            f"/api/v1/leases/{lease_id}/force-release",
            json={"reason": "synthetic incident", "confirmed": True},
        )
        assert released.status_code == 200
    with workspace_db() as session:
        lease = session.get(WorkspaceLease, uuid.UUID(lease_id))
        assert lease is not None
        assert lease.status == WorkspaceLeaseStatus.FORCE_RELEASED
        assert lease.release_reason == "synthetic incident"
        assert (
            session.get(WorkspaceInstance, instance.id).status == WorkspaceInstanceStatus.AVAILABLE
        )
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.object_id == lease.id, AuditLog.action == "LEASE_FORCE_RELEASED"
            )
        )
        assert audit is not None
        assert audit.object_type == "WORKSPACE_LEASE"
        assert audit.object_id == lease.id
        assert audit.actor_user_id == admin.id
        assert audit.occurred_at is not None
        assert audit.change_summary["from_status"] == "LEASED"
        assert audit.change_summary["workspace_instance_id"] == str(instance.id)
        assert audit.change_summary["remote_environment_id"] == str(environment.id)
        assert audit.change_summary["owner_user_id"] == str(operator.id)
        assert (
            audit.change_summary["reason_sha256"]
            == hashlib.sha256(b"synthetic incident").hexdigest()
        )
        assert audit.change_summary["reason_length"] == len("synthetic incident")
        assert "synthetic incident" not in str(audit.change_summary)


def test_expired_active_session_enters_release_until_disconnect_witness(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.LEASED,
            started_at=utcnow() - timedelta(hours=5),
            expected_end_at=utcnow() - timedelta(hours=1),
        )
        session.add(lease)
        session.flush()
        session.add(
            RemoteSession(
                lease_id=lease.id,
                guacamole_session_id=f"session-{uuid.uuid4()}",
                connect_event_id=uuid.uuid4(),
                connection_id=instance.guacamole_connection_id,
                launch_reference="remote-launch:expired-active-session",
                ticket_digest="a" * 64,
                browser_session_digest="b" * 64,
            )
        )
        instance.status = WorkspaceInstanceStatus.IN_USE
        session.commit()
        lease_id = lease.id
    with workspace_db() as session:
        assert expire_due_leases(session) == 1
        lease = session.get(WorkspaceLease, lease_id)
        assert lease is not None and lease.status == WorkspaceLeaseStatus.RELEASING
        assert lease.release_generation is not None
    with workspace_db() as session:
        remote_session = session.scalar(select(RemoteSession))
        assert remote_session is not None
        remote_session.disconnected_at = utcnow()
        session.commit()
    with workspace_db() as session:
        from app.guacamole import FakeGuacamoleProvider
        from app.tasks.guacamole_revoke import run_revoke_once

        run_revoke_once(
            session,
            FakeGuacamoleProvider(),
            settings=Settings(database_url="sqlite:///ignored"),
        )
        assert session.get(WorkspaceLease, lease_id).status == WorkspaceLeaseStatus.EXPIRED


def test_expiry_finalizes_safe_due_releasing_lease(workspace_db, caplog) -> None:
    """A stale release with no remaining session facts must not strand capacity."""

    operator, _admin, environment, instance, _ = _seed(workspace_db)
    now = utcnow()
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASING,
            started_at=now - timedelta(hours=6),
            expected_end_at=now - timedelta(hours=1),
            last_activity_at=now - timedelta(minutes=5),
            release_reason="admin_force_release",
            force_release_requested=True,
            release_generation=1,
            release_binding_fingerprint=binding_fingerprint(environment, instance, None),
        )
        session.add(lease)
        session.flush()
        session.add(
            GuacamoleRevokeOutbox(
                lease_id=lease.id,
                launch_reference=f"remote-launch:{uuid.uuid4()}",
                reason="FORCE_RELEASED",
                status="SUCCEEDED",
                attempts=1,
                next_attempt_at=now,
                delivered_at=now - timedelta(minutes=4),
                required_for_release=True,
                release_generation=1,
            )
        )
        session.get(WorkspaceInstance, instance.id).status = WorkspaceInstanceStatus.RELEASING
        session.commit()
        lease_id = lease.id

    with workspace_db() as session:
        caplog.set_level("INFO", logger="app.workspaces.service")
        assert expire_due_leases(session, now=now) == 0

    with workspace_db() as session:
        lease = session.get(WorkspaceLease, lease_id)
        assert lease is not None and lease.status == WorkspaceLeaseStatus.FORCE_RELEASED
        assert (
            session.get(WorkspaceInstance, instance.id).status == WorkspaceInstanceStatus.AVAILABLE
        )
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.object_id == lease_id,
                AuditLog.action == "LEASE_NO_SESSION_RELEASED",
            )
        )
        assert audit is not None
    assert "LEASE_EXPIRY_SCAN" in caplog.text
    assert "finalized=1" in caplog.text
    assert "expired=0" in caplog.text
    assert "finalized_releasing=1" in caplog.text


def test_expiry_scan_logs_zero_candidates(workspace_db, caplog) -> None:
    caplog.set_level("INFO", logger="app.workspaces.service")
    with workspace_db() as session:
        assert expire_due_leases(session, now=utcnow()) == 0
    assert "LEASE_EXPIRY_SCAN" in caplog.text
    assert "candidates=0" in caplog.text
    assert "expired=0" in caplog.text


def test_expiry_keeps_releasing_with_legacy_active_session_blocked(workspace_db) -> None:
    operator, _admin, environment, instance, _ = _seed(workspace_db)
    now = utcnow()
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASING,
            started_at=now - timedelta(hours=6),
            expected_end_at=now - timedelta(hours=1),
            last_activity_at=now - timedelta(minutes=5),
            release_reason="admin_force_release",
            force_release_requested=True,
            release_generation=1,
            release_binding_fingerprint=binding_fingerprint(environment, instance, None),
        )
        session.add(lease)
        session.flush()
        session.add(
            GuacamoleRevokeOutbox(
                lease_id=lease.id,
                launch_reference=f"remote-launch:{uuid.uuid4()}",
                reason="FORCE_RELEASED",
                status="SUCCEEDED",
                attempts=1,
                next_attempt_at=now,
            )
        )
        session.add(
            RemoteSession(lease_id=lease.id, guacamole_session_id=f"session-{uuid.uuid4()}")
        )
        session.get(WorkspaceInstance, instance.id).status = WorkspaceInstanceStatus.RELEASING
        session.commit()
        lease_id = lease.id

    with workspace_db() as session:
        assert expire_due_leases(session, now=now) == 0
        lease = session.get(WorkspaceLease, lease_id)
        assert lease is not None and lease.status == WorkspaceLeaseStatus.RELEASING
        assert session.get(WorkspaceLeaseSlot, instance.id) is None
        assert lease.release_generation == 1
        remote_session = session.scalar(select(RemoteSession))
        assert remote_session is not None and remote_session.disconnected_at is None


def test_expiry_keeps_releasing_when_revoke_is_not_succeeded(workspace_db) -> None:
    operator, _admin, environment, instance, _ = _seed(workspace_db)
    now = utcnow()
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASING,
            started_at=now - timedelta(hours=6),
            expected_end_at=now - timedelta(hours=1),
            last_activity_at=now - timedelta(minutes=5),
            release_reason="admin_force_release",
            force_release_requested=True,
            release_generation=1,
            release_binding_fingerprint=binding_fingerprint(environment, instance, None),
        )
        session.add(lease)
        session.flush()
        session.add(
            GuacamoleRevokeOutbox(
                lease_id=lease.id,
                launch_reference=f"remote-launch:{uuid.uuid4()}",
                reason="FORCE_RELEASED",
                status="RETRYABLE",
                attempts=1,
                next_attempt_at=now,
                required_for_release=True,
                release_generation=1,
            )
        )
        session.get(WorkspaceInstance, instance.id).status = WorkspaceInstanceStatus.RELEASING
        session.commit()
        lease_id = lease.id

    with workspace_db() as session:
        assert expire_due_leases(session, now=now) == 0
        lease = session.get(WorkspaceLease, lease_id)
        assert lease is not None and lease.status == WorkspaceLeaseStatus.RELEASING
        assert session.get(WorkspaceLeaseSlot, instance.id) is None
        row = session.scalar(
            select(GuacamoleRevokeOutbox).where(GuacamoleRevokeOutbox.lease_id == lease_id)
        )
        assert row is not None
        assert row.required_for_release is True
        assert row.release_generation == lease.release_generation


@pytest.mark.parametrize("fact_kind", ["committed_claim", "consumed_claim", "connected_intent"])
def test_expiry_blocks_when_handoff_fact_may_still_be_in_flight(
    workspace_db, fact_kind: str
) -> None:
    operator, _admin, environment, instance, _ = _seed(workspace_db)
    now = utcnow()
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.LEASED,
            started_at=now - timedelta(hours=2),
            expected_end_at=now - timedelta(minutes=1),
        )
        session.add(lease)
        session.flush()
        session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=lease.id))
        session.get(WorkspaceInstance, instance.id).status = WorkspaceInstanceStatus.LEASED
        if fact_kind in {"committed_claim", "consumed_claim"}:
            session.add(
                GuacamoleLaunchClaim(
                    lease_id=lease.id,
                    launch_reference=f"remote-launch:{uuid.uuid4()}",
                    redeem_attempt_id=uuid.uuid4(),
                    operation="INITIAL_REDEEM",
                    state="COMMITTED" if fact_kind == "committed_claim" else "CONSUMED",
                    claim_expires_at=now + timedelta(minutes=5),
                    browser_session_digest="redacted-browser-session-digest",
                )
            )
        else:
            session.add(
                GuacamoleLaunchIntent(
                    lease_id=lease.id,
                    idempotency_key_hash="redacted-idempotency-hash",
                    request_fingerprint="redacted-request-fingerprint",
                    connection_id="redacted-connection-id",
                    launch_reference=f"remote-launch:{uuid.uuid4()}",
                    status=GuacamoleLaunchIntentStatus.CONNECTED,
                    expires_at=now + timedelta(minutes=5),
                )
            )
        session.commit()
        lease_id = lease.id

    with workspace_db() as session:
        assert expire_due_leases(session, now=now) == 1
        lease = session.get(WorkspaceLease, lease_id)
        assert lease is not None and lease.status == WorkspaceLeaseStatus.RELEASING
        instance = session.get(WorkspaceInstance, instance.id)
        assert instance is not None and instance.status == WorkspaceInstanceStatus.RELEASING
        assert session.get(WorkspaceLeaseSlot, instance.id) is not None
        assert session.scalars(select(GuacamoleRevokeOutbox)).all()


def test_expire_rechecks_expected_end_after_lease_lock(workspace_db, monkeypatch) -> None:
    operator, _admin, environment, instance, _ = _seed(workspace_db)
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.LEASED,
            started_at=utcnow() - timedelta(hours=2),
            expected_end_at=utcnow() - timedelta(minutes=1),
        )
        session.add(lease)
        session.flush()
        session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=lease.id))
        instance.status = WorkspaceInstanceStatus.LEASED
        session.commit()
        lease_id = lease.id

    original_locked_lease = workspace_service._locked_lease

    def simulate_renewal_after_snapshot(
        session: Session, candidate_id: uuid.UUID
    ) -> WorkspaceLease:
        candidate = session.get(WorkspaceLease, candidate_id)
        assert candidate is not None
        candidate.expected_end_at = utcnow() + timedelta(hours=1)
        session.flush()
        return original_locked_lease(session, candidate_id)

    monkeypatch.setattr(workspace_service, "_locked_lease", simulate_renewal_after_snapshot)
    with workspace_db() as session:
        assert expire_due_leases(session) == 0
        session.commit()
        lease = session.get(WorkspaceLease, lease_id)
        assert lease is not None
        assert lease.status == WorkspaceLeaseStatus.LEASED
        assert session.get(WorkspaceLeaseSlot, instance.id) is not None


def test_release_with_legacy_active_session_is_blocked(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    with _client(workspace_db, user=operator, admin=admin) as client:
        acquired = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={
                "idempotency_key": "active-release-acquire-1",
                "reason": "synthetic active session release",
            },
        )
        lease_id = acquired.json()["id"]
    with workspace_db() as session:
        lease = session.get(WorkspaceLease, uuid.UUID(lease_id))
        assert lease is not None
        lease.status = WorkspaceLeaseStatus.IN_USE
        instance = session.get(WorkspaceInstance, instance.id)
        assert instance is not None
        instance.status = WorkspaceInstanceStatus.IN_USE
        session.add(
            RemoteSession(lease_id=lease.id, guacamole_session_id="synthetic-active-session")
        )
        session.commit()
    with _client(workspace_db, user=operator, admin=admin) as client:
        cannot_maintain_active = client.patch(
            f"/api/v1/workspace-instances/{instance.id}", json={"status": "OFFLINE"}
        )
        assert cannot_maintain_active.status_code == 409
        assert cannot_maintain_active.json()["error"]["code"] == "WORKSPACE_IN_USE"
        releasing = client.post(
            f"/api/v1/leases/{lease_id}/force-release",
            json={"reason": "脱敏强制释放验证", "confirmed": True},
        )
        assert releasing.status_code == 409
        assert releasing.json()["error"]["code"] == "LEGACY_ACTIVE_IDENTITY_BLOCKER"
    with workspace_db() as session:
        blocked_lease = session.get(WorkspaceLease, uuid.UUID(lease_id))
        assert blocked_lease is not None and blocked_lease.status == WorkspaceLeaseStatus.IN_USE
        assert blocked_lease.release_generation is None
        assert session.scalar(select(GuacamoleRevokeOutbox)) is None
        active_session = session.scalar(select(RemoteSession))
        assert active_session is not None and active_session.disconnected_at is None


def test_complete_release_ignores_historical_dead_letter_outside_current_fence(
    workspace_db,
) -> None:
    """A previous reconnect cleanup failure must not strand a later release."""

    operator, admin, environment, instance, _ = _seed(workspace_db)
    now = utcnow()
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASING,
            started_at=now - timedelta(hours=1),
            expected_end_at=now + timedelta(hours=1),
            release_generation=3,
            force_release_requested=True,
        )
        session.add(lease)
        session.flush()
        session.add_all(
            [
                GuacamoleRevokeOutbox(
                    lease_id=lease.id,
                    launch_reference="historical-launch",
                    reason="NEW_SESSION_AFTER_DISCONNECT",
                    status="DEAD_LETTER",
                    next_attempt_at=now,
                    required_for_release=False,
                    release_generation=2,
                ),
                GuacamoleRevokeOutbox(
                    lease_id=lease.id,
                    launch_reference="current-release-launch",
                    reason="FORCE_RELEASED",
                    status="SUCCEEDED",
                    next_attempt_at=now,
                    required_for_release=True,
                    release_generation=3,
                    delivered_at=now,
                ),
            ]
        )
        instance.status = WorkspaceInstanceStatus.RELEASING
        session.commit()

    with workspace_db() as session:
        completed = complete_release(session, lease.id, actor_user_id=admin.id)

    assert completed.status == WorkspaceLeaseStatus.FORCE_RELEASED


def test_release_does_not_promote_historical_active_facts(workspace_db) -> None:
    """A stale witnessed handoff must stay housekeeping, not block reuse."""

    operator, _admin, environment, instance, _ = _seed(workspace_db)
    now = utcnow()
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.DISCONNECTED,
            started_at=now - timedelta(hours=1),
            expected_end_at=now + timedelta(hours=1),
        )
        session.add(lease)
        session.flush()
        session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=lease.id))
        intent = GuacamoleLaunchIntent(
            lease_id=lease.id,
            idempotency_key_hash="historical-fact-key",
            request_fingerprint="historical-fact-fingerprint",
            connection_id=instance.guacamole_connection_id,
            launch_reference="historical-active-fact",
            status=GuacamoleLaunchIntentStatus.CONNECTED,
            expires_at=now + timedelta(minutes=5),
        )
        claim = GuacamoleLaunchClaim(
            lease_id=lease.id,
            launch_reference="historical-active-fact",
            redeem_attempt_id=uuid.uuid4(),
            operation="INITIAL_REDEEM",
            state="CONSUMED",
            claim_expires_at=now + timedelta(minutes=5),
        )
        session.add_all([intent, claim])
        session.flush()
        old_fact_at = now - timedelta(minutes=20)
        intent.updated_at = old_fact_at
        claim.created_at = old_fact_at
        session.add(
            RemoteSession(
                lease_id=lease.id,
                guacamole_session_id="historical-active-session",
                connected_at=now - timedelta(minutes=15),
                disconnected_at=now - timedelta(minutes=10),
            )
        )
        historical = GuacamoleRevokeOutbox(
            lease_id=lease.id,
            launch_reference="historical-active-fact",
            reason="NEW_SESSION_AFTER_DISCONNECT",
            status="DEAD_LETTER",
            next_attempt_at=now,
            required_for_release=False,
        )
        session.add(historical)
        instance.status = WorkspaceInstanceStatus.DISCONNECTED
        session.commit()
        lease_id = lease.id

    with workspace_db() as session:
        released = workspace_service.release_lease(
            session,
            lease_id=lease_id,
            user_id=operator.id,
        )
        assert released.status == WorkspaceLeaseStatus.RELEASED

    with workspace_db() as session:
        stored = session.get(WorkspaceLease, lease_id)
        assert stored is not None and stored.status == WorkspaceLeaseStatus.RELEASED
        stale_claim = session.scalar(
            select(GuacamoleLaunchClaim).where(
                GuacamoleLaunchClaim.lease_id == lease_id,
                GuacamoleLaunchClaim.launch_reference == "historical-active-fact",
            )
        )
        assert stale_claim is not None and stale_claim.state == "CANCELLED"
        stale_intent = session.scalar(
            select(GuacamoleLaunchIntent).where(
                GuacamoleLaunchIntent.lease_id == lease_id,
                GuacamoleLaunchIntent.launch_reference == "historical-active-fact",
            )
        )
        assert (
            stale_intent is not None and stale_intent.status == GuacamoleLaunchIntentStatus.EXPIRED
        )
        historical = session.scalar(
            select(GuacamoleRevokeOutbox).where(
                GuacamoleRevokeOutbox.lease_id == lease_id,
                GuacamoleRevokeOutbox.launch_reference == "historical-active-fact",
            )
        )
        assert historical is not None
        assert historical.required_for_release is False
        assert historical.status == "DEAD_LETTER"


def test_expiry_scan_does_not_rearm_current_dead_letter(workspace_db) -> None:
    """A current-generation failure needs explicit admin retry, not a scan."""

    operator, _admin, environment, instance, _ = _seed(workspace_db)
    now = utcnow()
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASING,
            started_at=now - timedelta(hours=2),
            expected_end_at=now - timedelta(minutes=1),
            release_reason="lease_expired",
            release_generation=7,
            release_binding_fingerprint=binding_fingerprint(environment, instance, None),
        )
        session.add(lease)
        session.flush()
        session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=lease.id))
        session.add(
            GuacamoleRevokeOutbox(
                lease_id=lease.id,
                launch_reference="current-dead-letter",
                reason="LEASE_EXPIRED",
                status="DEAD_LETTER",
                attempts=4,
                rearm_count=2,
                next_attempt_at=now,
                required_for_release=True,
                release_generation=7,
            )
        )
        instance.status = WorkspaceInstanceStatus.RELEASING
        session.commit()
        lease_id = lease.id

    with workspace_db() as session:
        assert expire_due_leases(session, now=now) == 0
    with workspace_db() as session:
        assert expire_due_leases(session, now=now) == 0

    with workspace_db() as session:
        row = session.scalar(
            select(GuacamoleRevokeOutbox).where(
                GuacamoleRevokeOutbox.lease_id == lease_id,
                GuacamoleRevokeOutbox.launch_reference == "current-dead-letter",
            )
        )
        assert row is not None
        assert row.status == "DEAD_LETTER"
        assert row.attempts == 4
        assert row.rearm_count == 2


def test_incomplete_current_release_fence_fails_closed(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    now = utcnow()
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASING,
            started_at=now - timedelta(minutes=20),
            expected_end_at=now + timedelta(hours=1),
            release_generation=12,
            force_release_requested=True,
        )
        instance.status = WorkspaceInstanceStatus.RELEASING
        session.add(lease)
        session.commit()
        lease_id = lease.id

    with workspace_db() as session:
        with pytest.raises(AppError) as error:
            complete_release(session, lease_id, actor_user_id=admin.id)
        assert error.value.code == "GUACAMOLE_REVOKE_PENDING"
        session.rollback()
        pending = session.get(WorkspaceLease, lease_id)
        assert pending is not None and pending.status == WorkspaceLeaseStatus.RELEASING


def test_service_state_transitions_are_idempotent(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    del admin
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.LEASED,
            started_at=utcnow(),
            expected_end_at=utcnow() + timedelta(hours=1),
        )
        session.add(lease)
        session.flush()
        session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=lease.id))
        instance.status = WorkspaceInstanceStatus.LEASED
        session.commit()
        lease_id = lease.id
    with workspace_db() as session:
        assert (
            mark_in_use(session, lease_id, actor_user_id=operator.id).status
            == WorkspaceLeaseStatus.IN_USE
        )
        session.commit()
    with workspace_db() as session:
        assert (
            mark_disconnected(session, lease_id, actor_user_id=operator.id).status
            == WorkspaceLeaseStatus.DISCONNECTED
        )
        session.commit()
        assert (
            mark_disconnected(session, lease_id, actor_user_id=operator.id).status
            == WorkspaceLeaseStatus.DISCONNECTED
        )
        session.rollback()


def test_releasing_lease_cannot_reenter_session_states(workspace_db) -> None:
    operator, _admin, environment, instance, _ = _seed(workspace_db)
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASING,
            started_at=utcnow(),
            expected_end_at=utcnow() + timedelta(hours=1),
        )
        session.add(lease)
        session.flush()
        session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=lease.id))
        instance.status = WorkspaceInstanceStatus.RELEASING
        session.commit()
        lease_id = lease.id
    with workspace_db() as session:
        with pytest.raises(AppError, match="Lease cannot enter use"):
            mark_in_use(session, lease_id, actor_user_id=operator.id)
        session.rollback()
        with pytest.raises(AppError, match="can only disconnect"):
            mark_disconnected(session, lease_id, actor_user_id=operator.id)


def test_expiry_blocks_legacy_in_use_lease_without_identity(workspace_db) -> None:
    """An expired legacy session remains fenced until v1 identity is present."""

    operator, _admin, environment, instance, _ = _seed(workspace_db)
    now = utcnow()
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.IN_USE,
            started_at=now - timedelta(hours=5),
            expected_end_at=now - timedelta(minutes=1),
            last_activity_at=now - timedelta(minutes=1),
        )
        session.add(lease)
        session.flush()
        session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=lease.id))
        session.add(
            GuacamoleLaunchIntent(
                lease_id=lease.id,
                idempotency_key_hash="expired-in-use-key",
                request_fingerprint="expired-in-use-fingerprint",
                connection_id=instance.guacamole_connection_id,
                launch_reference="remote-launch:expired-in-use",
                status=GuacamoleLaunchIntentStatus.CONNECTED,
                expires_at=now + timedelta(minutes=5),
            )
        )
        session.add(
            RemoteSession(
                lease_id=lease.id,
                guacamole_session_id="expired-in-use-session",
            )
        )
        instance.status = WorkspaceInstanceStatus.IN_USE
        session.commit()
        lease_id = lease.id

    with workspace_db() as session:
        assert expire_due_leases(session, now=now) == 0

    with workspace_db() as session:
        lease = session.get(WorkspaceLease, lease_id)
        assert lease is not None
        assert lease.status == WorkspaceLeaseStatus.IN_USE
        assert lease.release_generation is None
        assert lease.release_reason is None
        assert session.get(WorkspaceLeaseSlot, instance.id) is not None
        rows = session.scalars(
            select(GuacamoleRevokeOutbox).where(
                GuacamoleRevokeOutbox.lease_id == lease_id,
            )
        ).all()
        assert rows == []
        remote_session = session.scalar(select(RemoteSession))
        assert remote_session is not None and remote_session.disconnected_at is None


def test_expiry_closes_consumed_handoff_without_connect_after_revoke(workspace_db) -> None:
    """A handoff that never persisted a session is closed by the revoke ack."""

    from app.guacamole import FakeGuacamoleProvider
    from app.tasks.guacamole_revoke import run_revoke_once

    operator, _admin, environment, instance, _ = _seed(workspace_db)
    now = utcnow() - timedelta(minutes=3)
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.LEASED,
            started_at=now - timedelta(hours=2),
            expected_end_at=now - timedelta(minutes=1),
        )
        session.add(lease)
        session.flush()
        session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=lease.id))
        session.add(
            GuacamoleLaunchClaim(
                lease_id=lease.id,
                launch_reference="remote-launch:expired-no-connect",
                redeem_attempt_id=uuid.uuid4(),
                operation="INITIAL_REDEEM",
                state="CONSUMED",
                browser_session_digest="redacted-browser-session-digest",
                claim_expires_at=now + timedelta(minutes=5),
            )
        )
        instance.status = WorkspaceInstanceStatus.LEASED
        session.commit()
        lease_id = lease.id

    with workspace_db() as session:
        assert expire_due_leases(session, now=now) == 1
        pending = session.get(WorkspaceLease, lease_id)
        assert pending is not None and pending.status == WorkspaceLeaseStatus.RELEASING

    with workspace_db() as session:
        delivered = run_revoke_once(
            session,
            FakeGuacamoleProvider(),
            settings=Settings(database_url="sqlite:///ignored"),
        )
        assert delivered is not None
        completed = session.get(WorkspaceLease, lease_id)
        assert completed is not None and completed.status == WorkspaceLeaseStatus.EXPIRED
        member = session.get(WorkspaceInstance, instance.id)
        assert member is not None and member.status == WorkspaceInstanceStatus.AVAILABLE


@pytest.mark.parametrize("pooled", [False, True], ids=["dedicated", "pool"])
def test_worker_iteration_expires_and_reuses_after_pve_check(workspace_db, pooled: bool) -> None:
    """The scheduled worker closes both resource modes only after a fresh PVE read."""

    from app.guacamole import FakeGuacamoleProvider
    from app.tasks.guacamole_revoke import run_worker_iteration

    operator, _admin, environment, instance, _ = _seed(workspace_db, pooled=pooled)
    now = utcnow() + timedelta(seconds=5)
    with workspace_db() as session:
        stored = session.get(WorkspaceInstance, instance.id)
        assert stored is not None
        stored.proxmox_last_synced_at = now - timedelta(hours=1)
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.LEASED,
            started_at=now - timedelta(hours=2),
            expected_end_at=now - timedelta(minutes=1),
            last_activity_at=now - timedelta(minutes=5),
        )
        session.add(lease)
        session.flush()
        session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=lease.id))
        intent = GuacamoleLaunchIntent(
            lease_id=lease.id,
            idempotency_key_hash=f"worker-expiry-key-{pooled}",
            request_fingerprint=f"worker-expiry-fingerprint-{pooled}",
            connection_id=stored.guacamole_connection_id,
            launch_reference=f"remote-launch:worker-expiry-{pooled}",
            status=GuacamoleLaunchIntentStatus.CONNECTED,
            expires_at=now + timedelta(minutes=5),
        )
        session.add(intent)
        disconnected_at = now - timedelta(minutes=1)
        session.add(
            RemoteSession(
                lease_id=lease.id,
                guacamole_session_id=f"worker-expiry-session-{pooled}",
                connected_at=now - timedelta(minutes=2),
                disconnected_at=disconnected_at,
            )
        )
        session.flush()
        # This is a witnessed, historical connection.  The timestamp must be
        # before the witness; otherwise the normal external-fact guard treats
        # the freshly inserted CONNECTED intent as a possible in-flight
        # handoff and correctly blocks completion before the PVE gate.
        intent.created_at = disconnected_at - timedelta(seconds=1)
        intent.updated_at = disconnected_at - timedelta(seconds=1)
        stored.status = WorkspaceInstanceStatus.LEASED
        session.commit()
        lease_id = lease.id

    snapshot = ProxmoxVmSnapshot(
        node=instance.proxmox_node,
        vm_id=instance.proxmox_vm_id,
        name="redacted-worker-expiry",
        status=ProxmoxStatus.RUNNING,
        uptime_seconds=120,
        cpu_usage=0.1,
        memory_used_bytes=1024,
        memory_max_bytes=2048,
        # ``now`` is deliberately advanced to exercise expiry; the provider
        # timestamp itself must remain within the receive-time consistency
        # window enforced by the observation completion gate.
        collected_at=utcnow(),
    )
    provider = FakeProxmoxProvider({(instance.proxmox_node, instance.proxmox_vm_id): snapshot})
    with workspace_db() as session:
        result = run_worker_iteration(
            session,
            FakeGuacamoleProvider(),
            settings=Settings(
                database_url="sqlite:///ignored",
                guacamole_disconnect_alert_seconds=30,
            ),
            now=now,
            proxmox_provider=provider,
        )
        assert result is not None

    assert provider.calls == [(instance.proxmox_node, instance.proxmox_vm_id)]
    with workspace_db() as session:
        completed = session.get(WorkspaceLease, lease_id)
        member = session.get(WorkspaceInstance, instance.id)
        assert completed is not None and completed.status == WorkspaceLeaseStatus.EXPIRED
        assert member is not None
        assert member.reuse_status.value == "READY"
        assert member.status == WorkspaceInstanceStatus.AVAILABLE


@pytest.mark.parametrize("pooled", [False, True], ids=["dedicated", "pool"])
def test_worker_expiry_uses_settings_refresh_budget(workspace_db, pooled: bool) -> None:
    """Expiry completion must use worker freshness and the shared PVE budget."""

    from app.guacamole import FakeGuacamoleProvider
    from app.tasks.guacamole_revoke import run_worker_iteration

    operator, _admin, environment, instance, _ = _seed(workspace_db, pooled=pooled)
    now = utcnow() + timedelta(seconds=5)
    with workspace_db() as session:
        stored = session.get(WorkspaceInstance, instance.id)
        assert stored is not None
        stored.proxmox_last_synced_at = now - timedelta(seconds=120)
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.LEASED,
            started_at=now - timedelta(hours=2),
            expected_end_at=now - timedelta(minutes=1),
            last_activity_at=now - timedelta(minutes=5),
        )
        session.add(lease)
        session.flush()
        session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=lease.id))
        session.commit()

    provider = _ExpiryBudgetRecordingProxmoxProvider()
    settings = Settings(
        database_url="sqlite:///ignored",
        guacamole_disconnect_alert_seconds=30,
        proxmox_timeout_seconds=10,
        proxmox_refresh_budget_seconds=2.0,
        proxmox_snapshot_max_age_seconds=60,
    )
    with workspace_db() as session:
        result = run_worker_iteration(
            session,
            FakeGuacamoleProvider(),
            settings=settings,
            now=now,
            proxmox_provider=provider,
        )
        assert result is None

    assert provider.timeout_seconds
    assert provider.timeout_seconds[0] is not None
    assert provider.timeout_seconds[0] <= settings.proxmox_refresh_budget_seconds


def test_expired_lease_rejects_new_launch_before_worker_runs(workspace_db) -> None:
    """The expected-end fence is enforced synchronously at the launch seam."""

    from app.guacamole import FakeGuacamoleProvider
    from app.guacamole.service import launch_lease

    operator, _admin, environment, _instance, _ = _seed(workspace_db)
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=session.scalar(select(WorkspaceInstance.id)),
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.DISCONNECTED,
            started_at=utcnow() - timedelta(hours=2),
            expected_end_at=utcnow() - timedelta(seconds=1),
        )
        session.add(lease)
        session.commit()
        lease_id = lease.id

    with workspace_db() as session:
        with pytest.raises(AppError) as error:
            launch_lease(
                session,
                lease_id=lease_id,
                user_id=operator.id,
                idempotency_key="expired-launch",
                provider=FakeGuacamoleProvider(),
            )
        assert error.value.code == "LEASE_EXPIRED"


def test_user_release_after_deadline_keeps_expiry_terminal_reason(workspace_db) -> None:
    """A request racing the worker cannot relabel an already-due lease."""

    operator, _admin, environment, instance, _ = _seed(workspace_db)
    now = utcnow()
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.LEASED,
            started_at=now - timedelta(hours=2),
            expected_end_at=now - timedelta(seconds=1),
        )
        session.add(lease)
        session.flush()
        session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=lease.id))
        instance.status = WorkspaceInstanceStatus.LEASED
        session.commit()
        lease_id = lease.id

    with workspace_db() as session:
        completed = workspace_service.release_lease(
            session,
            lease_id=lease_id,
            user_id=operator.id,
        )
        assert completed.status == WorkspaceLeaseStatus.EXPIRED

    with workspace_db() as session:
        lease = session.get(WorkspaceLease, lease_id)
        assert lease is not None and lease.status == WorkspaceLeaseStatus.EXPIRED
        assert lease.release_reason == "lease_expired"
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.object_id == lease_id,
                AuditLog.action == "LEASE_EXPIRED",
            )
        )
        assert audit is not None


def test_pool_release_auto_marks_member_ready_when_all_reuse_gates_pass(workspace_db) -> None:
    """A clean pool release no longer requires a manual reuse confirmation."""

    operator, _admin, environment, instance, _ = _seed(workspace_db, pooled=True)
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.DISCONNECTED,
            started_at=utcnow() - timedelta(minutes=20),
            expected_end_at=utcnow() + timedelta(hours=1),
        )
        session.add(lease)
        session.flush()
        session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=lease.id))
        instance.status = WorkspaceInstanceStatus.DISCONNECTED
        session.commit()
        lease_id = lease.id

    with workspace_db() as session:
        released = workspace_service.release_lease(
            session,
            lease_id=lease_id,
            user_id=operator.id,
        )
        assert released.status == WorkspaceLeaseStatus.RELEASED

    from app.guacamole import FakeGuacamoleProvider
    from app.tasks.guacamole_revoke import run_revoke_once

    with workspace_db() as session:
        run_revoke_once(
            session,
            FakeGuacamoleProvider(),
            settings=Settings(database_url="sqlite:///ignored"),
        )

    with workspace_db() as session:
        completed = session.get(WorkspaceLease, lease_id)
        member = session.get(WorkspaceInstance, instance.id)
        assert completed is not None and completed.status == WorkspaceLeaseStatus.RELEASED
        assert member is not None
        assert member.reuse_status.value == "READY"
        assert member.status == WorkspaceInstanceStatus.AVAILABLE


def test_pool_release_with_binding_drift_requires_cleanup(workspace_db) -> None:
    """A member changed during release must not be returned to the pool."""

    operator, _admin, environment, instance, _ = _seed(workspace_db, pooled=True)
    now = utcnow()
    with workspace_db() as session:
        pool = session.get(WorkspacePool, instance.pool_id)
        assert pool is not None
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASING,
            started_at=now - timedelta(minutes=20),
            expected_end_at=now + timedelta(hours=1),
            release_reason="user_release",
            release_generation=1,
            release_binding_fingerprint=binding_fingerprint(environment, instance, pool),
        )
        session.add(lease)
        session.flush()
        session.add(
            GuacamoleRevokeOutbox(
                lease_id=lease.id,
                launch_reference="remote-launch:binding-drift",
                reason="LEASE_RELEASED",
                status="SUCCEEDED",
                required_for_release=True,
                release_generation=1,
                next_attempt_at=now,
                delivered_at=now,
            )
        )
        changed = session.get(WorkspaceInstance, instance.id)
        assert changed is not None
        changed.status = WorkspaceInstanceStatus.RELEASING
        changed.proxmox_node = "redacted-node-drifted"
        session.commit()
        lease_id = lease.id

    with workspace_db() as session:
        completed = complete_release(session, lease_id, actor_user_id=operator.id)
        assert completed.status == WorkspaceLeaseStatus.RELEASED

    with workspace_db() as session:
        member = session.get(WorkspaceInstance, instance.id)
        completed = session.get(WorkspaceLease, lease_id)
        assert completed is not None and completed.status == WorkspaceLeaseStatus.RELEASED
        assert member is not None
        assert member.reuse_status.value == "CLEANUP_REQUIRED"


@pytest.mark.parametrize("status", [ProxmoxStatus.RUNNING, ProxmoxStatus.STOPPED])
def test_release_rechecks_stale_proxmox_snapshot_before_reuse(workspace_db, status) -> None:
    operator, _admin, environment, instance, _ = _seed(workspace_db)
    with workspace_db() as session:
        stored = session.get(WorkspaceInstance, instance.id)
        assert stored is not None
        stored.proxmox_last_synced_at = utcnow() - timedelta(hours=1)
        session.commit()

    snapshot = ProxmoxVmSnapshot(
        node=instance.proxmox_node,
        vm_id=instance.proxmox_vm_id,
        name="redacted-release-refresh",
        status=status,
        uptime_seconds=120,
        cpu_usage=0.1,
        memory_used_bytes=1024,
        memory_max_bytes=2048,
        collected_at=utcnow(),
    )
    provider = FakeProxmoxProvider({(instance.proxmox_node, instance.proxmox_vm_id): snapshot})
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.DISCONNECTED,
            started_at=utcnow() - timedelta(minutes=20),
            expected_end_at=utcnow() + timedelta(hours=1),
        )
        session.add(lease)
        session.flush()
        session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=lease.id))
        stored.status = WorkspaceInstanceStatus.DISCONNECTED
        session.commit()
        completed = workspace_service.release_lease(
            session,
            lease_id=lease.id,
            user_id=operator.id,
            proxmox_provider=provider,
        )
        assert completed.status == WorkspaceLeaseStatus.RELEASED
        lease_id = lease.id

    assert provider.calls == [(instance.proxmox_node, instance.proxmox_vm_id)]
    with workspace_db() as session:
        member = session.get(WorkspaceInstance, instance.id)
        completed = session.get(WorkspaceLease, lease_id)
        assert completed is not None and completed.status == WorkspaceLeaseStatus.RELEASED
        assert member is not None
        if status == ProxmoxStatus.RUNNING:
            assert member.reuse_status.value == "READY"
            assert member.status == WorkspaceInstanceStatus.AVAILABLE
        else:
            assert member.reuse_status.value == "CLEANUP_REQUIRED"
            assert member.status == WorkspaceInstanceStatus.MAINTENANCE


@pytest.mark.parametrize("raises", [False, True], ids=["result", "exception"])
def test_release_directory_cleanup_failure_is_fail_closed(workspace_db, raises: bool) -> None:
    operator, _admin, environment, instance, _ = _seed(workspace_db)
    now = utcnow()

    class FailingDirectoryCleaner:
        def cleanup(self, lease_id: uuid.UUID) -> LeaseDirectoryCleanupResult:
            assert lease_id
            if raises:
                raise RuntimeError("synthetic cleanup adapter failure")
            return LeaseDirectoryCleanupResult(
                success=False,
                reason_code="DIRECTORY_CLEANUP_FAILED",
                performed=True,
            )

    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASING,
            started_at=now - timedelta(minutes=20),
            expected_end_at=now + timedelta(hours=1),
            release_reason="lease_expired",
            release_generation=1,
            release_binding_fingerprint=binding_fingerprint(environment, instance, None),
        )
        session.add(lease)
        session.flush()
        session.add(
            GuacamoleRevokeOutbox(
                lease_id=lease.id,
                launch_reference="remote-launch:cleanup-failure",
                reason="LEASE_EXPIRED",
                status="SUCCEEDED",
                required_for_release=True,
                release_generation=1,
                next_attempt_at=now,
                delivered_at=now,
            )
        )
        instance.status = WorkspaceInstanceStatus.RELEASING
        session.commit()
        completed = complete_release(
            session,
            lease.id,
            no_session_established=True,
            without_disconnect_witness=True,
            directory_cleaner=FailingDirectoryCleaner(),
        )
        assert completed.status == WorkspaceLeaseStatus.EXPIRED

    with workspace_db() as session:
        member = session.get(WorkspaceInstance, instance.id)
        assert member is not None
        assert member.reuse_status.value == "CLEANUP_REQUIRED"
        assert member.status == WorkspaceInstanceStatus.MAINTENANCE


def test_noop_directory_cleaner_proves_disabled_without_configured_root() -> None:
    result = NoopLeaseDirectoryCleaner(
        file_transfer_enabled=False,
        directory_name_for_lease=lambda _lease_id: None,
        lease_requires_directory=lambda _lease_id: False,
    ).cleanup(uuid.uuid4())

    assert result.success is True
    assert result.reason_code == DIRECTORY_NOT_REQUIRED
    assert result.performed is False


def test_noop_directory_cleaner_rejects_missing_transfer_root(tmp_path) -> None:
    root = tmp_path / "transfer-root"
    result = NoopLeaseDirectoryCleaner(
        file_transfer_enabled=False,
        directory_root=str(root),
        directory_name_for_lease=lambda _lease_id: "opaque-directory-name-00000001",
        lease_requires_directory=lambda _lease_id: True,
    ).cleanup(uuid.uuid4())

    assert result.success is False
    assert result.reason_code == DIRECTORY_CLEANUP_FAILED
    assert result.performed is False
    assert not root.exists()


def test_noop_directory_cleaner_proves_opaque_path_absent_without_mutating_root(tmp_path) -> None:
    root = tmp_path / "transfer-root"
    root.mkdir()
    result = NoopLeaseDirectoryCleaner(
        file_transfer_enabled=False,
        directory_root=str(root),
        directory_name_for_lease=lambda _lease_id: "opaque-directory-name-00000001",
        lease_requires_directory=lambda _lease_id: True,
    ).cleanup(uuid.uuid4())

    assert result.success is True
    assert result.reason_code == FILE_TRANSFER_DISABLED_NO_DIRECTORY
    assert result.performed is False
    assert not (root / "opaque-directory-name-00000001").exists()


def test_noop_directory_cleaner_rejects_existing_exact_lease_directory(tmp_path) -> None:
    lease_id = uuid.uuid4()
    directory_name = "opaque-directory-name-00000001"
    lease_directory = tmp_path / directory_name
    lease_directory.mkdir()

    result = NoopLeaseDirectoryCleaner(
        file_transfer_enabled=False,
        directory_root=str(tmp_path),
        directory_name_for_lease=lambda _lease_id: directory_name,
        lease_requires_directory=lambda _lease_id: True,
    ).cleanup(lease_id)

    assert result.success is False
    assert result.reason_code == DIRECTORY_CLEANUP_FAILED
    assert result.performed is False
    assert lease_directory.is_dir()


def test_noop_directory_cleaner_never_derives_path_from_lease_uuid(tmp_path) -> None:
    result = NoopLeaseDirectoryCleaner(
        file_transfer_enabled=False,
        directory_root=str(tmp_path),
    ).cleanup(uuid.uuid4())

    assert result.success is False
    assert result.reason_code == DIRECTORY_CLEANUP_FAILED


def test_noop_directory_cleaner_rejects_enabled_transfer_without_real_cleaner() -> None:
    result = NoopLeaseDirectoryCleaner(file_transfer_enabled=True).cleanup(uuid.uuid4())

    assert result.success is False
    assert result.reason_code == DIRECTORY_CLEANUP_FAILED
    assert result.performed is False


def test_release_default_directory_gate_is_fail_closed_when_transfer_enabled(
    workspace_db, monkeypatch, tmp_path
) -> None:
    import app.workspaces.reuse as reuse_module

    operator, _admin, environment, instance, _ = _seed(workspace_db)
    monkeypatch.setattr(
        reuse_module,
        "get_settings",
        lambda: Settings(
            database_url="sqlite:///ignored",
            file_transfer_enabled=True,
            file_transfer_directory_root=str(tmp_path),
        ),
    )
    now = utcnow()
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASING,
            started_at=now - timedelta(minutes=20),
            expected_end_at=now + timedelta(hours=1),
            release_reason="lease_expired",
            release_generation=1,
            release_binding_fingerprint=binding_fingerprint(environment, instance, None),
            file_upload_enabled=True,
            transfer_directory_name=None,
        )
        session.add(lease)
        session.flush()
        session.add(
            GuacamoleRevokeOutbox(
                lease_id=lease.id,
                launch_reference="remote-launch:transfer-enabled-no-cleaner",
                reason="LEASE_EXPIRED",
                status="SUCCEEDED",
                required_for_release=True,
                release_generation=1,
                next_attempt_at=now,
                delivered_at=now,
            )
        )
        instance.status = WorkspaceInstanceStatus.RELEASING
        session.commit()

        completed = complete_release(
            session,
            lease.id,
            no_session_established=True,
            without_disconnect_witness=True,
        )
        assert completed.status == WorkspaceLeaseStatus.EXPIRED

    with workspace_db() as session:
        member = session.get(WorkspaceInstance, instance.id)
        assert member is not None
        assert member.reuse_status.value == "CLEANUP_REQUIRED"
        assert member.status == WorkspaceInstanceStatus.MAINTENANCE


def test_releasing_finalize_uses_stable_bounded_batches(workspace_db) -> None:
    from app.tasks import guacamole_revoke as revoke_worker

    operator, _admin, environment, instance, _ = _seed(workspace_db)
    now = utcnow()
    lease_ids: list[uuid.UUID] = []
    with workspace_db() as session:
        for offset in range(2):
            lease = WorkspaceLease(
                workspace_instance_id=instance.id,
                remote_environment_id=environment.id,
                user_id=operator.id,
                status=WorkspaceLeaseStatus.RELEASING,
                started_at=now - timedelta(hours=2),
                expected_end_at=now - timedelta(hours=1),
                last_activity_at=now - timedelta(minutes=5 + offset),
                release_reason="admin_force_release",
                force_release_requested=True,
                release_generation=1,
                release_binding_fingerprint=binding_fingerprint(environment, instance, None),
            )
            session.add(lease)
            session.flush()
            session.add(
                GuacamoleRevokeOutbox(
                    lease_id=lease.id,
                    launch_reference=f"remote-launch:batch-{uuid.uuid4()}",
                    reason="FORCE_RELEASED",
                    status="SUCCEEDED",
                    attempts=1,
                    next_attempt_at=now,
                    delivered_at=now,
                    required_for_release=True,
                    release_generation=1,
                )
            )
            lease_ids.append(lease.id)
        instance.status = WorkspaceInstanceStatus.RELEASING
        session.commit()

    batch_settings = Settings(
        database_url="sqlite:///ignored",
        workspace_release_finalize_batch_size=1,
    )
    with workspace_db() as session:
        assert (
            revoke_worker._finalize_releasing_leases(session, now=now, settings=batch_settings) == 1
        )
    with workspace_db() as session:
        assert (
            revoke_worker._finalize_releasing_leases(session, now=now, settings=batch_settings) == 1
        )
    with workspace_db() as session:
        assert (
            revoke_worker._finalize_releasing_leases(session, now=now, settings=batch_settings) == 0
        )
        assert all(
            session.get(WorkspaceLease, lease_id).status == WorkspaceLeaseStatus.FORCE_RELEASED
            for lease_id in lease_ids
        )


def test_expiry_keeps_releasing_with_active_session_fail_closed(workspace_db, caplog) -> None:
    from app.workspaces.service import _current_binding_fingerprint

    operator, _admin, environment, instance, _ = _seed(workspace_db)
    now = utcnow()
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.RELEASING,
            started_at=now - timedelta(hours=6),
            expected_end_at=now - timedelta(hours=1),
            last_activity_at=now - timedelta(minutes=5),
            release_reason="admin_force_release",
            force_release_requested=True,
            release_generation=1,
        )
        session.add(lease)
        session.flush()
        fingerprint = _current_binding_fingerprint(session, lease=lease)
        lease.release_binding_fingerprint = fingerprint
        original_version = lease.version
        launch_reference = "remote-launch:expiry-active-v1"
        session.add(
            GuacamoleRevokeOutbox(
                lease_id=lease.id,
                launch_reference=launch_reference,
                reason="FORCE_RELEASED",
                status="SUCCEEDED",
                attempts=1,
                next_attempt_at=now,
                required_for_release=True,
                release_generation=1,
            )
        )
        session.add(
            RemoteSession(
                lease_id=lease.id,
                guacamole_session_id=f"session-{uuid.uuid4()}",
                connect_event_id=uuid.uuid4(),
                connection_id=instance.guacamole_connection_id,
                launch_reference=launch_reference,
                ticket_digest="a" * 64,
                browser_session_digest="b" * 64,
                release_generation=1,
                release_binding_fingerprint=fingerprint,
            )
        )
        session.get(WorkspaceInstance, instance.id).status = WorkspaceInstanceStatus.RELEASING
        session.commit()
        lease_id = lease.id

    with workspace_db() as session:
        with caplog.at_level("INFO", logger="app.workspaces.service"):
            assert expire_due_leases(session, now=now) == 0
        lease = session.get(WorkspaceLease, lease_id)
        assert lease is not None and lease.status == WorkspaceLeaseStatus.RELEASING
        assert lease.release_generation == 1 and lease.release_binding_fingerprint == fingerprint
        assert lease.version == original_version
        assert (
            session.get(WorkspaceInstance, instance.id).status == WorkspaceInstanceStatus.RELEASING
        )
        witness = session.scalar(select(RemoteSession).where(RemoteSession.lease_id == lease_id))
        assert witness.disconnected_at is None
        assert (
            witness.release_generation == 1 and witness.release_binding_fingerprint == fingerprint
        )
        assert session.get(WorkspaceLeaseSlot, instance.id) is None
        messages = [record.getMessage() for record in caplog.records]
        assert any(
            "transitioned=0" in message and "blocked_releasing=1" in message for message in messages
        )


def test_release_with_active_session_waits_in_releasing(workspace_db) -> None:
    operator, admin, environment, instance, _ = _seed(workspace_db)
    with _client(workspace_db, user=operator, admin=admin) as client:
        acquired = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={
                "idempotency_key": "active-release-acquire-1",
                "reason": "synthetic active session release",
            },
        )
        lease_id = acquired.json()["id"]
    with workspace_db() as session:
        lease = session.get(WorkspaceLease, uuid.UUID(lease_id))
        assert lease is not None
        lease.status = WorkspaceLeaseStatus.IN_USE
        instance = session.get(WorkspaceInstance, instance.id)
        assert instance is not None
        instance.status = WorkspaceInstanceStatus.IN_USE
        session.add(
            RemoteSession(
                lease_id=lease.id,
                guacamole_session_id="synthetic-active-session",
                connect_event_id=uuid.uuid4(),
                connection_id=instance.guacamole_connection_id,
                launch_reference="remote-launch:active-release-worker-witness",
                ticket_digest="a" * 64,
                browser_session_digest="b" * 64,
            )
        )
        session.commit()
    with _client(workspace_db, user=operator, admin=admin) as client:
        cannot_maintain_active = client.patch(
            f"/api/v1/workspace-instances/{instance.id}", json={"status": "OFFLINE"}
        )
        assert cannot_maintain_active.status_code == 409
        assert cannot_maintain_active.json()["error"]["code"] == "WORKSPACE_IN_USE"
        releasing = client.post(
            f"/api/v1/leases/{lease_id}/force-release",
            json={"reason": "脱敏强制释放验证", "confirmed": True},
        )
        assert releasing.status_code == 200
        assert releasing.json()["status"] == "RELEASING"
    with workspace_db() as session:
        releasing_lease = session.get(WorkspaceLease, uuid.UUID(lease_id))
        assert releasing_lease is not None and releasing_lease.release_generation is not None
        session.add(
            GuacamoleRevokeOutbox(
                lease_id=releasing_lease.id,
                launch_reference="remote-launch:active-release-worker-witness",
                reason="FORCE_RELEASED",
                status="SUCCEEDED",
                required_for_release=True,
                release_generation=releasing_lease.release_generation,
                next_attempt_at=utcnow(),
                delivered_at=utcnow(),
            )
        )
        session.commit()
    with _client(workspace_db, user=operator, admin=admin) as client:
        blocked = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={
                "idempotency_key": "active-release-competing-1",
                "reason": "synthetic competing request",
            },
        )
        assert blocked.status_code == 409
        assert blocked.json()["error"]["code"] == "WORKSPACE_BUSY"
    with workspace_db() as session:
        active_session = session.scalar(select(RemoteSession))
        assert active_session is not None
        active_session.disconnected_at = utcnow()
        completed = complete_release(session, uuid.UUID(lease_id), actor_user_id=admin.id)
        assert completed.status == WorkspaceLeaseStatus.FORCE_RELEASED
        assert session.get(WorkspaceLeaseSlot, instance.id) is None
    with _client(workspace_db, user=operator, admin=admin) as client:
        acquired_again = client.post(
            f"/api/v1/remote-environments/{environment.id}/leases",
            json={
                "idempotency_key": "active-release-after-1",
                "reason": "synthetic after cleanup",
            },
        )
        assert acquired_again.status_code == 201


def test_expiry_fences_in_use_lease_and_queues_current_generation_revoke(workspace_db) -> None:
    """An expired active lease must enter the existing controlled release path."""

    operator, _admin, environment, instance, _ = _seed(workspace_db)
    now = utcnow()
    with workspace_db() as session:
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.IN_USE,
            started_at=now - timedelta(hours=5),
            expected_end_at=now - timedelta(minutes=1),
            last_activity_at=now - timedelta(minutes=1),
        )
        session.add(lease)
        session.flush()
        session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=lease.id))
        session.add(
            GuacamoleLaunchIntent(
                lease_id=lease.id,
                idempotency_key_hash="expired-in-use-key",
                request_fingerprint="expired-in-use-fingerprint",
                connection_id=instance.guacamole_connection_id,
                launch_reference="remote-launch:expired-in-use",
                status=GuacamoleLaunchIntentStatus.CONNECTED,
                expires_at=now + timedelta(minutes=5),
            )
        )
        session.add(
            RemoteSession(
                lease_id=lease.id,
                guacamole_session_id="expired-in-use-session",
                connect_event_id=uuid.uuid4(),
                connection_id=instance.guacamole_connection_id,
                launch_reference="remote-launch:expired-in-use",
                ticket_digest="a" * 64,
                browser_session_digest="b" * 64,
            )
        )
        instance.status = WorkspaceInstanceStatus.IN_USE
        session.commit()
        lease_id = lease.id

    with workspace_db() as session:
        assert expire_due_leases(session, now=now) == 1

    with workspace_db() as session:
        lease = session.get(WorkspaceLease, lease_id)
        assert lease is not None
        assert lease.status == WorkspaceLeaseStatus.RELEASING
        assert lease.release_generation == lease.version
        assert lease.release_reason == "lease_expired"
        rows = session.scalars(
            select(GuacamoleRevokeOutbox).where(
                GuacamoleRevokeOutbox.lease_id == lease_id,
                GuacamoleRevokeOutbox.release_generation == lease.release_generation,
            )
        ).all()
        assert len(rows) == 1
        assert rows[0].required_for_release is True
        assert rows[0].reason == "LEASE_EXPIRED"
