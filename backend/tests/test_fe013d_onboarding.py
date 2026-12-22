from __future__ import annotations

import json
import socket
import threading
import uuid
from contextlib import contextmanager

import pytest
from pydantic import SecretStr
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.errors import AppError
from app.cli import resource_onboarding_command
from app.api.resource_onboarding import CreateCredentials, ResourceOnboardingCreateRequest, UpdateCredentials, _credential_mapping
from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.models import (
    AuditLog,
    EnvironmentType,
    FileTransferRecord,
    GuacamoleMaintenanceFence,
    GuacamoleRevokeOutbox,
    Hospital,
    LocalCredential,
    ResourceOnboardingOperation,
    ResourceOnboardingStatus,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    WorkspaceLease,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
    User,
    UserRole,
    UserStatus,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspacePool,
    WorkspacePolicy,
    TransferStatus,
    utcnow,
)
from app.onboarding_contract import OnboardingMode, certificate_exception_approval
from app.registration_source import RegistrationSource, configuration_identity
from app.workspaces.assets import WINDOWS_ASSET_INVENTORY_POOL_ID
from app.workspaces.onboarding import (
    assert_new_activity_allowed,
    begin_maintenance,
    complete_registration,
    confirm_operation,
    create_operation,
    end_maintenance,
    apply_host_projection,
    inspect_evidence_projection,
    inspect_operation,
    operation_projection,
    report_operation,
    submit_credentials,
)
from app.workspaces.registration import pool_configuration_version


@pytest.mark.parametrize("username_action,domain_action", [("KEEP", "KEEP"), ("KEEP", "CLEAR"), ("SET", "SET")])
def test_update_public_credentials_roundtrip_through_strict_root_validator(username_action, domain_action):
    from pathlib import Path
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
    from runtime_release.onboarding import validate_credentials

    payload = {"password": "Synthetic-correction-123!", "username_action": username_action, "domain_action": domain_action}
    if username_action == "SET":
        payload["username"] = "synthetic-corrected-user"
    if domain_action == "SET":
        payload["domain"] = "SYNTHETIC"
    wire = _credential_mapping(UpdateCredentials.model_validate(payload))
    normalized = validate_credentials(wire)
    assert normalized["username_action"] == username_action and normalized["domain_action"] == domain_action
    assert ("username" in normalized) == (username_action == "SET")
    assert ("domain" in normalized) == (domain_action in {"SET", "CLEAR"})


def test_forced_password_change_rejected_by_actual_cli_before_pve(onboarding_db, monkeypatch, capsys):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        operation = _create(session, user_id, pool_id, vm_id=2243)
        operation_id = operation.id
        session.add(LocalCredential(user_id=user_id, username="forced-cli-admin", password_hash="unused", password_must_change=True))
        session.commit()
    monkeypatch.setattr("app.cli._session_local", lambda: sessionmaker(bind=engine, expire_on_commit=False))
    monkeypatch.setattr("app.cli._read_onboarding_stdin", lambda: {"preflight": True})
    def unexpected_pve(*args):
        raise AssertionError("forced-change actor must be rejected before external PVE I/O")
    monkeypatch.setattr("app.cli._fresh_onboarding_pve_proof", unexpected_pve)
    assert resource_onboarding_command("authorize", str(operation_id)) != 0
    assert json.loads(capsys.readouterr().out)["reason_code"] == "ACTOR_NOT_AUTHORIZED"


def test_initial_durable_zero_sequence_ack_is_accepted_without_regressing_later_report(onboarding_db):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        operation = _create(session, user_id, pool_id, vm_id=3243)
        class DurableAck:
            def submit(self, operation_id, credentials):
                return {"operation_id": str(operation_id), "accepted": True, "credentials_received": True, "sequence": 0, "status": "QUEUED", "stage": "ACCEPTED", "reason_code": "NONE"}
        result = submit_credentials(session, operation_id=operation.id, credentials={"password": "synthetic"}, rpc=DurableAck())
        assert result.status == ResourceOnboardingStatus.QUEUED
        assert result.credentials_received is True and result.last_host_sequence == 0
        report_operation(session, operation_id=operation.id, sequence=1, status="APPLYING", stage="STAGING")
        repeated = submit_credentials(session, operation_id=operation.id, credentials={"password": "synthetic"}, rpc=DurableAck())
        assert repeated.status == ResourceOnboardingStatus.APPLYING and repeated.last_host_sequence == 1
from app.workspaces.onboarding_rpc import OnboardingRpcClient, OnboardingRpcError

_TEST_SOURCE_DECLARATION: dict[str, object] | None = None


class FakeRpc:
    enabled = True

    def submit(self, operation_id, credentials):
        assert operation_id
        assert credentials["password"] == "Secret value with spaces"
        return {
            "operation_id": str(operation_id),
            "status": "QUEUED",
            "stage": "ACCEPTED",
            "reason_code": "NONE",
            "sequence": 1,
            "credentials_received": True,
        }


@contextmanager
def _framed_rpc(tmp_path, response):
    socket_path = tmp_path / "onboarding.sock"
    ready = threading.Event()

    def serve():
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            listener.bind(str(socket_path))
            listener.listen(1)
            ready.set()
            connection, _ = listener.accept()
            with connection:
                raw = bytearray()
                while not raw.endswith(b"\n"):
                    chunk = connection.recv(4096)
                    if not chunk:
                        break
                    raw.extend(chunk)
                connection.sendall(
                    json.dumps(response, separators=(",", ":")).encode() + b"\n"
                )
        finally:
            listener.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    assert ready.wait(2)
    settings = Settings(
        database_url=SecretStr("sqlite://"),
        resource_onboarding_enabled=True,
        resource_onboarding_socket_path=str(socket_path),
    )
    try:
        yield OnboardingRpcClient(settings)
    finally:
        thread.join(timeout=2)


@pytest.mark.parametrize(
    ("response", "expected"),
    (
        (
            {"version": 1, "ok": False, "code": "CREDENTIAL_INPUT_CONFLICT"},
            "CREDENTIAL_INPUT_CONFLICT",
        ),
        ({"version": 1, "ok": False, "code": "HOST_UNAVAILABLE"}, "HOST_UNAVAILABLE"),
        ({"version": 1, "ok": False, "code": "UNKNOWN_CODE"}, "PROTOCOL_INVALID"),
        ({"version": 2, "ok": False, "code": "HOST_UNAVAILABLE"}, "PROTOCOL_INVALID"),
        (
            {"version": 1, "ok": True, "action": "status", "operation_id": None},
            "PROTOCOL_INVALID",
        ),
    ),
)
@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="Unix socket framing requires POSIX")
def test_framed_rpc_errors_and_protocol_drift_are_finite(
    tmp_path, response, expected
):
    operation_id = uuid.uuid4()
    with _framed_rpc(tmp_path, response) as rpc:
        with pytest.raises(OnboardingRpcError) as error:
            rpc.submit(
                operation_id,
                {
                    "hostname": "synthetic.example",
                    "port": 3389,
                    "username": "admin",
                    "password": "synthetic-secret",
                    "domain": None,
                },
            )
    assert error.value.code == expected


@pytest.fixture
def onboarding_db(monkeypatch):
    global _TEST_SOURCE_DECLARATION
    _TEST_SOURCE_DECLARATION = None

    def synthetic_source():
        declaration = _TEST_SOURCE_DECLARATION
        return RegistrationSource(
            state="ACTIVE",
            marker="11111111-2222-4333-8444-555555555555",
            declared=(declaration,) if declaration is not None else (),
        )

    monkeypatch.setattr("app.workspaces.registration.current_source", synthetic_source)
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        user = User(
            id=uuid.uuid4(),
            name="Synthetic administrator",
            role=UserRole.ADMIN,
            status=UserStatus.ACTIVE,
        )
        hospital = Hospital(
            id=uuid.uuid4(),
            external_hospital_id="synthetic-hospital",
            name="Synthetic hospital",
        )
        pool = WorkspacePool(
            id=uuid.uuid4(),
            name="Synthetic pool",
            compatibility_key="rdp-default",
            enabled=True,
        )
        session.add_all([user, hospital, pool])
        session.commit()
        yield engine, user.id, pool.id
    Base.metadata.drop_all(engine)
    engine.dispose()
    _TEST_SOURCE_DECLARATION = None


