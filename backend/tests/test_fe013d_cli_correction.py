from __future__ import annotations

import sys
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi import Response
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.cli import resource_onboarding_command
from app.api.resource_onboarding import (
    ResourceOnboardingCreateRequest,
    UpdateCredentials,
    create_onboarding_operation,
)
from app.core.config import Settings
from app.db.base import Base
from app.db.models import (
    ResourceOnboardingOperation,
    ResourceOnboardingStatus,
    User,
    UserRole,
    UserStatus,
    WorkspacePool,
)
from app.onboarding_contract import OnboardingMode
from app.proxmox.provider import ProxmoxStatus, ProxmoxVmSnapshot
from app.registration_source import RegistrationSource, selection_marker
from app.workspaces.onboarding import (
    begin_maintenance,
    complete_registration,
    create_operation,
    end_maintenance,
)


@pytest.fixture
def cli_db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        user = User(
            feishu_user_id=f"fe013d-cli-{uuid4().hex}",
            name="FE013D CLI administrator",
            role=UserRole.ADMIN,
            status=UserStatus.ACTIVE,
        )
        pool = WorkspacePool(
            name=f"FE013D CLI pool {uuid4().hex}",
            pool_type="SHARED",
            compatibility_key="cli-compatibility",
            enabled=True,
        )
        session.add_all([user, pool])
        session.commit()
        user_id, pool_id = user.id, pool.id
    try:
        yield engine, user_id, pool_id
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def _trace_cli_exceptions(call):
    captured: list[tuple[str, str, int, str]] = []

    def trace(frame, event, arg):
        if event == "exception" and frame.f_code.co_filename.replace("\\", "/").endswith("app/cli.py"):
            exc_type, _exc_value, _traceback = arg
            captured.append(
                (frame.f_code.co_name, frame.f_code.co_filename, frame.f_lineno, exc_type.__name__)
            )
        return trace

    sys.settrace(trace)
    try:
        result = call()
    finally:
        sys.settrace(None)
    return result, captured


