from __future__ import annotations

import json
import ssl
import uuid
from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.api.auth import get_current_user, require_admin
from app.api.dependencies import get_db
from app.api.errors import AppError
from app.api.workspaces import get_proxmox_provider
from app.core.config import Settings
from app.db.base import Base
from app.db.models import (
    AuditLog,
    EnvironmentType,
    Hospital,
    ProxmoxStatus,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    User,
    UserRole,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
)
from app.main import create_app
from app.proxmox.provider import (
    FakeProxmoxProvider,
    HttpProxmoxProvider,
    ProxmoxFailureReason,
    ProxmoxProviderError,
    ProxmoxVmSnapshot,
)
from app.proxmox.service import refresh_workspace_instance
from app.workspaces.service import acquire_lease


@pytest.fixture
def proxmox_db(tmp_path) -> Generator[sessionmaker[Session], None, None]:
    engine = create_engine(f"sqlite:///{(tmp_path / 'proxmox.db').as_posix()}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def _seed(factory: sessionmaker[Session]) -> tuple[User, User, WorkspaceInstance]:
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
        session.add_all([operator, admin, hospital])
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
            proxmox_node="redacted-node",
            proxmox_vm_id=100,
            vm_name="redacted-workspace",
            status=WorkspaceInstanceStatus.AVAILABLE,
        )
        session.add(instance)
        session.commit()
        return operator, admin, instance


_SNAPSHOT_COLLECTED_AT = datetime.now(timezone.utc).replace(tzinfo=None)


def _snapshot(*, status: ProxmoxStatus = ProxmoxStatus.RUNNING) -> ProxmoxVmSnapshot:
    return ProxmoxVmSnapshot(
        node="redacted-node",
        vm_id=100,
        name="redacted-pve-name",
        status=status,
        uptime_seconds=120,
        cpu_usage=0.25,
        memory_used_bytes=1024,
        memory_max_bytes=2048,
        collected_at=_SNAPSHOT_COLLECTED_AT,
    )


def test_fake_refresh_keeps_business_status_and_records_snapshot(proxmox_db) -> None:
    operator, admin, instance = _seed(proxmox_db)
    provider = FakeProxmoxProvider({("redacted-node", 100): _snapshot()})
    with proxmox_db() as session:
        refreshed = refresh_workspace_instance(
            session,
            instance_id=instance.id,
            actor_user_id=admin.id,
            provider=provider,
        )
        assert refreshed.proxmox_status == ProxmoxStatus.RUNNING
        assert refreshed.proxmox_last_synced_at == refreshed.observation_started_at
        assert refreshed.status == WorkspaceInstanceStatus.AVAILABLE
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.object_id == instance.id,
                AuditLog.action == "PROXMOX_STATUS_REFRESHED",
            )
        )
        assert audit is not None
        assert "redacted-pve-name" not in str(audit.change_summary)
        assert "Authorization" not in str(audit.change_summary)
    del operator


def test_failure_keeps_last_successful_snapshot_and_audits_reason(proxmox_db) -> None:
    _operator, admin, instance = _seed(proxmox_db)
    successful = FakeProxmoxProvider({("redacted-node", 100): _snapshot()})
    with proxmox_db() as session:
        refreshed = refresh_workspace_instance(
            session,
            instance_id=instance.id,
            actor_user_id=admin.id,
            provider=successful,
        )
        expected_synced_at = refreshed.proxmox_last_synced_at
    failed = FakeProxmoxProvider(failures={("redacted-node", 100): ProxmoxFailureReason.TIMEOUT})
    with proxmox_db() as session:
        with pytest.raises(AppError) as error:
            refresh_workspace_instance(
                session,
                instance_id=instance.id,
                actor_user_id=admin.id,
                provider=failed,
            )
        assert error.value.code == "PROXMOX_UNAVAILABLE"
        loaded = session.get(WorkspaceInstance, instance.id)
        assert loaded is not None
        assert loaded.proxmox_status == ProxmoxStatus.RUNNING
        assert loaded.proxmox_last_synced_at == expected_synced_at
        assert loaded.proxmox_last_error_code == "timeout"
        assert loaded.proxmox_last_error_at is not None
        assert loaded.status == WorkspaceInstanceStatus.AVAILABLE
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.object_id == instance.id,
                AuditLog.action == "PROXMOX_STATUS_REFRESH_FAILED",
            )
        )
        assert audit is not None
        assert audit.change_summary is not None
        assert audit.change_summary["trigger"] == "ADMIN"
        assert audit.change_summary["result"] == "FAILURE"
        assert audit.change_summary["reason"] == "timeout"