def _create(
    session: Session,
    user_id: uuid.UUID,
    pool_id: uuid.UUID,
    *,
    key=None,
    compatibility_key="rdp-default",
    node="synthetic-node",
    vm_id=1234,
    vm_power_enabled=True,
):
    operation = create_operation(
        session,
        actor_user_id=user_id,
        operation_key=key or uuid.uuid4(),
        vm_power_enabled=vm_power_enabled,
        mode=OnboardingMode.CREATE,
        proxmox_node=node,
        proxmox_vm_id=vm_id,
        pve_selection_marker="a" * 64,
        pool_id=pool_id,
        dedicated_environment_id=None,
        compatibility_key=compatibility_key,
        instance_id=None,
        retry_of=None,
    )
    global _TEST_SOURCE_DECLARATION
    _TEST_SOURCE_DECLARATION = {
        "provider": "primary",
        "proxmox_node": operation.proxmox_node,
        "proxmox_vm_id": operation.proxmox_vm_id,
        "connection_id": operation.connection_id,
        "certificate_policy": "STRICT",
    }
    return operation


def test_pool_version_is_checked_for_new_operation_but_old_replay_keeps_identity(
    onboarding_db,
):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        pool = session.get(WorkspacePool, pool_id)
        assert pool is not None
        version = pool_configuration_version(pool)
        key = uuid.uuid4()
        operation = create_operation(
            session,
            actor_user_id=user_id,
            operation_key=key,
            mode=OnboardingMode.CREATE,
            proxmox_node="synthetic-node-version",
            proxmox_vm_id=2234,
            pve_selection_marker="b" * 64,
            pool_id=pool_id,
            dedicated_environment_id=None,
            compatibility_key=None,
            instance_id=None,
            retry_of=None,
            pool_config_version=version,
        )
        assert operation.compatibility_key == pool.compatibility_key

        pool.compatibility_key = "changed-compatible"
        session.commit()
        replay = create_operation(
            session,
            actor_user_id=user_id,
            operation_key=key,
            mode=OnboardingMode.CREATE,
            proxmox_node="synthetic-node-version",
            proxmox_vm_id=2234,
            pve_selection_marker="b" * 64,
            pool_id=pool_id,
            dedicated_environment_id=None,
            compatibility_key=None,
            instance_id=None,
            retry_of=None,
            pool_config_version=version,
        )
        assert replay.id == operation.id

        with pytest.raises(AppError) as changed_replay:
            create_operation(
                session,
                actor_user_id=user_id,
                operation_key=key,
                mode=OnboardingMode.CREATE,
                proxmox_node="synthetic-node-version",
                proxmox_vm_id=2234,
                pve_selection_marker="b" * 64,
                pool_id=pool_id,
                dedicated_environment_id=None,
                compatibility_key=None,
                instance_id=None,
                retry_of=None,
                pool_config_version="0" * 64,
            )
        assert changed_replay.value.code == "CREDENTIAL_INPUT_CONFLICT"

        with pytest.raises(AppError) as stale:
            create_operation(
                session,
                actor_user_id=user_id,
                operation_key=uuid.uuid4(),
                mode=OnboardingMode.CREATE,
                proxmox_node="synthetic-node-new",
                proxmox_vm_id=2235,
                pve_selection_marker="c" * 64,
                pool_id=pool_id,
                dedicated_environment_id=None,
                compatibility_key=None,
                instance_id=None,
                retry_of=None,
                pool_config_version=version,
            )
        assert stale.value.code == "WORKSPACE_POOL_CONFIGURATION_CHANGED"


def test_operation_reservation_and_atomic_registration(onboarding_db):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        operation = _create(session, user_id, pool_id, vm_power_enabled=False)
        assert operation.connection_id is not None and operation.connection_id.startswith("onboarding-")
        operation = submit_credentials(
            session,
            operation_id=operation.id,
            credentials={
                "hostname": "synthetic.example",
                "port": 3389,
                "username": "admin",
                "password": "Secret value with spaces",
                "domain": None,
            },
            rpc=FakeRpc(),
        )
        assert operation.status == ResourceOnboardingStatus.QUEUED
        operation, fence = begin_maintenance(session, operation_id=operation.id)
        assert fence.phase == "APPLYING"
        generation = fence.generation
        with pytest.raises(AppError) as wrong_cid:
            complete_registration(
                session,
                operation_id=operation.id,
                generation=generation,
                result={
                    "connection_id": "wrong-cid",
                    "source_version_marker": "11111111-2222-4333-8444-555555555555",
                    "vm_name": "Synthetic VM",
                },
            )
        assert wrong_cid.value.code == "TARGET_CHANGED"
        session.rollback()
        operation, fence = complete_registration(
            session,
            operation_id=operation.id,
            generation=generation,
            result={
                "connection_id": operation.connection_id,
                "source_version_marker": "11111111-2222-4333-8444-555555555555",
                "vm_name": "Synthetic VM",
            },
        )
        assert operation.status == ResourceOnboardingStatus.REGISTERING
        assert operation.result_instance_id is not None
        instance = session.get(WorkspaceInstance, operation.result_instance_id)
        assert instance is not None
        assert not instance.vm_power_enabled
        assert instance.status == WorkspaceInstanceStatus.MAINTENANCE
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.object_id == instance.id,
                AuditLog.action == "WORKSPACE_INSTANCE_CREATED",
            )
        )
        assert audit is not None
        replay, replay_fence = complete_registration(
            session,
            operation_id=operation.id,
            generation=generation,
            result={"connection_id": operation.connection_id},
        )
        assert replay.result_instance_id == instance.id
        assert replay_fence.generation == generation
        assert (
            session.scalar(
                select(AuditLog.id).where(
                    AuditLog.action == "WORKSPACE_INSTANCE_CREATED",
                    AuditLog.object_id == instance.id,
                )
            )
            == audit.id
        )
        operation, fence = end_maintenance(
            session, operation_id=operation.id, generation=generation
        )
        assert operation.status == ResourceOnboardingStatus.COMPLETED
        assert operation.active_reservation is None
        assert fence.phase == "IDLE"
        assert fence.holder_operation_id is None
        replay = _create(session, user_id, pool_id, key=uuid.UUID(operation.operation_key), vm_power_enabled=False)
        assert replay.id == operation.id
        with pytest.raises(AppError) as different_preference:
            _create(session, user_id, pool_id, key=uuid.UUID(operation.operation_key))
        assert different_preference.value.code == "CREDENTIAL_INPUT_CONFLICT"

        columns = {item["name"] for item in inspect(engine).get_columns("resource_onboarding_operations")}
        assert {"password", "hostname", "username", "domain"}.isdisjoint(columns)
        projection = operation_projection(operation)
        assert "password" not in projection and "Secret value with spaces" not in str(projection)


def test_pool_compatibility_is_derived_when_omitted(onboarding_db):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        operation = _create(session, user_id, pool_id, compatibility_key=None)
        assert operation.compatibility_key == "rdp-default"


def test_credential_update_without_pve_marker_fails_closed_in_domain(onboarding_db):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        operation = _create(session, user_id, pool_id, vm_id=1238)
        operation.credentials_received = True
        session.commit()
        operation, fence = begin_maintenance(session, operation_id=operation.id)
        operation, fence = complete_registration(
            session,
            operation_id=operation.id,
            generation=fence.generation,
            result={
                "connection_id": operation.connection_id,
                "source_version_marker": "11111111-2222-4333-8444-555555555555",
                "vm_name": "Correction marker VM",
            },
        )
        end_maintenance(session, operation_id=operation.id, generation=fence.generation)
        instance_id = operation.result_instance_id
        with pytest.raises(AppError) as missing_marker:
            create_operation(
                session,
                actor_user_id=user_id,
                operation_key=uuid.uuid4(),
                mode=OnboardingMode.CREDENTIAL_UPDATE,
                proxmox_node=None,
                proxmox_vm_id=None,
                pve_selection_marker=None,
                pool_id=None,
                dedicated_environment_id=None,
                compatibility_key=None,
                instance_id=instance_id,
                retry_of=None,
            )
        assert missing_marker.value.code == "TARGET_CHANGED"