def test_cli_update_authorize_real_domain_path_with_active_source_a_b(
    cli_db, monkeypatch, capsys
):
    engine, user_id, pool_id = cli_db
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    node = "cli-correction-node"
    vm_id = 17_013
    vm_name = "CLI correction VM"
    connection_id = "cli-correction-cid"
    marker_a = str(uuid4())
    marker_b = str(uuid4())
    source_a = RegistrationSource(
        state="ACTIVE",
        marker=marker_a,
        declared=(
            {
                "provider": "primary",
                "proxmox_node": "bound-node",
                "proxmox_vm_id": 900,
                "connection_id": "bound",
                "certificate_policy": "STRICT",
            },
            {
                "provider": "primary",
                "proxmox_node": node,
                "proxmox_vm_id": vm_id,
                "connection_id": connection_id,
                "certificate_policy": "STRICT",
            },
        ),
    )
    source_b = RegistrationSource(
        state="ACTIVE",
        marker=marker_b,
        declared=(
            {
                "provider": "primary",
                "proxmox_node": "bound-node",
                "proxmox_vm_id": 900,
                "connection_id": "bound",
                "certificate_policy": "STRICT",
            },
            {
                "provider": "primary",
                "proxmox_node": node,
                "proxmox_vm_id": vm_id,
                "connection_id": connection_id,
                "certificate_policy": "STRICT",
            },
            {
                "provider": "primary",
                "proxmox_node": "cli-correction-other-node",
                "proxmox_vm_id": vm_id + 1,
                "connection_id": "cli-correction-other-cid",
                "certificate_policy": "STRICT",
            },
        ),
    )
    source_holder = {"current": source_a}
    monkeypatch.setattr(
        "app.workspaces.registration.current_source", lambda: source_holder["current"]
    )
    monkeypatch.setattr("app.cli._session_local", lambda: factory)
    pve_marker = selection_marker(node, vm_id, vm_name, ProxmoxStatus.STOPPED.value)

    class StubHttpProvider:
        def __init__(self, _settings):
            pass

        def discover_vms(self):
            return (
                ProxmoxVmSnapshot(
                    node=node,
                    vm_id=vm_id,
                    name=vm_name,
                    status=ProxmoxStatus.STOPPED,
                    uptime_seconds=None,
                    cpu_usage=None,
                    memory_used_bytes=None,
                    memory_max_bytes=None,
                    collected_at=datetime.now(timezone.utc).replace(tzinfo=None),
                ),
            )

    monkeypatch.setattr("app.proxmox.provider.HttpProxmoxProvider", StubHttpProvider)
    with Session(engine) as session:
        create = create_operation(
            session,
            actor_user_id=user_id,
            operation_key=uuid4(),
            mode=OnboardingMode.CREATE,
            proxmox_node=node,
            proxmox_vm_id=vm_id,
            pve_selection_marker="a" * 64,
            pool_id=pool_id,
            dedicated_environment_id=None,
            compatibility_key=None,
            instance_id=None,
            retry_of=None,
        )
        source_a.declared[1]["connection_id"] = create.connection_id
        source_b.declared[1]["connection_id"] = create.connection_id
        connection_id = create.connection_id
        create.credentials_received = True
        session.commit()
        create, fence = begin_maintenance(session, operation_id=create.id)
        create, fence = complete_registration(
            session,
            operation_id=create.id,
            generation=fence.generation,
            result={
                "connection_id": connection_id,
                "source_version_marker": marker_a,
                "pve_selection_marker": "a" * 64,
                "vm_name": vm_name,
            },
        )
        end_maintenance(session, operation_id=create.id, generation=fence.generation)
        target_instance_id = create.result_instance_id
        source_holder["current"] = source_b

    class StubApiProvider:
        def get_vm_status(self, observed_node, observed_vm_id, **_kwargs):
            assert (observed_node, observed_vm_id) == (node, vm_id)
            return ProxmoxVmSnapshot(
                node=node,
                vm_id=vm_id,
                name=vm_name,
                status=ProxmoxStatus.STOPPED,
                uptime_seconds=None,
                cpu_usage=None,
                memory_used_bytes=None,
                memory_max_bytes=None,
                collected_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )

    class AcceptedRpc:
        enabled = True

        def submit(self, operation_id, _credentials):
            return {
                "operation_id": str(operation_id),
                "status": "QUEUED",
                "stage": "ACCEPTED",
                "reason_code": "NONE",
                "sequence": 1,
                "credentials_received": True,
            }

    monkeypatch.setattr(
        "app.api.resource_onboarding.OnboardingRpcClient", lambda _settings: AcceptedRpc()
    )
    payload = ResourceOnboardingCreateRequest(
        operation_key=uuid4(),
        mode=OnboardingMode.CREDENTIAL_UPDATE,
        instance_id=target_instance_id,
        credentials=UpdateCredentials(
            password=SecretStr("Joined-Corrected-Password-123!"),
            username_action="KEEP",
            domain_action="KEEP",
        ),
    )
    settings = Settings(
        database_url=SecretStr("sqlite://"),
        resource_onboarding_enabled=True,
        resource_onboarding_socket_path="/run/fe013d/onboarding.sock",
    )
    with Session(engine) as session:
        admin = session.get(User, user_id)
        assert admin is not None
        operation_response = create_onboarding_operation(
            payload,
            request=object(),
            response=Response(),
            session=session,
            admin=admin,
            settings=settings,
            provider=StubApiProvider(),
        )
        update_id = operation_response.id
        assert operation_response.status == ResourceOnboardingStatus.QUEUED.value

    monkeypatch.setattr("app.cli._read_onboarding_stdin", lambda: {"preflight": True})
    preflight_code, preflight_trace = _trace_cli_exceptions(
        lambda: resource_onboarding_command("authorize", str(update_id))
    )
    preflight_output = capsys.readouterr().out
    assert preflight_code == 0, (preflight_output, preflight_trace)
    assert '"fresh_target":true' in preflight_output

    monkeypatch.setattr("app.cli._read_onboarding_stdin", lambda: {})
    exit_code, trace = _trace_cli_exceptions(
        lambda: resource_onboarding_command("authorize", str(update_id))
    )
    output = capsys.readouterr().out
    assert exit_code == 0, (output, trace)
    assert "HOST_UNAVAILABLE" not in output
    with Session(engine) as session:
        stored = session.get(ResourceOnboardingOperation, update_id)
        assert stored is not None
        assert stored.status == ResourceOnboardingStatus.QUEUED
        assert stored.credentials_received is True
        assert stored.source_version_marker == marker_b
    assert not [item for item in trace if item[3] != "GeneratorExit"]