def test_refresh_never_releases_an_active_lease(proxmox_db) -> None:
    operator, admin, instance = _seed(proxmox_db)
    with proxmox_db() as session:
        environment = session.scalar(select(RemoteEnvironment))
        assert environment is not None
        loaded_instance = session.get(WorkspaceInstance, instance.id)
        assert loaded_instance is not None
        lease = WorkspaceLease(
            workspace_instance_id=loaded_instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.IN_USE,
            started_at=datetime(2026, 8, 1, 0, 0, 0),
            expected_end_at=datetime(2026, 8, 1, 4, 0, 0),
        )
        loaded_instance.status = WorkspaceInstanceStatus.IN_USE
        session.add(lease)
        session.commit()
    provider = FakeProxmoxProvider({("redacted-node", 100): _snapshot()})
    with proxmox_db() as session:
        refreshed = refresh_workspace_instance(
            session,
            instance_id=instance.id,
            actor_user_id=admin.id,
            provider=provider,
        )
        assert refreshed.status == WorkspaceInstanceStatus.IN_USE
        assert (
            session.scalar(select(WorkspaceLease).where(WorkspaceLease.id == lease.id)) is not None
        )


def test_failed_refresh_preserves_active_lease_slot_and_business_state(proxmox_db) -> None:
    operator, admin, instance = _seed(proxmox_db)
    with proxmox_db() as session:
        environment = session.scalar(select(RemoteEnvironment))
        assert environment is not None
        loaded_instance = session.get(WorkspaceInstance, instance.id)
        assert loaded_instance is not None
        lease = WorkspaceLease(
            workspace_instance_id=loaded_instance.id,
            remote_environment_id=environment.id,
            user_id=operator.id,
            status=WorkspaceLeaseStatus.IN_USE,
            started_at=datetime(2026, 8, 1, 0, 0, 0),
            expected_end_at=datetime(2026, 8, 1, 4, 0, 0),
        )
        loaded_instance.status = WorkspaceInstanceStatus.IN_USE
        session.add(lease)
        session.flush()
        session.add(WorkspaceLeaseSlot(workspace_instance_id=loaded_instance.id, lease_id=lease.id))
        session.commit()

    failed = FakeProxmoxProvider(failures={("redacted-node", 100): ProxmoxFailureReason.TIMEOUT})
    with proxmox_db() as session:
        with pytest.raises(AppError) as error:
            refresh_workspace_instance(
                session,
                instance_id=instance.id,
                actor_user_id=admin.id,
                provider=failed,
            )
        assert error.value.code == "PROXMOX_UNAVAILABLE"
        loaded_instance = session.get(WorkspaceInstance, instance.id)
        assert loaded_instance is not None
        assert loaded_instance.status == WorkspaceInstanceStatus.IN_USE
        loaded_lease = session.get(WorkspaceLease, lease.id)
        assert loaded_lease is not None
        assert loaded_lease.status == WorkspaceLeaseStatus.IN_USE
        slot = session.scalar(
            select(WorkspaceLeaseSlot).where(
                WorkspaceLeaseSlot.workspace_instance_id == instance.id
            )
        )
        assert slot is not None
        assert slot.lease_id == lease.id


class _Response:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def read(self) -> bytes:
        return self.body