@pytest.mark.parametrize("assignment", ["pool", "dedicated"])
def test_final_registration_preserves_disabled_assignment_semantics(onboarding_db, assignment):
    from app.workspaces.registration import validate_final_registration_policy

    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        operation = _create(session, user_id, pool_id)
        environment_id = None
        if assignment == "pool":
            pool = session.get(WorkspacePool, pool_id)
            pool.enabled = False
        else:
            hospital = session.scalar(select(Hospital))
            environment = RemoteEnvironment(
                id=uuid.uuid4(),
                hospital_id=hospital.id,
                name="Disabled dedicated registration target",
                environment_type=EnvironmentType.TEST,
                workspace_policy=WorkspacePolicy.DEDICATED,
                status=RemoteEnvironmentStatus.DISABLED,
            )
            session.add(environment)
            environment_id = environment.id
        session.commit()
        assert validate_final_registration_policy(
            session,
            proxmox_node=operation.proxmox_node,
            proxmox_vm_id=operation.proxmox_vm_id,
            connection_id=operation.connection_id,
            source_version_marker="11111111-2222-4333-8444-555555555555",
            pool_id=pool_id if assignment == "pool" else None,
            dedicated_environment_id=environment_id,
            compatibility_key="rdp-default" if assignment == "pool" else None,
        ) is None


@pytest.mark.parametrize("drift", ["inactive", "marker", "pair", "exception-policy"])
def test_complete_rejects_final_source_drift_without_registration(onboarding_db, monkeypatch, drift):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        operation = _create(session, user_id, pool_id)
        operation.credentials_received = True
        session.commit()
        operation, fence = begin_maintenance(session, operation_id=operation.id)
        operation_id, generation = operation.id, fence.generation
        declaration = dict(_TEST_SOURCE_DECLARATION)
        if drift == "pair":
            declaration["proxmox_vm_id"] += 1
        if drift == "exception-policy":
            declaration["certificate_policy"] = "TEST_DEDICATED_EXCEPTION"
        source = RegistrationSource(
            state="STAGED" if drift == "inactive" else "ACTIVE",
            marker=str(uuid.uuid4()) if drift == "marker" else "11111111-2222-4333-8444-555555555555",
            declared=(declaration,),
        )
        monkeypatch.setattr("app.workspaces.registration.current_source", lambda: source)
        before = len(session.scalars(select(AuditLog)).all())
        with pytest.raises(AppError) as rejected:
            complete_registration(
                session,
                operation_id=operation_id,
                generation=generation,
                result={
                    "connection_id": operation.connection_id,
                    "source_version_marker": "11111111-2222-4333-8444-555555555555",
                    "vm_name": "Final source drift VM",
                },
            )
        assert rejected.value.code == ("TARGET_CHANGED" if drift == "exception-policy" else "SOURCE_CHANGED")
        session.rollback()
        assert session.get(ResourceOnboardingOperation, operation_id).result_instance_id is None
        assert session.scalar(select(WorkspaceInstance.id)) is None
        assert len(session.scalars(select(AuditLog)).all()) == before


def test_complete_rechecks_current_assignment_before_registration(onboarding_db):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        operation = _create(session, user_id, pool_id, vm_id=1245)
        operation.credentials_received = True
        pool = session.get(WorkspacePool, pool_id)
        assert pool is not None
        pool.compatibility_key = "drifted-compatibility"
        session.commit()
        operation, fence = begin_maintenance(session, operation_id=operation.id)
        with pytest.raises(AppError) as drifted:
            complete_registration(
                session,
                operation_id=operation.id,
                generation=fence.generation,
                result={
                    "connection_id": operation.connection_id,
                    "source_version_marker": "11111111-2222-4333-8444-555555555555",
                    "vm_name": "Drifted assignment VM",
                },
            )
        assert drifted.value.code == "WORKSPACE_COMPATIBILITY_INVALID"


def test_credential_update_persists_original_assignment_and_rejects_drift(onboarding_db):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        operation = _create(session, user_id, pool_id, vm_id=1246)
        operation.credentials_received = True
        session.commit()
        operation, fence = begin_maintenance(session, operation_id=operation.id)
        operation, fence = complete_registration(
            session,
            operation_id=operation.id,
            generation=fence.generation,
            result={
                "connection_id": operation.connection_id,
                "source_version_marker": "11111111-2222-4333-8444-555555555555",
                "vm_name": "Update assignment VM",
            },
        )
        end_maintenance(session, operation_id=operation.id, generation=fence.generation)
        instance = session.get(WorkspaceInstance, operation.result_instance_id)
        assert instance is not None
        update = create_operation(
            session,
            actor_user_id=user_id,
            operation_key=uuid.uuid4(),
            mode=OnboardingMode.CREDENTIAL_UPDATE,
            proxmox_node=None,
            proxmox_vm_id=None,
            pve_selection_marker="a" * 64,
            pool_id=None,
            dedicated_environment_id=None,
            compatibility_key=None,
            instance_id=instance.id,
            retry_of=None,
        )
        assert update.pool_id == pool_id
        assert update.compatibility_key == "rdp-default"
        second_pool = WorkspacePool(
            id=uuid.uuid4(),
            name="Drifted update pool",
            compatibility_key="drifted-update",
            enabled=True,
        )
        session.add(second_pool)
        instance.pool_id = second_pool.id
        instance.compatibility_key = second_pool.compatibility_key
        update.credentials_received = True
        session.commit()
        with pytest.raises(AppError) as early_drift:
            begin_maintenance(session, operation_id=update.id)
        assert early_drift.value.code == "TARGET_CHANGED"
        session.rollback()
        instance.pool_id = pool_id
        instance.compatibility_key = "rdp-default"
        session.commit()
        update, fence = begin_maintenance(session, operation_id=update.id)
        instance.pool_id = second_pool.id
        instance.compatibility_key = second_pool.compatibility_key
        session.commit()
        with pytest.raises(AppError) as drifted:
            complete_registration(
                session,
                operation_id=update.id,
                generation=fence.generation,
                result={
                    "connection_id": update.connection_id,
                    "source_version_marker": "11111111-2222-4333-8444-555555555555",
                    "vm_name": "Update assignment VM",
                },
            )
        assert drifted.value.code in {"TARGET_CHANGED", "WORKSPACE_COMPATIBILITY_INVALID"}


def test_inspect_evidence_is_root_typed_and_never_defaults_to_true(onboarding_db):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        operation = _create(session, user_id, pool_id)
        _operation, fence = inspect_operation(session, operation_id=operation.id)
        assert inspect_evidence_projection(operation, fence, {}) == {}
        declaration = {
            "provider": "primary",
            "proxmox_node": operation.proxmox_node,
            "proxmox_vm_id": operation.proxmox_vm_id,
            "connection_id": operation.connection_id,
            "certificate_policy": "STRICT",
        }
        proof = {
            "evidence_source": "ROOT_CONFIG_JOURNAL_V1",
            "evidence_operation_id": str(operation.id),
            "evidence_generation": fence.generation,
            "caller_ended": True,
            "roles_verified": True,
            "current_verified": True,
            "effects_verified": True,
            "old_declarations": [],
            "new_declarations": [declaration],
            "shadow_declarations": [declaration],
            "active_declarations": [declaration],
        }
        projected = inspect_evidence_projection(operation, fence, proof)
        assert projected["effects_verified"] is True
        assert projected["active_declarations"] == [declaration]
        with pytest.raises(AppError) as missing:
            inspect_evidence_projection(operation, fence, {**proof, "effects_verified": None})
        assert missing.value.code == "PROTOCOL_INVALID"


def test_host_terminal_report_cannot_clear_reservation_or_maintenance_fence(onboarding_db):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        operation = _create(session, user_id, pool_id)
        operation.credentials_received = True
        session.commit()
        operation, fence = begin_maintenance(session, operation_id=operation.id)
        assert fence.holder_operation_id == operation.id
        reported = report_operation(
            session,
            operation_id=operation.id,
            sequence=1,
            status="COMPLETED",
            stage="COMPLETED",
            reason_code="NONE",
        )
        assert reported.status == ResourceOnboardingStatus.NEEDS_ATTENTION
        assert reported.active_reservation is True
        inspected, fence = inspect_operation(session, operation_id=operation.id)
        assert inspected.active_reservation is True
        assert fence.holder_operation_id == operation.id
        assert fence.phase == "APPLYING"


def test_confirm_recovery_reaches_registering_then_closes_fence_atomically(onboarding_db):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        operation = _create(session, user_id, pool_id)
        operation.credentials_received = True
        session.commit()
        operation, fence = begin_maintenance(session, operation_id=operation.id)
        generation = fence.generation
        report_operation(
            session,
            operation_id=operation.id,
            sequence=1,
            status="NEEDS_ATTENTION",
            stage="NEEDS_ATTENTION",
            reason_code="CONFIG_EFFECT_UNKNOWN",
        )

        class ConfirmRpc:
            def confirm(self, _operation_id):
                return {
                    "operation_id": str(_operation_id),
                    "status": "QUEUED",
                    "stage": "ACCEPTED",
                    "reason_code": "NONE",
                    "sequence": 2,
                    "credentials_received": True,
                }

        recovered = confirm_operation(
            session,
            operation_id=operation.id,
            rpc=ConfirmRpc(),
        )
        assert recovered.status == ResourceOnboardingStatus.QUEUED
        report_operation(
            session,
            operation_id=operation.id,
            sequence=3,
            status="REGISTERING",
            stage="REGISTERING",
        )
        registered, fence = complete_registration(
            session,
            operation_id=operation.id,
            generation=generation,
            result={
                "connection_id": operation.connection_id,
                "source_version_marker": "11111111-2222-4333-8444-555555555555",
                "vm_name": "Recovered VM",
            },
        )
        assert registered.status == ResourceOnboardingStatus.REGISTERING
        completed, fence = end_maintenance(
            session,
            operation_id=operation.id,
            generation=generation,
        )
        assert completed.status == ResourceOnboardingStatus.COMPLETED
        assert completed.active_reservation is None
        assert fence.phase == "IDLE"


def test_end_commit_accepts_later_completed_host_poll_idempotently(onboarding_db):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        operation = _create(session, user_id, pool_id)
        operation.credentials_received = True
        session.commit()
        operation, fence = begin_maintenance(session, operation_id=operation.id)
        operation, fence = complete_registration(
            session,
            operation_id=operation.id,
            generation=fence.generation,
            result={
                "connection_id": operation.connection_id,
                "source_version_marker": "11111111-2222-4333-8444-555555555555",
                "vm_name": "Poll VM",
            },
        )
        operation, fence = end_maintenance(
            session,
            operation_id=operation.id,
            generation=fence.generation,
        )
        sequence = operation.last_host_sequence + 1
        projected = apply_host_projection(
            session,
            operation_id=operation.id,
            sequence=sequence,
            status="COMPLETED",
            stage="COMPLETED",
            reason_code="NONE",
        )
        session.commit()
        assert projected.status == ResourceOnboardingStatus.COMPLETED
        assert projected.active_reservation is None
        assert fence.phase == "IDLE"


def test_confirm_lagging_root_ack_preserves_domain_progress(onboarding_db):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        operation = _create(session, user_id, pool_id, vm_id=1247)
        operation.credentials_received = True
        session.commit()
        operation, fence = begin_maintenance(session, operation_id=operation.id)
        assert operation.status == ResourceOnboardingStatus.APPLYING

        class LaggingConfirm:
            def confirm(self, operation_id):
                return {
                    "operation_id": str(operation_id),
                    "status": "QUEUED",
                    "stage": "ACCEPTED",
                    "reason_code": "NONE",
                    "sequence": operation.last_host_sequence + 10,
                    "credentials_received": True,
                }

        confirmed = confirm_operation(
            session,
            operation_id=operation.id,
            rpc=LaggingConfirm(),
        )
        assert confirmed.status == ResourceOnboardingStatus.APPLYING
        assert confirmed.stage.value == "PREPARING"
        assert confirmed.last_host_sequence == 10
        assert session.get(GuacamoleMaintenanceFence, "GLOBAL").generation == fence.generation


def test_registered_witness_survives_ending_poll_until_atomic_end(onboarding_db):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        operation = _create(session, user_id, pool_id, vm_id=1236)
        operation.credentials_received = True
        session.commit()
        operation, fence = begin_maintenance(session, operation_id=operation.id)
        operation, fence = complete_registration(
            session,
            operation_id=operation.id,
            generation=fence.generation,
            result={
                "connection_id": operation.connection_id,
                "source_version_marker": "11111111-2222-4333-8444-555555555555",
                "vm_name": "Ending poll VM",
            },
        )
        projected = apply_host_projection(
            session,
            operation_id=operation.id,
            sequence=1,
            status="APPLYING",
            stage="ENDING_MAINTENANCE",
            reason_code="NONE",
        )
        assert projected.status == ResourceOnboardingStatus.REGISTERING
        assert projected.stage.value == "REGISTERED"
        assert projected.result_instance_id is not None
        completed, fence = end_maintenance(
            session,
            operation_id=operation.id,
            generation=fence.generation,
        )
        assert completed.status == ResourceOnboardingStatus.COMPLETED
        assert fence.phase == "IDLE"


def test_registered_root_failure_requires_confirmation_before_end(onboarding_db):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        operation = _create(session, user_id, pool_id, vm_id=1237)
        operation.credentials_received = True
        session.commit()
        operation, fence = begin_maintenance(session, operation_id=operation.id)
        operation, fence = complete_registration(
            session,
            operation_id=operation.id,
            generation=fence.generation,
            result={
                "connection_id": operation.connection_id,
                "source_version_marker": "11111111-2222-4333-8444-555555555555",
                "vm_name": "Registered failure VM",
            },
        )
        failed = apply_host_projection(
            session,
            operation_id=operation.id,
            sequence=1,
            status="FAILED",
            stage="FAILED",
            reason_code="CONFIG_EFFECT_UNKNOWN",
        )
        assert failed.status == ResourceOnboardingStatus.NEEDS_ATTENTION
        assert failed.stage.value == "REGISTERED"
        assert failed.result_instance_id is not None
        with pytest.raises(AppError) as before_confirm:
            end_maintenance(
                session,
                operation_id=operation.id,
                generation=fence.generation,
            )
        assert before_confirm.value.code == "CONFIRMATION_REQUIRED"
        session.rollback()

        class ConfirmRpc:
            def confirm(self, _operation_id):
                return {
                    "operation_id": str(_operation_id),
                    "status": "QUEUED",
                    "stage": "ACCEPTED",
                    "reason_code": "NONE",
                    "sequence": 2,
                    "credentials_received": True,
                }

        recovered = confirm_operation(
            session,
            operation_id=operation.id,
            rpc=ConfirmRpc(),
        )
        assert recovered.status == ResourceOnboardingStatus.REGISTERING
        assert recovered.stage.value == "REGISTERED"
        completed, fence = end_maintenance(
            session,
            operation_id=operation.id,
            generation=fence.generation,
        )
        assert completed.status == ResourceOnboardingStatus.COMPLETED
        assert fence.phase == "IDLE"


def test_pre_effect_failed_releases_reservation_but_held_failed_stays_attention(onboarding_db):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        pre_effect = _create(session, user_id, pool_id, key=uuid.uuid4())
        failed = apply_host_projection(
            session,
            operation_id=pre_effect.id,
            sequence=1,
            status="FAILED",
            stage="FAILED",
            reason_code="CONFIG_FAILED",
        )
        session.commit()
        assert failed.status == ResourceOnboardingStatus.FAILED
        assert failed.active_reservation is None
        retry = _create(session, user_id, pool_id, key=uuid.uuid4())
        assert retry.id != pre_effect.id

    with Session(engine) as session:
        held = _create(session, user_id, pool_id, key=uuid.uuid4(), vm_id=1235)
        held.credentials_received = True
        session.commit()
        held, fence = begin_maintenance(session, operation_id=held.id)
        failed = apply_host_projection(
            session,
            operation_id=held.id,
            sequence=1,
            status="FAILED",
            stage="FAILED",
            reason_code="CONFIG_EFFECT_UNKNOWN",
        )
        session.commit()
        assert failed.status == ResourceOnboardingStatus.NEEDS_ATTENTION
        assert failed.active_reservation is True
        inspected, fence = inspect_operation(session, operation_id=held.id)
        assert inspected.status == ResourceOnboardingStatus.NEEDS_ATTENTION
        assert fence.holder_operation_id == held.id
        assert fence.phase == "APPLYING"