def _system_ca_bundle(tmp_path: Path) -> Path:
    source = ssl.get_default_verify_paths().cafile
    if source is None or not Path(source).is_file():
        pytest.skip("test runtime does not expose a CA bundle file")
    target = tmp_path / "synthetic-ca-bundle.pem"
    target.write_bytes(Path(source).read_bytes())
    return target


def test_http_provider_uses_configured_ca_for_https_get_and_normalizes_payload(
    tmp_path, monkeypatch
) -> None:
    calls: list[object] = []
    ca_file = _system_ca_bundle(tmp_path)
    configured_cafiles: list[str | None] = []

    from app.proxmox import provider as provider_module

    original_create_context = provider_module.ssl.create_default_context

    def recording_create_context(*args, **kwargs):
        configured_cafiles.append(kwargs.get("cafile"))
        return original_create_context(*args, **kwargs)

    monkeypatch.setattr(provider_module.ssl, "create_default_context", recording_create_context)

    def opener(request, *, timeout, context):
        calls.append((request, timeout, context))
        return _Response(
            json.dumps(
                {
                    "data": {
                        "name": "synthetic-vm",
                        "status": "running",
                        "uptime": 3,
                        "cpu": 0.1,
                        "mem": 10,
                        "maxmem": 20,
                    }
                }
            ).encode()
        )

    settings = Settings(
        database_url=SecretStr("sqlite:///ignored"),
        proxmox_api_base_url="https://pve.invalid/api2/json",
        proxmox_api_token=SecretStr("synthetic-secret"),
        proxmox_ca_cert_file=str(ca_file),
    )
    snapshot = HttpProxmoxProvider(settings, opener=opener).get_vm_status(
        node="redacted node", vm_id=100
    )
    request, timeout, context = calls[0]
    assert request.get_method() == "GET"
    assert request.full_url == (
        "https://pve.invalid/api2/json/nodes/redacted%20node/qemu/100/status/current"
    )
    assert request.get_header("Authorization") == "PVEAPIToken=synthetic-secret"
    assert timeout == 5.0
    assert configured_cafiles == [str(ca_file)]
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True
    assert snapshot.status == ProxmoxStatus.RUNNING


def test_proxmox_call_and_refresh_budgets_are_hard_bounded(tmp_path) -> None:
    with pytest.raises(ValidationError):
        Settings(
            database_url=SecretStr("sqlite:///ignored"),
            proxmox_timeout_seconds=10.1,
        )
    with pytest.raises(ValidationError):
        Settings(
            database_url=SecretStr("sqlite:///ignored"),
            proxmox_refresh_budget_seconds=20.1,
        )

    ca_file = _system_ca_bundle(tmp_path)

    def opener(_request, *, timeout, context):
        del context
        if timeout > 10:
            raise AssertionError("provider call exceeded the fixed 10 second timeout")
        return _Response(
            json.dumps(
                {
                    "data": {
                        "name": "synthetic-vm",
                        "status": "running",
                    }
                }
            ).encode()
        )

    settings = Settings(
        database_url=SecretStr("sqlite:///ignored"),
        proxmox_api_base_url="https://pve.invalid/api2/json",
        proxmox_api_token=SecretStr("synthetic-secret"),
        proxmox_ca_cert_file=str(ca_file),
        proxmox_timeout_seconds=10,
        proxmox_refresh_budget_seconds=20,
    )
    provider = HttpProxmoxProvider(settings, opener=opener)
    assert provider.get_vm_status(node="node", vm_id=1, timeout_seconds=2.5).status == (
        ProxmoxStatus.RUNNING
    )
    assert provider.get_vm_status(node="node", vm_id=1, timeout_seconds=50).status == (
        ProxmoxStatus.RUNNING
    )