def test_terminal_credential_hmac_conflict_preserves_completed_state(onboarding_db):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        operation = _create(session, user_id, pool_id)
        operation.credentials_received = True
        session.commit()
        operation, fence = begin_maintenance(session, operation_id=operation.id)
        operation, fence = complete_registration(
            session,
            operation_id=operation.id,
            generation=fence.generation,
            result={
                "connection_id": operation.connection_id,
                "source_version_marker": "11111111-2222-4333-8444-555555555555",
                "vm_name": "HMAC conflict VM",
            },
        )
        operation, fence = end_maintenance(
            session,
            operation_id=operation.id,
            generation=fence.generation,
        )
        assert operation.status == ResourceOnboardingStatus.COMPLETED
        assert operation.active_reservation is None
        assert fence.phase == "IDLE"

        class ConflictRpc:
            def submit(self, _operation_id, _credentials):
                raise OnboardingRpcError("CREDENTIAL_INPUT_CONFLICT")

        with pytest.raises(AppError) as conflict:
            submit_credentials(
                session,
                operation_id=operation.id,
                credentials={
                    "hostname": "synthetic.example",
                    "port": 3389,
                    "username": "admin",
                    "password": "replacement-secret",
                    "domain": None,
                },
                rpc=ConflictRpc(),
            )
        assert conflict.value.code == "CREDENTIAL_INPUT_CONFLICT"
        assert conflict.value.status_code == 409
        session.refresh(operation)
        session.refresh(fence)
        assert operation.status == ResourceOnboardingStatus.COMPLETED
        assert operation.active_reservation is None
        assert fence.phase == "IDLE"
        assert fence.holder_operation_id is None


def test_terminal_credential_submit_unreachable_is503_but_state_stays_completed(
    onboarding_db,
):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        operation = _create(session, user_id, pool_id, vm_id=1239)
        operation.credentials_received = True
        session.commit()
        operation, fence = begin_maintenance(session, operation_id=operation.id)
        operation, fence = complete_registration(
            session,
            operation_id=operation.id,
            generation=fence.generation,
            result={
                "connection_id": operation.connection_id,
                "source_version_marker": "11111111-2222-4333-8444-555555555555",
                "vm_name": "Unreachable replay VM",
            },
        )
        operation, fence = end_maintenance(
            session,
            operation_id=operation.id,
            generation=fence.generation,
        )

        class UnavailableRpc:
            def submit(self, _operation_id, _credentials):
                raise OnboardingRpcError("HOST_UNAVAILABLE")

        with pytest.raises(AppError) as unavailable:
            submit_credentials(
                session,
                operation_id=operation.id,
                credentials={"password": "different-secret"},
                rpc=UnavailableRpc(),
            )
        assert unavailable.value.code == "HOST_UNAVAILABLE"
        assert unavailable.value.status_code == 503
        session.refresh(operation)
        assert operation.status == ResourceOnboardingStatus.COMPLETED
        assert operation.active_reservation is None
        session.refresh(fence)
        assert fence.phase == "IDLE"


def test_completed_db_replay_accepts_valid_lagging_framed_root_ack(
    onboarding_db, tmp_path
):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        operation = _create(session, user_id, pool_id, vm_id=1240)
        operation.credentials_received = True
        session.commit()
        operation, fence = begin_maintenance(session, operation_id=operation.id)
        operation, fence = complete_registration(
            session,
            operation_id=operation.id,
            generation=fence.generation,
            result={
                "connection_id": operation.connection_id,
                "source_version_marker": "11111111-2222-4333-8444-555555555555",
                "vm_name": "Lagging ACK VM",
            },
        )
        operation, fence = end_maintenance(
            session,
            operation_id=operation.id,
            generation=fence.generation,
        )
        result_instance_id = operation.result_instance_id
        response = {
            "version": 1,
            "ok": True,
            "action": "submit",
            "accepted": True,
            "operation_id": str(operation.id),
            "status": "QUEUED",
            "stage": "ACCEPTED",
            "reason_code": "NONE",
            "sequence": operation.last_host_sequence + 1,
            "credentials_received": True,
        }
        if hasattr(socket, "AF_UNIX"):
            with _framed_rpc(tmp_path, response) as rpc:
                replayed = submit_credentials(
                    session,
                    operation_id=operation.id,
                    credentials={
                        "hostname": "synthetic.example",
                        "port": 3389,
                        "username": "admin",
                        "password": "same-root-secret",
                        "domain": None,
                    },
                    rpc=rpc,
                )
        else:
            class LaggingRpc:
                def submit(self, _operation_id, _credentials):
                    return response

            replayed = submit_credentials(
                session,
                operation_id=operation.id,
                credentials={
                    "hostname": "synthetic.example",
                    "port": 3389,
                    "username": "admin",
                    "password": "same-root-secret",
                    "domain": None,
                },
                rpc=LaggingRpc(),
            )
        assert replayed.status == ResourceOnboardingStatus.COMPLETED
        assert replayed.result_instance_id == result_instance_id
        assert replayed.active_reservation is None
        session.refresh(fence)
        assert fence.phase == "IDLE"
        assert fence.holder_operation_id is None


def test_api_get_reconciles_root_attention_and_preserves_state_on_bad_poll(
    local_context, monkeypatch
):
    client, session, admin = local_context
    settings = Settings(
        database_url=SecretStr("sqlite://"),
        resource_onboarding_enabled=True,
        resource_onboarding_socket_path="/run/fe013d/onboarding.sock",
    )
    client.app.dependency_overrides[get_settings] = lambda: settings
    login = client.post(
        "/api/v1/auth/local/login",
        json={"username": "admin", "password": "Admin-Password-123!"},
    )
    assert login.status_code == 200
    pool = WorkspacePool(
        id=uuid.uuid4(),
        name="GET reconciliation pool",
        compatibility_key="rdp-default",
        enabled=True,
    )
    session.add(pool)
    session.commit()
    operation = _create(session, admin.id, pool.id, vm_id=1250)

    class PollRpc:
        enabled = True

        def __init__(self):
            self.reply = {
                "version": 1,
                "ok": True,
                "action": "status",
                "operation_id": str(operation.id),
                "status": "NEEDS_ATTENTION",
                "stage": "NEEDS_ATTENTION",
                "reason_code": "CONFIG_EFFECT_UNKNOWN",
                "sequence": 1,
                "credentials_received": True,
                "backend_reachable": True,
            }

        def status(self, _operation_id):
            if isinstance(self.reply, Exception):
                raise self.reply
            return self.reply

    rpc = PollRpc()
    monkeypatch.setattr("app.api.resource_onboarding.OnboardingRpcClient", lambda _s: rpc)
    first = client.get(f"/api/v1/admin/resource-onboarding/operations/{operation.id}")
    assert first.status_code == 200
    assert first.json()["status"] == "NEEDS_ATTENTION"
    assert first.json()["last_host_sequence"] == 1

    rpc.reply = OnboardingRpcError("HOST_UNAVAILABLE")
    unreachable = client.get(
        f"/api/v1/admin/resource-onboarding/operations/{operation.id}"
    )
    assert unreachable.status_code == 200
    assert unreachable.json()["backend_reachable"] is False
    assert unreachable.json()["status"] == "NEEDS_ATTENTION"
    assert unreachable.json()["last_host_sequence"] == 1

    rpc.reply = {
        **PollRpc().reply,
        "status": "INVALID_STATUS",
        "sequence": 2,
    }
    invalid = client.get(f"/api/v1/admin/resource-onboarding/operations/{operation.id}")
    assert invalid.status_code == 200
    assert invalid.json()["backend_reachable"] is False
    assert invalid.json()["status"] == "NEEDS_ATTENTION"
    assert invalid.json()["last_host_sequence"] == 1


def _registration_json(source: RegistrationSource) -> str:
    return json.dumps({
        "version": 1,
        "state": source.state,
        "source_version_marker": source.marker,
        "declarations": list(source.declared),
    })


@pytest.mark.parametrize("with_acceptance", [False, True])
def test_cli_authorize_rejects_existing_unbound_declaration_without_changing_cid(
    onboarding_db, monkeypatch, capsys, with_acceptance
):
    engine, user_id, pool_id = onboarding_db
    source_marker = str(uuid.uuid4())
    source = RegistrationSource(
        state="ACTIVE",
        marker=source_marker,
        declared=(
            {
                "provider": "primary",
                "proxmox_node": "synthetic-node",
                "proxmox_vm_id": 2001,
                "connection_id": "legacy-unbound-cid",
                "certificate_policy": "STRICT",
            },
        ),
    )
    with Session(engine) as session:
        operation = _create(session, user_id, pool_id, vm_id=2001)
        reserved_cid = operation.connection_id

    monkeypatch.setattr(
        "app.cli._session_local",
        lambda: sessionmaker(bind=engine, expire_on_commit=False),
    )
    monkeypatch.setattr(
        "app.cli._fresh_onboarding_pve_proof",
        lambda _session, _operation_id, result: {
            **result,
            "pve_selection_marker": "a" * 64,
        },
    )
    payload = {}
    if with_acceptance:
        policy = "COMPANY_TEST_VM_EXCEPTION"
        payload["acceptance"] = {
            "certificate_policy": policy,
            "certificate_exception_approval": certificate_exception_approval(policy),
            "company_test_rdp_certificate_exception_enabled": True,
            "source_version_marker": source.marker,
            "configuration_identity": configuration_identity(source.marker, True),
        }
        settings = Settings(
            database_url=SecretStr("sqlite://"),
            registration_enabled=True,
            registration_source_json=_registration_json(source),
            company_test_rdp_certificate_exception_enabled=True,
        )
        monkeypatch.setattr("app.cli.get_settings", lambda: settings)
    monkeypatch.setattr("app.cli._read_onboarding_stdin", lambda: payload)
    monkeypatch.setattr("app.workspaces.registration.current_source", lambda: source)
    exit_code = resource_onboarding_command("authorize", str(operation.id))
    response = json.loads(capsys.readouterr().out)

    assert exit_code == 1
    assert response == {"reason_code": "REGISTRATION_CONFLICT", "result": "FAIL"}
    with Session(engine) as session:
        stored = session.get(ResourceOnboardingOperation, operation.id)
        assert stored is not None
        assert stored.connection_id == reserved_cid
        assert stored.connection_id != "legacy-unbound-cid"
        assert stored.source_version_marker is None
        fence = session.get(GuacamoleMaintenanceFence, "GLOBAL")
        assert fence is None or (fence.phase == "IDLE" and fence.holder_operation_id is None)


def test_cli_authorize_new_vm_publishes_only_reserved_cid(
    onboarding_db, monkeypatch, capsys
):
    engine, user_id, pool_id = onboarding_db
    source_marker = str(uuid.uuid4())
    old_declaration = {
        "provider": "primary",
        "proxmox_node": "synthetic-node",
        "proxmox_vm_id": 2003,
        "connection_id": "legacy-cid",
        "certificate_policy": "TEST_DEDICATED_EXCEPTION",
    }
    source = RegistrationSource(
        state="ACTIVE", marker=source_marker, declared=(old_declaration,)
    )
    with Session(engine) as session:
        operation = _create(session, user_id, pool_id, vm_id=2004)
        reserved_cid = operation.connection_id

    monkeypatch.setattr(
        "app.cli._session_local",
        lambda: sessionmaker(bind=engine, expire_on_commit=False),
    )
    monkeypatch.setattr(
        "app.cli._fresh_onboarding_pve_proof",
        lambda _session, _operation_id, result: {
            **result,
            "pve_selection_marker": "a" * 64,
        },
    )
    monkeypatch.setattr("app.cli._read_onboarding_stdin", lambda: {})
    monkeypatch.setattr("app.workspaces.registration.current_source", lambda: source)
    exit_code = resource_onboarding_command("authorize", str(operation.id))
    response = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    assert response["result"] == "PASS"
    projected = response["operation"]
    assert projected["connection_id"] == reserved_cid
    assert projected["source_version_marker"] == source_marker
    target = next(
        item
        for item in projected["declarations"]
        if item["proxmox_node"] == "synthetic-node" and item["proxmox_vm_id"] == 2004
    )
    assert target["connection_id"] == reserved_cid
    assert target["connection_id"] != old_declaration["connection_id"]
    with Session(engine) as session:
        stored = session.get(ResourceOnboardingOperation, operation.id)
        assert stored is not None
        assert stored.connection_id == reserved_cid
        assert stored.source_version_marker == source_marker


def test_cli_authorize_preflight_is_read_only_and_rechecks_target(
    onboarding_db, monkeypatch, capsys
):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        operation = _create(session, user_id, pool_id, vm_id=2005)
        operation_id = operation.id

    monkeypatch.setattr(
        "app.cli._session_local",
        lambda: sessionmaker(bind=engine, expire_on_commit=False),
    )
    monkeypatch.setattr(
        "app.cli._fresh_onboarding_pve_proof",
        lambda _session, _operation_id, result: {
            **result,
            "pve_selection_marker": "a" * 64,
        },
    )
    monkeypatch.setattr("app.cli._read_onboarding_stdin", lambda: {"preflight": True})
    exit_code = resource_onboarding_command("authorize", str(operation_id))
    response = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    assert response["operation"]["id"] == str(operation_id)
    assert response["preflight"] == {
        "operation_id": str(operation_id),
        "actor_active": True,
        "mode": "CREATE",
        "reservation": True,
        "fresh_target": True,
    }
    with Session(engine) as session:
        stored = session.get(ResourceOnboardingOperation, operation_id)
        assert stored is not None
        assert stored.status == ResourceOnboardingStatus.AWAITING_INPUT
        assert stored.credentials_received is False
        assert stored.last_host_sequence == 0


def test_cli_authorize_does_not_regress_in_progress_operation_or_reread_source(
    onboarding_db, monkeypatch, capsys
):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        operation = _create(session, user_id, pool_id, vm_id=2006)
        operation.credentials_received = True
        session.commit()
        report_operation(
            session,
            operation_id=operation.id,
            sequence=1,
            status="APPLYING",
            stage="STAGING",
        )
        operation_id = operation.id

    monkeypatch.setattr(
        "app.cli._session_local",
        lambda: sessionmaker(bind=engine, expire_on_commit=False),
    )
    monkeypatch.setattr("app.cli._read_onboarding_stdin", lambda: {})

    def unexpected_source_read():
        raise AssertionError("in-progress authorize must retain root declarations")

    monkeypatch.setattr("app.workspaces.registration.current_source", unexpected_source_read)
    exit_code = resource_onboarding_command("authorize", str(operation_id))
    response = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    assert response["result"] == "PASS"
    assert response["operation"]["status"] == "APPLYING"
    assert response["operation"]["last_host_sequence"] == 1


@pytest.mark.parametrize(
    ("source_case", "expected_code"),
    [
        ("approved", "REGISTRATION_CONFLICT"),
        ("missing", "CATALOG_OPTION_SOURCE_UNAVAILABLE"),
        ("empty", "CATALOG_OPTION_SOURCE_UNAVAILABLE"),
        ("staged", "CATALOG_OPTION_SOURCE_UNAVAILABLE"),
        ("disabled", "CATALOG_OPTION_SOURCE_UNAVAILABLE"),
    ],
)
def test_api_create_checks_approved_source_before_reservation(
    local_context, monkeypatch, source_case, expected_code
):
    client, session, _admin = local_context
    source = RegistrationSource(
        state="STAGED" if source_case == "staged" else "ACTIVE",
        marker=str(uuid.uuid4()),
        declared=({
            "provider": "primary",
            "proxmox_node": "api-node",
            "proxmox_vm_id": 6789 if source_case == "approved" else 7890,
            "connection_id": "existing-approved-cid",
            "certificate_policy": "COMPANY_TEST_VM_EXCEPTION",
        },),
    )
    source_json = {"missing": None, "empty": ""}.get(source_case, _registration_json(source))
    settings = Settings(
        database_url=SecretStr("sqlite://"),
        resource_onboarding_enabled=True,
        resource_onboarding_socket_path="/run/fe013d/onboarding.sock",
        registration_enabled=source_case not in {"missing", "empty", "disabled"},
        registration_source_json=source_json,
        company_test_rdp_certificate_exception_enabled=True,
    )
    client.app.dependency_overrides[get_settings] = lambda: settings
    login = client.post("/api/v1/auth/local/login", json={
        "username": "admin", "password": "Admin-Password-123!",
    })
    assert login.status_code == 200
    pool = WorkspacePool(
        id=uuid.uuid4() if source_case == "approved" else WINDOWS_ASSET_INVENTORY_POOL_ID,
        name="API source check pool",
        compatibility_key="rdp-default",
    )
    session.add(pool)
    session.commit()
    original_fence = session.get(GuacamoleMaintenanceFence, "GLOBAL")
    original_generation = original_fence.generation if original_fence is not None else None
    monkeypatch.setattr(
        "app.api.resource_onboarding.OnboardingRpcClient",
        lambda _settings: pytest.fail("rejected CREATE must not reach the host worker"),
    )
    result = client.post("/api/v1/admin/resource-onboarding/operations", json={
        "operation_key": str(uuid.uuid4()),
        "mode": "CREATE",
        "proxmox_node": "api-node",
        "proxmox_vm_id": 6789,
        "pve_selection_marker": "b" * 64,
        "pool_id": str(pool.id),
        "credentials": {"hostname": "synthetic-host", "port": 3389,
                        "username": "synthetic-user", "password": "synthetic-password",
                        "domain": None},
    })
    assert result.status_code == 409, result.text
    assert result.json()["error"]["code"] == expected_code
    assert "synthetic-password" not in result.text
    session.expire_all()
    assert session.scalars(select(ResourceOnboardingOperation)).all() == []
    assert session.scalars(select(WorkspaceInstance)).all() == []
    fence = session.get(GuacamoleMaintenanceFence, "GLOBAL")
    if original_generation is None:
        assert fence is None
    else:
        assert fence is not None and fence.phase == "IDLE" and fence.holder_operation_id is None
        assert fence.generation == original_generation