def test_http_provider_rejects_non_https_and_malformed_payload(tmp_path) -> None:
    with pytest.raises(ValidationError, match="api2/json"):
        Settings(
            database_url=SecretStr("sqlite:///ignored"),
            proxmox_api_base_url="http://pve.invalid/api2/json",
            proxmox_api_token=SecretStr("synthetic-secret"),
        )

    settings = Settings(
        database_url=SecretStr("sqlite:///ignored"),
        proxmox_api_base_url="https://pve.invalid/api2/json",
        proxmox_api_token=SecretStr("synthetic-secret"),
        proxmox_ca_cert_file=str(_system_ca_bundle(tmp_path)),
    )
    provider = HttpProxmoxProvider(settings, opener=lambda *args, **kwargs: _Response(b"{}"))
    with pytest.raises(ProxmoxProviderError) as error:
        provider.get_vm_status(node="node", vm_id=1)
    assert error.value.reason == ProxmoxFailureReason.MALFORMED_RESPONSE


def test_unconfigured_proxmox_does_not_require_a_ca_file() -> None:
    settings = Settings(database_url=SecretStr("sqlite:///ignored"))
    provider = HttpProxmoxProvider(
        settings,
        opener=lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("unconfigured provider must not open a network request")
        ),
    )
    with pytest.raises(ProxmoxProviderError) as error:
        provider.get_vm_status(node="node", vm_id=1)
    assert error.value.reason == ProxmoxFailureReason.NOT_CONFIGURED


@pytest.mark.parametrize("ca_value", [None, "missing-ca.pem"])
def test_http_provider_fails_closed_when_ca_is_missing(tmp_path, ca_value) -> None:
    settings = Settings(
        database_url=SecretStr("sqlite:///ignored"),
        proxmox_api_base_url="https://pve.invalid/api2/json",
        proxmox_api_token=SecretStr("synthetic-secret"),
        proxmox_ca_cert_file=None if ca_value is None else str(tmp_path / ca_value),
    )
    opener_called = False

    def opener(*args, **kwargs):
        nonlocal opener_called
        opener_called = True
        raise AssertionError("the provider must fail before opening a network request")

    with pytest.raises(ProxmoxProviderError) as error:
        HttpProxmoxProvider(settings, opener=opener).get_vm_status(node="node", vm_id=1)
    assert error.value.reason == ProxmoxFailureReason.NOT_CONFIGURED
    assert opener_called is False


def test_http_provider_fails_closed_when_ca_path_is_not_a_readable_file(tmp_path) -> None:
    ca_directory = tmp_path / "ca-directory"
    ca_directory.mkdir()
    settings = Settings(
        database_url=SecretStr("sqlite:///ignored"),
        proxmox_api_base_url="https://pve.invalid/api2/json",
        proxmox_api_token=SecretStr("synthetic-secret"),
        proxmox_ca_cert_file=str(ca_directory),
    )

    with pytest.raises(ProxmoxProviderError) as error:
        HttpProxmoxProvider(settings, opener=lambda *args, **kwargs: None).get_vm_status(
            node="node", vm_id=1
        )
    assert error.value.reason == ProxmoxFailureReason.NOT_CONFIGURED


def test_http_provider_fails_closed_when_ca_file_is_invalid(tmp_path) -> None:
    invalid_ca = tmp_path / "invalid-ca.pem"
    invalid_ca.write_text("not-a-certificate", encoding="ascii")
    settings = Settings(
        database_url=SecretStr("sqlite:///ignored"),
        proxmox_api_base_url="https://pve.invalid/api2/json",
        proxmox_api_token=SecretStr("synthetic-secret"),
        proxmox_ca_cert_file=str(invalid_ca),
    )

    with pytest.raises(ProxmoxProviderError) as error:
        HttpProxmoxProvider(settings, opener=lambda *args, **kwargs: None).get_vm_status(
            node="node", vm_id=1
        )
    assert error.value.reason == ProxmoxFailureReason.TLS_ERROR


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (
            HTTPError("https://pve.invalid", 401, "unauthorized", {}, None),
            ProxmoxFailureReason.UNAUTHORIZED,
        ),
        (TimeoutError("synthetic timeout"), ProxmoxFailureReason.TIMEOUT),
        (URLError(OSError("synthetic offline")), ProxmoxFailureReason.PROVIDER_UNAVAILABLE),
    ],
    ids=["401", "timeout", "offline"],
)
def test_http_provider_maps_pve_runtime_failures(tmp_path, failure, expected) -> None:
    settings = Settings(
        database_url=SecretStr("sqlite:///ignored"),
        proxmox_api_base_url="https://pve.invalid/api2/json",
        proxmox_api_token=SecretStr("synthetic-secret"),
        proxmox_ca_cert_file=str(_system_ca_bundle(tmp_path)),
    )

    def opener(*_args, **_kwargs):
        raise failure

    with pytest.raises(ProxmoxProviderError) as error:
        HttpProxmoxProvider(settings, opener=opener).get_vm_status(node="node", vm_id=1)
    assert error.value.reason == expected