def test_api_auth_csrf_secret_redaction_and_rpc_lost_return_recovery(local_context, monkeypatch):
    client, session, _admin = local_context
    application = client.app
    settings = Settings(
        database_url=SecretStr("sqlite://"),
        resource_onboarding_enabled=True,
        resource_onboarding_socket_path="/run/fe013d/onboarding.sock",
    )
    application.dependency_overrides[get_settings] = lambda: settings

    capabilities = client.get("/api/v1/admin/resource-onboarding/capabilities")
    assert capabilities.status_code == 401
    login = client.post(
        "/api/v1/auth/local/login",
        json={"username": "admin", "password": "Admin-Password-123!"},
    )
    assert login.status_code == 200
    capabilities = client.get("/api/v1/admin/resource-onboarding/capabilities")
    assert capabilities.status_code == 200
    assert capabilities.json()["available"] is False

    pool = WorkspacePool(
        id=uuid.uuid4(),
        name="API synthetic pool",
        compatibility_key="rdp-default",
        enabled=True,
    )
    session.add(pool)
    session.commit()
    operation_key = str(uuid.uuid4())
    payload = {
        "operation_key": operation_key,
        "mode": "CREATE",
        "proxmox_node": "api-node",
        "proxmox_vm_id": 6789,
        "pve_selection_marker": "b" * 64,
        "pool_id": str(pool.id),
        "credentials": {
            "hostname": "api-target",
            "port": 3389,
            "username": "api-user",
            "password": "api-secret-value",
            "domain": None,
        },
    }
    csrf = client.post(
        "/api/v1/admin/resource-onboarding/operations",
        json=payload,
        headers={"Origin": "https://evil.invalid"},
    )
    assert csrf.status_code == 403
    assert "api-secret-value" not in csrf.text

    class LostReturnRpc:
        enabled = True

        def __init__(self, _settings):
            self.submit_calls = 0

        def submit(self, _operation_id, _credentials):
            self.submit_calls += 1
            if self.submit_calls == 1:
                raise OnboardingRpcError("HOST_UNAVAILABLE")
            return {
                "operation_id": str(_operation_id),
                "status": "QUEUED",
                "stage": "ACCEPTED",
                "reason_code": "NONE",
                "sequence": 1,
                "credentials_received": True,
            }

        def status(self, _operation_id):
            raise OnboardingRpcError("HOST_UNAVAILABLE")

        def confirm(self, _operation_id):
            raise OnboardingRpcError("HOST_UNAVAILABLE")

    rpc = LostReturnRpc(settings)
    monkeypatch.setattr("app.api.resource_onboarding.OnboardingRpcClient", lambda _s: rpc)
    first = client.post("/api/v1/admin/resource-onboarding/operations", json=payload)
    assert first.status_code == 202
    first_body = first.json()
    operation_id = first_body["id"]
    assert first_body["status"] == "AWAITING_INPUT"
    assert first_body["reason_code"] == "HOST_UNAVAILABLE"
    assert "api-secret-value" not in first.text

    settings.registration_source_json = _registration_json(RegistrationSource(
        state="ACTIVE", marker=str(uuid.uuid4()), declared=({
            "provider": "primary", "proxmox_node": "api-node", "proxmox_vm_id": 6789,
            "connection_id": "approved-after-first-request", "certificate_policy": "STRICT",
        },),
    ))
    second = client.post("/api/v1/admin/resource-onboarding/operations", json=payload)
    assert second.status_code == 202
    assert second.json()["id"] == operation_id
    assert second.json()["credentials_received"] is True
    assert "api-secret-value" not in second.text

    status = client.get(f"/api/v1/admin/resource-onboarding/operations/{operation_id}")
    assert status.status_code == 200
    assert status.json()["backend_reachable"] is False
    assert "api-secret-value" not in status.text

    confirm = client.post(
        f"/api/v1/admin/resource-onboarding/operations/{operation_id}/confirm"
    )
    assert confirm.status_code == 200
    assert confirm.json()["reason_code"] == "HOST_UNAVAILABLE"
    assert "api-secret-value" not in confirm.text


def test_maintenance_fence_blocks_new_activity_and_exact_reservation(onboarding_db):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        operation = _create(session, user_id, pool_id)
        operation.credentials_received = True
        session.commit()
        begin_maintenance(session, operation_id=operation.id)
        with pytest.raises(AppError) as blocked:
            assert_new_activity_allowed(session)
        assert blocked.value.code == "WORKSPACE_CONFIGURATION_MAINTENANCE"

    with Session(engine) as session:
        with pytest.raises(AppError) as conflict:
            _create(session, user_id, pool_id)
        assert conflict.value.code == "TARGET_RESERVATION_CONFLICT"


def test_idle_fence_still_blocks_reserved_patch_and_raw_target(onboarding_db):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        operation = _create(session, user_id, pool_id, vm_id=1241)
        with pytest.raises(AppError) as patch_blocked:
            assert_new_activity_allowed(
                session,
                target_instance_id=operation.instance_id,
                proxmox_node=operation.proxmox_node,
                proxmox_vm_id=operation.proxmox_vm_id,
                connection_id=operation.connection_id,
            )
        # CREATE reservations are keyed by VM/CID; an external PATCH with no
        # instance_id still has the same target identity and must be blocked.
        assert patch_blocked.value.code == "RESOURCE_ONBOARDING_IN_PROGRESS"
        assert_new_activity_allowed(
            session,
            proxmox_node="different-node",
            proxmox_vm_id=1242,
            connection_id="different-cid",
        )

        instance = WorkspaceInstance(
            id=uuid.uuid4(),
            pool_id=pool_id,
            proxmox_node=operation.proxmox_node,
            proxmox_vm_id=operation.proxmox_vm_id,
            vm_name="Reserved patch target",
            compatibility_key="rdp-default",
            guacamole_connection_id=operation.connection_id,
            status=WorkspaceInstanceStatus.MAINTENANCE,
        )
        session.add(instance)
        session.commit()
        from types import SimpleNamespace
        from app.api.workspaces import WorkspaceInstancePatch, update_workspace_instance

        with pytest.raises(AppError) as patch_blocked:
            update_workspace_instance(
                WorkspaceInstancePatch(vm_name="must-not-change"),
                instance_id=instance.id,
                request=SimpleNamespace(client=SimpleNamespace(host="testclient")),
                session=session,
                admin=session.get(User, user_id),
            )
        assert patch_blocked.value.code == "RESOURCE_ONBOARDING_IN_PROGRESS"
        session.rollback()
        assert session.get(WorkspaceInstance, instance.id).vm_name == "Reserved patch target"


def test_forced_password_change_cannot_start_effect(onboarding_db):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        operation = _create(session, user_id, pool_id, vm_id=1243)
        session.add(
            LocalCredential(
                user_id=user_id,
                username="synthetic-admin",
                password_hash="synthetic-unused-hash",
                password_must_change=True,
            )
        )
        operation.credentials_received = True
        session.commit()
        with pytest.raises(AppError) as denied:
            begin_maintenance(session, operation_id=operation.id)
        assert denied.value.code == "ACTOR_NOT_AUTHORIZED"


@pytest.mark.parametrize("fact", ("slot", "transfer", "revoke"))
def test_maintenance_blocks_residual_slot_transfer_and_revoke(onboarding_db, fact):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        environment = RemoteEnvironment(
            id=uuid.uuid4(),
            hospital_id=session.scalar(select(Hospital.id)),
            name=f"Residual fact {fact}",
            environment_type=EnvironmentType.TEST,
            workspace_policy=WorkspacePolicy.POOL,
            workspace_pool_id=pool_id,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        instance = WorkspaceInstance(
            id=uuid.uuid4(),
            pool_id=pool_id,
            proxmox_node=f"residual-{fact}",
            proxmox_vm_id=12_500 + (0 if fact == "slot" else 1),
            vm_name=f"Residual {fact}",
            compatibility_key="rdp-default",
            status=WorkspaceInstanceStatus.AVAILABLE,
            guacamole_connection_id=f"residual-{fact}-cid",
        )
        lease = WorkspaceLease(
            id=uuid.uuid4(),
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=user_id,
            status=WorkspaceLeaseStatus.RELEASED,
            started_at=utcnow(),
            expected_end_at=utcnow(),
            released_at=utcnow(),
        )
        session.add_all([environment, instance, lease])
        session.flush()
        if fact == "slot":
            session.add(WorkspaceLeaseSlot(workspace_instance_id=instance.id, lease_id=lease.id))
        elif fact == "transfer":
            session.add(
                FileTransferRecord(
                    transfer_id=str(uuid.uuid4()),
                    lease_id=lease.id,
                    operator_id=user_id,
                    direction="UPLOAD",
                    extension="txt",
                    file_name_digest="a" * 64,
                    reason_code="NONE",
                    status=TransferStatus.STARTED,
                )
            )
        else:
            session.add(
                GuacamoleRevokeOutbox(
                    lease_id=lease.id,
                    launch_reference=f"residual-{fact}",
                    reason="LEASE_RELEASED",
                    status="RETRYABLE",
                    required_for_release=True,
                    release_generation=1,
                )
            )
        session.commit()
        operation = _create(session, user_id, pool_id, vm_id=12_600)
        operation.credentials_received = True
        session.commit()
        operation, fence = begin_maintenance(session, operation_id=operation.id)
        assert operation.status == ResourceOnboardingStatus.WAITING_FOR_IDLE
        assert fence.phase == "IDLE"


def test_terminal_historical_required_revoke_does_not_block_new_maintenance(onboarding_db):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        environment = RemoteEnvironment(
            id=uuid.uuid4(),
            hospital_id=session.scalar(select(Hospital.id)),
            name="Historical revoke environment",
            environment_type=EnvironmentType.TEST,
            workspace_policy=WorkspacePolicy.POOL,
            workspace_pool_id=pool_id,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        instance = WorkspaceInstance(
            id=uuid.uuid4(),
            pool_id=pool_id,
            proxmox_node="historical-revoke-node",
            proxmox_vm_id=12_701,
            vm_name="Historical revoke VM",
            compatibility_key="rdp-default",
            status=WorkspaceInstanceStatus.AVAILABLE,
            guacamole_connection_id="historical-revoke-cid",
        )
        lease = WorkspaceLease(
            id=uuid.uuid4(),
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=user_id,
            status=WorkspaceLeaseStatus.RELEASED,
            started_at=utcnow(),
            expected_end_at=utcnow(),
            released_at=utcnow(),
            release_generation=2,
        )
        session.add_all([environment, instance, lease])
        session.flush()
        session.add(
            GuacamoleRevokeOutbox(
                lease_id=lease.id,
                launch_reference="historical-revoke-terminal",
                reason="LEASE_RELEASED",
                status="SUCCEEDED",
                required_for_release=True,
                release_generation=1,
            )
        )
        session.commit()
        operation = _create(session, user_id, pool_id, vm_id=12_702)
        operation.credentials_received = True
        session.commit()
        operation, fence = begin_maintenance(session, operation_id=operation.id)
        assert operation.status == ResourceOnboardingStatus.APPLYING
        assert fence.holder_operation_id == operation.id


def test_unknown_activity_enum_fails_closed_as_waiting_not_lookup_error(onboarding_db):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        environment = RemoteEnvironment(
            id=uuid.uuid4(),
            hospital_id=session.scalar(select(Hospital.id)),
            name="Unknown activity environment",
            environment_type=EnvironmentType.TEST,
            workspace_policy=WorkspacePolicy.POOL,
            workspace_pool_id=pool_id,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        instance = WorkspaceInstance(
            id=uuid.uuid4(),
            pool_id=pool_id,
            proxmox_node="unknown-activity-node",
            proxmox_vm_id=12_703,
            vm_name="Unknown activity VM",
            compatibility_key="rdp-default",
            status=WorkspaceInstanceStatus.AVAILABLE,
            guacamole_connection_id="unknown-activity-cid",
        )
        lease = WorkspaceLease(
            id=uuid.uuid4(),
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=user_id,
            status=WorkspaceLeaseStatus.RELEASED,
            started_at=utcnow(),
            expected_end_at=utcnow(),
            released_at=utcnow(),
        )
        session.add_all([environment, instance, lease])
        session.commit()
        # SQLite's generated Enum CHECK is disabled only for this malformed
        # import simulation.  Production MySQL importer/legacy rows can carry
        # an unknown value; the domain must return a bounded wait state.
        session.connection().exec_driver_sql("PRAGMA ignore_check_constraints=ON")
        session.connection().exec_driver_sql(
            "UPDATE workspace_leases SET status='IMPORTED_UNKNOWN' WHERE id=?",
            (lease.id.bytes,),
        )
        session.commit()
        operation = _create(session, user_id, pool_id, vm_id=12_704)
        operation.credentials_received = True
        session.commit()
        operation, fence = begin_maintenance(session, operation_id=operation.id)
        assert operation.status == ResourceOnboardingStatus.WAITING_FOR_IDLE
        assert operation.reason_code == "WAITING_FOR_IDLE"
        assert fence.phase == "IDLE"


def test_revoked_actor_can_only_finish_registered_effect(onboarding_db):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        operation = _create(session, user_id, pool_id, vm_id=1244)
        operation.credentials_received = True
        session.commit()
        operation, fence = begin_maintenance(session, operation_id=operation.id)
        operation, fence = complete_registration(
            session,
            operation_id=operation.id,
            generation=fence.generation,
            result={
                "connection_id": operation.connection_id,
                "source_version_marker": "11111111-2222-4333-8444-555555555555",
                "vm_name": "Revoked actor VM",
            },
        )
        actor = session.get(User, user_id)
        assert actor is not None
        actor.role = UserRole.OPERATOR
        session.commit()
        completed, fence = end_maintenance(
            session,
            operation_id=operation.id,
            generation=fence.generation,
        )
        assert completed.status == ResourceOnboardingStatus.COMPLETED
        assert fence.phase == "IDLE"


def test_host_sequence_is_monotonic_and_replay_safe(onboarding_db):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        operation = _create(session, user_id, pool_id)
        operation.credentials_received = True
        session.commit()
        report_operation(
            session,
            operation_id=operation.id,
            sequence=4,
            status="APPLYING",
            stage="STAGING",
        )
        replay = report_operation(
            session,
            operation_id=operation.id,
            sequence=3,
            status="QUEUED",
            stage="ACCEPTED",
        )
        assert replay.last_host_sequence == 4
        assert replay.status == ResourceOnboardingStatus.APPLYING


def test_credentials_contract_rejects_bool_port_and_secret_control_chars():
    with pytest.raises(ValueError):
        CreateCredentials(
            hostname="target",
            port=True,
            username="admin",
            password="secret",
            domain=None,
        )
    with pytest.raises(ValueError):
        CreateCredentials(
            hostname="target",
            port=3389,
            username="admin",
            password="secret\nvalue",
            domain=None,
        )
    with pytest.raises(ValueError):
        ResourceOnboardingCreateRequest(
            operation_key=str(uuid.uuid4()),
            mode="CREATE",
            proxmox_node="node",
            proxmox_vm_id=1,
            pve_selection_marker="a" * 64,
            pool_id=str(uuid.uuid4()),
            compatibility_key="rdp-default",
            credentials={
                "hostname": "target",
                "port": 3389,
                "username": "admin",
                "password": "secret",
                "domain": None,
                "unexpected": "reject",
            },
        )