def test_http_provider_requires_token_when_pve_url_is_configured(tmp_path) -> None:
    settings = Settings(
        database_url=SecretStr("sqlite:///ignored"),
        proxmox_api_base_url="https://pve.invalid/api2/json",
        proxmox_api_token=None,
        proxmox_ca_cert_file=str(_system_ca_bundle(tmp_path)),
    )
    opener_called = False

    def opener(*_args, **_kwargs):
        nonlocal opener_called
        opener_called = True
        raise AssertionError("the provider must fail before opening without a token")

    with pytest.raises(ProxmoxProviderError) as error:
        HttpProxmoxProvider(settings, opener=opener).get_vm_status(node="node", vm_id=1)
    assert error.value.reason == ProxmoxFailureReason.NOT_CONFIGURED
    assert opener_called is False


def test_fake_provider_covers_unknown_and_stable_failure_categories() -> None:
    unknown = _snapshot(status=ProxmoxStatus.UNKNOWN)
    provider = FakeProxmoxProvider(
        {("redacted-node", 100): unknown},
        failures={
            ("timeout-node", 1): ProxmoxFailureReason.TIMEOUT,
            ("tls-node", 2): ProxmoxFailureReason.TLS_ERROR,
        },
    )
    assert provider.get_vm_status(node="redacted-node", vm_id=100).status == ProxmoxStatus.UNKNOWN
    with pytest.raises(ProxmoxProviderError) as timeout:
        provider.get_vm_status(node="timeout-node", vm_id=1)
    assert timeout.value.reason == ProxmoxFailureReason.TIMEOUT
    with pytest.raises(ProxmoxProviderError) as tls:
        provider.get_vm_status(node="tls-node", vm_id=2)
    assert tls.value.reason == ProxmoxFailureReason.TLS_ERROR


@pytest.mark.parametrize(
    ("status", "synced_at"),
    [
        (None, None),
        (ProxmoxStatus.STOPPED, datetime.now(timezone.utc).replace(tzinfo=None)),
        (ProxmoxStatus.UNKNOWN, datetime.now(timezone.utc).replace(tzinfo=None)),
        (
            ProxmoxStatus.RUNNING,
            datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=1),
        ),
    ],
    ids=["no-snapshot", "stopped", "unknown", "stale"],
)
def test_acquisition_fails_closed_for_unsafe_proxmox_snapshot(
    proxmox_db, status: ProxmoxStatus | None, synced_at: datetime | None
) -> None:
    operator, _admin, instance = _seed(proxmox_db)
    with proxmox_db() as session:
        environment = session.scalar(select(RemoteEnvironment))
        assert environment is not None
        loaded = session.get(WorkspaceInstance, instance.id)
        assert loaded is not None
        loaded.proxmox_status = status
        loaded.proxmox_last_synced_at = synced_at
        session.commit()
        environment_id = environment.id

    with proxmox_db() as session:
        with pytest.raises(AppError) as error:
            acquire_lease(
                session,
                environment_id=environment_id,
                user_id=operator.id,
                reason="synthetic unsafe snapshot",
                duration_minutes=30,
                idempotency_key=f"unsafe-{uuid.uuid4().hex}",
            )
        assert error.value.code == "VM_EXTERNAL_STATUS_UNSAFE"
        assert (
            session.scalar(
                select(WorkspaceLease).where(WorkspaceLease.workspace_instance_id == instance.id)
            )
            is None
        )
        loaded = session.get(WorkspaceInstance, instance.id)
        assert loaded is not None
        assert loaded.status == WorkspaceInstanceStatus.AVAILABLE
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "LEASE_ACQUIRE_FAILED",
                AuditLog.object_id == environment_id,
            )
        )
        assert audit is not None
        assert audit.change_summary == {"error_code": "VM_EXTERNAL_STATUS_UNSAFE"}


def test_refresh_failure_after_running_snapshot_blocks_new_acquisition(proxmox_db) -> None:
    operator, admin, instance = _seed(proxmox_db)
    with proxmox_db() as session:
        environment = session.scalar(select(RemoteEnvironment))
        assert environment is not None
        environment_id = environment.id
        refresh_workspace_instance(
            session,
            instance_id=instance.id,
            actor_user_id=admin.id,
            provider=FakeProxmoxProvider({("redacted-node", 100): _snapshot()}),
        )
    with proxmox_db() as session:
        with pytest.raises(AppError) as error:
            refresh_workspace_instance(
                session,
                instance_id=instance.id,
                actor_user_id=admin.id,
                provider=FakeProxmoxProvider(
                    failures={("redacted-node", 100): ProxmoxFailureReason.TIMEOUT}
                ),
            )
        assert error.value.code == "PROXMOX_UNAVAILABLE"
    with proxmox_db() as session:
        with pytest.raises(AppError) as error:
            acquire_lease(
                session,
                environment_id=environment_id,
                user_id=operator.id,
                reason="synthetic refresh failure",
                duration_minutes=30,
                idempotency_key=f"refresh-failure-{uuid.uuid4().hex}",
            )
        assert error.value.code == "VM_EXTERNAL_STATUS_UNSAFE"
        assert (
            session.scalar(
                select(WorkspaceLease).where(WorkspaceLease.workspace_instance_id == instance.id)
            )
            is None
        )


def test_http_provider_has_only_get_read_path() -> None:
    import ast
    import inspect

    from app.proxmox import provider as provider_module

    tree = ast.parse(inspect.getsource(provider_module))
    provider_classes = {"HttpProxmoxProvider", "FakeProxmoxProvider"}
    forbidden_method_names = {"start", "stop", "shutdown", "delete", "clone", "config"}
    for node in tree.body:
        if not isinstance(node, ast.ClassDef) or node.name not in provider_classes:
            continue
        methods = {
            item.name
            for item in node.body
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        assert not methods.intersection(forbidden_method_names)
    request_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "Request"
    ]
    assert request_calls
    assert all(
        any(
            keyword.arg == "method"
            and isinstance(keyword.value, ast.Constant)
            and keyword.value.value == "GET"
            for keyword in call.keywords
        )
        for call in request_calls
    )


def test_admin_refresh_route_and_user_denial(proxmox_db) -> None:
    operator, admin, instance = _seed(proxmox_db)
    provider = FakeProxmoxProvider(
        {("redacted-node", 100): _snapshot(status=ProxmoxStatus.STOPPED)}
    )
    app = create_app()

    def override_db() -> Generator[Session, None, None]:
        with proxmox_db() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_proxmox_provider] = lambda: provider
    app.dependency_overrides[get_current_user] = lambda: operator
    app.dependency_overrides[require_admin] = lambda: admin
    with TestClient(app) as client:
        response = client.post(f"/api/v1/workspace-instances/{instance.id}/proxmox-refresh")
        assert response.status_code == 200
        assert response.json()["proxmox_status"] == "STOPPED"
        assert "synthetic-secret" not in response.text
        assert "https://pve.invalid" not in response.text

    app.dependency_overrides[require_admin] = lambda: (_ for _ in ()).throw(
        AppError("FORBIDDEN", "Administrator permission required", 403)
    )
    with TestClient(app) as client:
        forbidden = client.post(f"/api/v1/workspace-instances/{instance.id}/proxmox-refresh")
        assert forbidden.status_code == 403
