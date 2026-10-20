"""Focused FE-013D company test certificate-policy coverage.

These tests use an isolated SQLite database and value-free declarations. They
cover the typed setting, source identity, API/root projection, durable audit
binding, pool/dedicated policy admission, and revoked-setting completion seam.
"""

from __future__ import annotations

import json
import io
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.resource_onboarding import (
    CreateCredentials,
    ResourceOnboardingCapabilitiesResponse,
    ResourceOnboardingCreateRequest,
    _root_policy_matches,
    _trusted_policy_projection,
)
from app.api.errors import AppError
from app.cli import resource_onboarding_command
from app.core.config import Settings
from app.db.base import Base
from app.db.models import (
    AuditLog,
    EnvironmentType,
    Hospital,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    ResourceOnboardingMode,
    ResourceOnboardingOperation,
    ResourceOnboardingStage,
    ResourceOnboardingStatus,
    User,
    UserRole,
    UserStatus,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspacePool,
    WorkspacePolicy,
)
from app.onboarding_contract import CERTIFICATE_EXCEPTION_APPROVAL
from app.p2_003e_readiness import validate_catalog
from app.registration_source import RegistrationSource, SourceError, configuration_identity
from app.workspaces.onboarding import (
    authorization_projection,
    begin_maintenance,
    complete_registration,
    create_operation,
    end_maintenance,
    freeze_authorization,
)
from app.workspaces.registration import (
    admission_reason,
    current_source,
    validate_final_registration_policy,
)

TOOLS_ROOT = Path(__file__).resolve().parents[2] / "tools"
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from runtime_release.onboarding import (  # noqa: E402
    ExecutionContext,
    FixedDomainCli,
    JobStore,
    ProductionOnboardingAdapter,
)


MARKER = "11111111-2222-4333-8444-555555555555"
NODE = "cert-policy-test-node"
VM_ID = 20_2010
CID = "cert-policy-test-cid"


def _source_raw(policy: str = "COMPANY_TEST_VM_EXCEPTION") -> str:
    return json.dumps(
        {
            "version": 1,
            "state": "ACTIVE",
            "source_version_marker": MARKER,
            "declarations": [
                {
                    "provider": "primary",
                    "proxmox_node": NODE,
                    "proxmox_vm_id": VM_ID,
                    "connection_id": CID,
                    "certificate_policy": policy,
                }
            ],
        },
        separators=(",", ":"),
    )


@pytest.fixture
def cert_db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        user = User(
            id=uuid4(),
            name="Certificate policy admin",
            role=UserRole.ADMIN,
            status=UserStatus.ACTIVE,
        )
        other = User(
            id=uuid4(),
            name="Certificate policy other admin",
            role=UserRole.ADMIN,
            status=UserStatus.ACTIVE,
        )
        hospital = Hospital(
            id=uuid4(),
            external_hospital_id=f"cert-policy-hospital-{uuid4().hex}",
            feishu_record_id=f"cert-policy-record-{uuid4().hex}",
            name="Certificate policy test hospital",
        )
        pool = WorkspacePool(
            id=uuid4(),
            name=f"Certificate policy pool {uuid4().hex}",
            compatibility_key="cert-policy-compatibility",
            enabled=True,
        )
        environment = RemoteEnvironment(
            id=uuid4(),
            hospital_id=hospital.id,
            name=f"Certificate policy test environment {uuid4().hex}",
            environment_type=EnvironmentType.TEST,
            workspace_policy=WorkspacePolicy.POOL,
            workspace_pool_id=pool.id,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        session.add_all([user, other, hospital, pool, environment])
        session.commit()
        ids = (user.id, other.id, pool.id, environment.id)
    try:
        yield engine, ids
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def _settings(*, enabled: bool, source: str | None = None) -> Settings:
    return Settings(
        database_url=SecretStr("sqlite://"),
        registration_source_json=source,
        registration_enabled=source is not None,
        company_test_rdp_certificate_exception_enabled=enabled,
    )


def _root_authorize_without_acceptance(
    *,
    tmp_path: Path,
    factory: sessionmaker[Session],
    operation_id,
    source: RegistrationSource,
    initial_settings: Settings | None = None,
    settings: Settings,
    monkeypatch,
) -> tuple[dict[str, object], dict[str, object], JobStore]:
    """Bridge a real legacy root JobStore job through ProductionAdapter._authorized."""

    credentials = {
        "hostname": "synthetic.invalid",
        "port": 3389,
        "username": "Administrator",
        "password": "synthetic-password",
        "domain": None,
    }
    if initial_settings is not None:
        monkeypatch.setattr("app.cli.get_settings", lambda: initial_settings)
        monkeypatch.setattr("app.workspaces.registration.get_settings", lambda: initial_settings)
    store = JobStore(tmp_path / "jobs", require_root=False)
    job, replay = store.create_or_replay(str(operation_id), credentials, frozen_policy=None)
    assert replay is False
    assert not {
        "certificate_policy",
        "certificate_exception_approval",
        "company_test_rdp_certificate_exception_enabled",
        "source_version_marker",
        "configuration_identity",
    } & set(job)

    monkeypatch.setattr("app.cli._session_local", lambda: factory)
    monkeypatch.setattr("app.cli.get_settings", lambda: settings)
    monkeypatch.setattr("app.workspaces.registration.get_settings", lambda: settings)
    with factory() as session:
        operation = session.get(ResourceOnboardingOperation, operation_id)
        assert operation is not None
        pve_marker = operation.pve_selection_marker
    monkeypatch.setattr(
        "app.cli._fresh_onboarding_pve_proof",
        lambda _session, _operation_id, result: {
            **result,
            "pve_selection_marker": pve_marker,
        },
    )

    def runner(argv, *, input, stdout, stderr, timeout, check):
        del stdout, stderr, timeout, check
        action = argv[-3]
        invoked_operation_id = argv[-1]
        old_in, old_out, old_err = sys.stdin, sys.stdout, sys.stderr
        captured_out, captured_err = io.StringIO(), io.StringIO()
        sys.stdin = io.TextIOWrapper(io.BytesIO(input))
        sys.stdout, sys.stderr = captured_out, captured_err
        try:
            code = resource_onboarding_command(action, invoked_operation_id)
        finally:
            sys.stdin, sys.stdout, sys.stderr = old_in, old_out, old_err
        return SimpleNamespace(
            returncode=code,
            stdout=captured_out.getvalue().encode(),
            stderr=captured_err.getvalue().encode(),
        )

    workflow = SimpleNamespace(
        current_declarations=lambda: [dict(item) for item in source.declared]
    )
    adapter = ProductionOnboardingAdapter(
        runtime_root=tmp_path,
        environment="synthetic",
        source_commit="a" * 40,
        catalog_path=tmp_path / "catalog.properties",
        cli=FixedDomainCli(container_id="a" * 64, runner=runner),
        config_workflow=workflow,
    )
    authorized = adapter._authorized(
        str(operation_id), ExecutionContext(store, str(operation_id))
    )
    return authorized, store.load_job(str(operation_id)), store


def test_typed_company_setting_rejects_permissive_values(monkeypatch):
    monkeypatch.setenv("APP_COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_ENABLED", "true")
    assert Settings(database_url=SecretStr("sqlite://")).company_test_rdp_certificate_exception_enabled is True
    for value in ("1", "yes", "on", "TRUE", "False"):
        monkeypatch.setenv("APP_COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_ENABLED", value)
        with pytest.raises(ValidationError):
            Settings(database_url=SecretStr("sqlite://"))


def test_new_source_policy_and_identity_fail_closed_on_bad_inputs():
    enabled = _settings(enabled=True, source=_source_raw())
    source = current_source(enabled)
    assert source.declared[0]["certificate_policy"] == "COMPANY_TEST_VM_EXCEPTION"
    disabled_source = current_source(_settings(enabled=False, source=_source_raw()))
    # Source parsing remains readable after revocation; selected new effects
    # fail closed at assignment/admission boundaries instead of invalidating
    # unrelated historical STRICT declarations.
    assert disabled_source.declared[0]["certificate_policy"] == "COMPANY_TEST_VM_EXCEPTION"
    assert configuration_identity(MARKER, True)
    with pytest.raises(SourceError):
        configuration_identity(MARKER, "false")
    with pytest.raises(SourceError):
        configuration_identity(str(uuid4()).upper(), True)


def test_api_root_projection_is_effective_and_fails_closed_on_mismatch():
    settings = _settings(enabled=True, source=_source_raw())
    expected = _trusted_policy_projection(settings)
    assert expected["certificate_policy"] == "COMPANY_TEST_VM_EXCEPTION"
    assert expected["certificate_exception_approval"] == CERTIFICATE_EXCEPTION_APPROVAL
    assert _root_policy_matches(
        settings,
        {
            "certificate_policy": "COMPANY_TEST_VM_EXCEPTION",
            "certificate_exception_approval": CERTIFICATE_EXCEPTION_APPROVAL,
            "company_test_rdp_certificate_exception_enabled": True,
            "source_version_marker": MARKER,
            "configuration_identity": expected["configuration_identity"],
        },
        expected,
    )
    assert not _root_policy_matches(
        settings,
        {
            "certificate_policy": "STRICT",
            "certificate_exception_approval": None,
            "company_test_rdp_certificate_exception_enabled": False,
        },
        expected,
    )
    public = ResourceOnboardingCapabilitiesResponse(
        ready=False,
        available=False,
        available_modes=[],
        modes=[],
        certificate_policy="STRICT",
        certificate_exception_approval=None,
        rpc_version=1,
        reason_code="HOST_UNAVAILABLE",
    )
    assert "source_version_marker" not in public.model_dump()
    with pytest.raises(ValidationError):
        ResourceOnboardingCapabilitiesResponse.model_validate(
            {**public.model_dump(), "source_version_marker": MARKER}
        )


def test_api_request_forbids_client_policy_and_approval_fields():
    payload = {
        "operation_key": str(uuid4()),
        "mode": "CREATE",
        "proxmox_node": NODE,
        "proxmox_vm_id": VM_ID,
        "pve_selection_marker": "a" * 64,
        "pool_id": str(uuid4()),
        "credentials": {
            "hostname": "redacted-host",
            "port": 3389,
            "username": "controlled-user",
            "password": "redacted-password",
            "domain": None,
        },
        "certificate_policy": "COMPANY_TEST_VM_EXCEPTION",
        "certificate_exception_approval": CERTIFICATE_EXCEPTION_APPROVAL,
    }
    with pytest.raises(ValidationError):
        ResourceOnboardingCreateRequest.model_validate(payload)
    assert CreateCredentials(
        hostname="redacted-host",
        port=3389,
        username="controlled-user",
        password=SecretStr("redacted-password"),
        domain=None,
    )


def test_freeze_audit_is_idempotent_and_binds_actor_and_target(cert_db):
    engine, (user_id, other_id, pool_id, _environment_id) = cert_db
    with Session(engine) as session:
        operation = create_operation(
            session,
            actor_user_id=user_id,
            operation_key=uuid4(),
            mode="CREATE",
            proxmox_node=NODE,
            proxmox_vm_id=VM_ID,
            pve_selection_marker="a" * 64,
            pool_id=pool_id,
            dedicated_environment_id=None,
            compatibility_key=None,
            instance_id=None,
            retry_of=None,
        )
        authorization = freeze_authorization(
            session,
            operation_id=operation.id,
            certificate_policy="COMPANY_TEST_VM_EXCEPTION",
            certificate_exception_approval=CERTIFICATE_EXCEPTION_APPROVAL,
            company_test_rdp_certificate_exception_enabled=True,
            source_version_marker=MARKER,
            configuration_identity=configuration_identity(MARKER, True),
        )
        session.commit()
        assert authorization_projection(session, operation) == authorization
        assert len(
            session.scalars(
                select(AuditLog).where(
                    AuditLog.action == "RESOURCE_ONBOARDING_AUTHORIZED",
                    AuditLog.object_id == operation.id,
                )
            ).all()
        ) == 1
        assert freeze_authorization(
            session,
            operation_id=operation.id,
            certificate_policy="COMPANY_TEST_VM_EXCEPTION",
            certificate_exception_approval=CERTIFICATE_EXCEPTION_APPROVAL,
            company_test_rdp_certificate_exception_enabled=True,
            source_version_marker=MARKER,
            configuration_identity=configuration_identity(MARKER, True),
        ) == authorization
        session.commit()
        operation.proxmox_vm_id += 1
        session.commit()
        with pytest.raises(AppError) as target:
            freeze_authorization(
                session,
                operation_id=operation.id,
                certificate_policy="COMPANY_TEST_VM_EXCEPTION",
                certificate_exception_approval=CERTIFICATE_EXCEPTION_APPROVAL,
                company_test_rdp_certificate_exception_enabled=True,
                source_version_marker=MARKER,
                configuration_identity=configuration_identity(MARKER, True),
            )
        assert target.value.code == "TARGET_CHANGED"
        session.rollback()
        operation.proxmox_vm_id = VM_ID
        operation.actor_user_id = other_id
        session.commit()
        with pytest.raises(AppError) as actor:
            authorization_projection(session, operation)
        assert actor.value.code == "TARGET_CHANGED"


def test_policy_allows_pool_and_completed_effect_after_setting_revocation(cert_db):
    engine, (_user_id, _other_id, pool_id, _environment_id) = cert_db
    enabled = _settings(enabled=True)
    revoked = _settings(enabled=False)
    with Session(engine) as session:
        assert validate_final_registration_policy(
            session,
            proxmox_node=NODE,
            proxmox_vm_id=VM_ID,
            connection_id=CID,
            source_version_marker=MARKER,
            pool_id=pool_id,
            dedicated_environment_id=None,
            compatibility_key="cert-policy-compatibility",
            certificate_policy="COMPANY_TEST_VM_EXCEPTION",
            certificate_exception_approval=CERTIFICATE_EXCEPTION_APPROVAL,
            settings=enabled,
        ) is None
        with pytest.raises(AppError) as revoked_error:
            validate_final_registration_policy(
                session,
                proxmox_node=NODE,
                proxmox_vm_id=VM_ID,
                connection_id=CID,
                source_version_marker=MARKER,
                pool_id=pool_id,
                dedicated_environment_id=None,
                compatibility_key="cert-policy-compatibility",
                certificate_policy="COMPANY_TEST_VM_EXCEPTION",
                certificate_exception_approval=CERTIFICATE_EXCEPTION_APPROVAL,
                settings=revoked,
            )
        assert revoked_error.value.code == "TARGET_CHANGED"
        with pytest.raises(AppError) as wrong_ref:
            validate_final_registration_policy(
                session,
                proxmox_node=NODE,
                proxmox_vm_id=VM_ID,
                connection_id=CID,
                source_version_marker=MARKER,
                pool_id=pool_id,
                dedicated_environment_id=None,
                compatibility_key="cert-policy-compatibility",
                certificate_policy="COMPANY_TEST_VM_EXCEPTION",
                certificate_exception_approval="WRONG-REF",
                settings=revoked,
            )
        assert wrong_ref.value.code == "SOURCE_CHANGED"


def test_frozen_policy_allows_own_active_source_marker_transition(cert_db, monkeypatch):
    engine, (user_id, _other_id, pool_id, _environment_id) = cert_db
    marker_a = MARKER
    marker_b = "22222222-3333-4444-8555-666666666666"
    with Session(engine) as session:
        operation = create_operation(
            session,
            actor_user_id=user_id,
            operation_key=uuid4(),
            mode="CREATE",
            proxmox_node=NODE,
            proxmox_vm_id=VM_ID + 20,
            pve_selection_marker="c" * 64,
            pool_id=pool_id,
            dedicated_environment_id=None,
            compatibility_key=None,
            instance_id=None,
            retry_of=None,
        )
        operation.credentials_received = True
        session.commit()
        source_b = RegistrationSource(
            state="ACTIVE",
            marker=marker_b,
            declared=(
                {
                    "provider": "primary",
                    "proxmox_node": NODE,
                    "proxmox_vm_id": VM_ID + 20,
                    "connection_id": operation.connection_id,
                    "certificate_policy": "STRICT",
                },
            ),
        )
        freeze_authorization(
            session,
            operation_id=operation.id,
            certificate_policy="STRICT",
            certificate_exception_approval=None,
            company_test_rdp_certificate_exception_enabled=False,
            source_version_marker=marker_a,
            configuration_identity=configuration_identity(marker_a, False),
        )
        session.commit()
        operation, fence = begin_maintenance(session, operation_id=operation.id)
        monkeypatch.setattr("app.workspaces.registration.current_source", lambda: source_b)
        operation, _ = complete_registration(
            session,
            operation_id=operation.id,
            generation=fence.generation,
            result={
                "connection_id": operation.connection_id,
                "source_version_marker": marker_b,
                "vm_name": "Transition VM",
            },
        )
        assert operation.stage.value == "REGISTERED"
        end_maintenance(session, operation_id=operation.id, generation=fence.generation)


def test_revoked_company_policy_rejects_new_complete_without_db_result(cert_db, monkeypatch):
    engine, (user_id, _other_id, pool_id, _environment_id) = cert_db
    revoked = _settings(enabled=False)
    with Session(engine) as session:
        operation = create_operation(
            session,
            actor_user_id=user_id,
            operation_key=uuid4(),
            mode="CREATE",
            proxmox_node=NODE,
            proxmox_vm_id=VM_ID + 30,
            pve_selection_marker="d" * 64,
            pool_id=pool_id,
            dedicated_environment_id=None,
            compatibility_key=None,
            instance_id=None,
            retry_of=None,
        )
        operation.credentials_received = True
        session.commit()
        freeze_authorization(
            session,
            operation_id=operation.id,
            certificate_policy="COMPANY_TEST_VM_EXCEPTION",
            certificate_exception_approval=CERTIFICATE_EXCEPTION_APPROVAL,
            company_test_rdp_certificate_exception_enabled=True,
            source_version_marker=MARKER,
            configuration_identity=configuration_identity(MARKER, True),
        )
        session.commit()
        operation, fence = begin_maintenance(session, operation_id=operation.id)
        source = RegistrationSource(
            state="ACTIVE",
            marker=MARKER,
            declared=(
                {
                    "provider": "primary",
                    "proxmox_node": operation.proxmox_node,
                    "proxmox_vm_id": operation.proxmox_vm_id,
                    "connection_id": operation.connection_id,
                    "certificate_policy": "COMPANY_TEST_VM_EXCEPTION",
                },
            ),
        )
        monkeypatch.setattr("app.workspaces.registration.current_source", lambda: source)
        monkeypatch.setattr("app.workspaces.registration.get_settings", lambda: revoked)
        with pytest.raises(AppError) as rejected:
            complete_registration(
                session,
                operation_id=operation.id,
                generation=fence.generation,
                result={
                    "connection_id": operation.connection_id,
                    "source_version_marker": MARKER,
                    "vm_name": "Revoked new VM",
                },
            )
        assert rejected.value.code == "TARGET_CHANGED"
        session.rollback()
        stored = session.get(type(operation), operation.id)
        assert stored is not None
        assert stored.result_instance_id is None
        assert stored.status.value == "APPLYING"
        assert session.scalars(
            select(WorkspaceInstance).where(
                WorkspaceInstance.proxmox_node == operation.proxmox_node,
                WorkspaceInstance.proxmox_vm_id == operation.proxmox_vm_id,
            )
        ).first() is None


def test_registered_witness_can_finish_safely_after_company_revocation(cert_db, monkeypatch):
    engine, (user_id, _other_id, pool_id, _environment_id) = cert_db
    enabled = _settings(enabled=True)
    revoked = _settings(enabled=False)
    with Session(engine) as session:
        operation = create_operation(
            session,
            actor_user_id=user_id,
            operation_key=uuid4(),
            mode="CREATE",
            proxmox_node=NODE,
            proxmox_vm_id=VM_ID + 31,
            pve_selection_marker="e" * 64,
            pool_id=pool_id,
            dedicated_environment_id=None,
            compatibility_key=None,
            instance_id=None,
            retry_of=None,
        )
        operation.credentials_received = True
        session.commit()
        freeze_authorization(
            session,
            operation_id=operation.id,
            certificate_policy="COMPANY_TEST_VM_EXCEPTION",
            certificate_exception_approval=CERTIFICATE_EXCEPTION_APPROVAL,
            company_test_rdp_certificate_exception_enabled=True,
            source_version_marker=MARKER,
            configuration_identity=configuration_identity(MARKER, True),
        )
        session.commit()
        source = RegistrationSource(
            state="ACTIVE",
            marker=MARKER,
            declared=(
                {
                    "provider": "primary",
                    "proxmox_node": operation.proxmox_node,
                    "proxmox_vm_id": operation.proxmox_vm_id,
                    "connection_id": operation.connection_id,
                    "certificate_policy": "COMPANY_TEST_VM_EXCEPTION",
                },
            ),
        )
        monkeypatch.setattr("app.workspaces.registration.current_source", lambda: source)
        monkeypatch.setattr("app.workspaces.registration.get_settings", lambda: enabled)
        operation, fence = begin_maintenance(session, operation_id=operation.id)
        operation, fence = complete_registration(
            session,
            operation_id=operation.id,
            generation=fence.generation,
            result={
                "connection_id": operation.connection_id,
                "source_version_marker": MARKER,
                "vm_name": "Registered before revocation",
            },
        )
        result_instance_id = operation.result_instance_id
        assert result_instance_id is not None
        monkeypatch.setattr("app.workspaces.registration.get_settings", lambda: revoked)
        monkeypatch.setattr(
            "app.workspaces.registration.current_source",
            lambda: (_ for _ in ()).throw(AssertionError("safe witness must not read current source")),
        )
        replayed, replay_fence = complete_registration(
            session,
            operation_id=operation.id,
            generation=fence.generation,
            result={
                "connection_id": operation.connection_id,
                "source_version_marker": MARKER,
                "vm_name": "ignored after registered witness",
            },
        )
        assert replayed.result_instance_id == result_instance_id
        end_maintenance(
            session,
            operation_id=operation.id,
            generation=replay_fence.generation,
            expected_result_instance_id=result_instance_id,
        )
        stored = session.get(type(operation), operation.id)
        assert stored is not None
        assert stored.status.value == "COMPLETED"
        assert stored.active_reservation is None


def test_cli_without_root_acceptance_keeps_awaiting_create_strict_after_flag_turns_on(
    cert_db, monkeypatch, capsys
):
    engine, (user_id, _other_id, pool_id, _environment_id) = cert_db
    settings = _settings(enabled=True, source=_source_raw())
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with Session(engine) as session:
        operation = create_operation(
            session,
            actor_user_id=user_id,
            operation_key=uuid4(),
            mode="CREATE",
            proxmox_node=NODE,
            proxmox_vm_id=VM_ID + 100,
            pve_selection_marker="f" * 64,
            pool_id=pool_id,
            dedicated_environment_id=None,
            compatibility_key=None,
            instance_id=None,
            retry_of=None,
        )
        operation_id = operation.id
        marker = operation.pve_selection_marker
    monkeypatch.setattr("app.cli._session_local", lambda: factory)
    monkeypatch.setattr("app.cli.get_settings", lambda: settings)
    monkeypatch.setattr("app.workspaces.registration.get_settings", lambda: settings)
    monkeypatch.setattr(
        "app.cli._fresh_onboarding_pve_proof",
        lambda _session, _operation_id, result: {
            **result,
            "pve_selection_marker": marker,
        },
    )
    monkeypatch.setattr(
        sys,
        "stdin",
        io.TextIOWrapper(io.BytesIO(b"{}\n")),
    )
    assert resource_onboarding_command("authorize", str(operation_id)) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["authorization"]["certificate_policy"] == "STRICT"
    with Session(engine) as session:
        stored = session.get(ResourceOnboardingOperation, operation_id)
        assert stored is not None
        persisted = authorization_projection(session, stored)
        assert persisted is not None
        assert persisted["certificate_policy"] == "STRICT"


def test_cli_without_root_acceptance_preserves_legacy_test_dedicated_declaration(
    cert_db, monkeypatch, capsys
):
    engine, (user_id, _other_id, _pool_id, _environment_id) = cert_db
    settings = _settings(
        enabled=True,
        source=json.dumps(
            {
                "version": 1,
                "state": "ACTIVE",
                "source_version_marker": MARKER,
                "declarations": [
                    {
                        "provider": "primary",
                        "proxmox_node": "legacy-test-node",
                        "proxmox_vm_id": VM_ID + 101,
                        "connection_id": "legacy-test-cid",
                        "certificate_policy": "TEST_DEDICATED_EXCEPTION",
                    }
                ],
            },
            separators=(",", ":"),
        ),
    )
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with Session(engine) as session:
        hospital = session.scalar(select(Hospital))
        environment = RemoteEnvironment(
            id=uuid4(),
            hospital_id=hospital.id,
            name=f"Legacy test dedicated {uuid4().hex}",
            environment_type=EnvironmentType.TEST,
            workspace_policy=WorkspacePolicy.DEDICATED,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        instance = WorkspaceInstance(
            id=uuid4(),
            dedicated_environment_id=environment.id,
            proxmox_node="legacy-test-node",
            proxmox_vm_id=VM_ID + 101,
            vm_name="Legacy test VM",
            guacamole_connection_id="legacy-test-cid",
            status=WorkspaceInstanceStatus.MAINTENANCE,
        )
        operation = ResourceOnboardingOperation(
            id=uuid4(),
            actor_user_id=user_id,
            operation_key=str(uuid4()),
            mode=ResourceOnboardingMode.CREDENTIAL_UPDATE,
            proxmox_node=instance.proxmox_node,
            proxmox_vm_id=instance.proxmox_vm_id,
            pve_selection_marker="a" * 64,
            source_version_marker=MARKER,
            pool_id=None,
            dedicated_environment_id=environment.id,
            compatibility_key=None,
            instance_id=instance.id,
            active_reservation=True,
            connection_id=instance.guacamole_connection_id,
            metadata_fingerprint="b" * 64,
            status=ResourceOnboardingStatus.AWAITING_INPUT,
            stage=ResourceOnboardingStage.AWAITING_INPUT,
            reason_code="INPUT_REQUIRED",
        )
        session.add_all([environment, instance, operation])
        session.commit()
        operation_id = operation.id
        marker = operation.pve_selection_marker
    monkeypatch.setattr("app.cli._session_local", lambda: factory)
    monkeypatch.setattr("app.cli.get_settings", lambda: settings)
    monkeypatch.setattr("app.workspaces.registration.get_settings", lambda: settings)
    monkeypatch.setattr(
        "app.cli._fresh_onboarding_pve_proof",
        lambda _session, _operation_id, result: {
            **result,
            "pve_selection_marker": marker,
        },
    )
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"{}\n")))
    assert resource_onboarding_command("authorize", str(operation_id)) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["authorization"]["certificate_policy"] == "TEST_DEDICATED_EXCEPTION"


def test_root_durable_legacy_create_job_without_five_fields_stays_strict(
    cert_db, tmp_path, monkeypatch
):
    engine, (user_id, _other_id, pool_id, _environment_id) = cert_db
    source_raw = _source_raw(policy="STRICT")
    source = RegistrationSource(
        state="ACTIVE",
        marker=MARKER,
        declared=(
            {
                "provider": "primary",
                "proxmox_node": NODE,
                "proxmox_vm_id": VM_ID,
                "connection_id": CID,
                "certificate_policy": "STRICT",
            },
        ),
    )
    settings_false = _settings(enabled=False, source=source_raw)
    settings_true = _settings(enabled=True, source=source_raw)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with Session(engine) as session:
        operation = create_operation(
            session,
            actor_user_id=user_id,
            operation_key=uuid4(),
            mode="CREATE",
            proxmox_node=NODE,
            proxmox_vm_id=VM_ID + 110,
            pve_selection_marker="1" * 64,
            pool_id=pool_id,
            dedicated_environment_id=None,
            compatibility_key=None,
            instance_id=None,
            retry_of=None,
        )
        assert operation.status.value == "AWAITING_INPUT"
        operation_id = operation.id
    authorized, job, _store = _root_authorize_without_acceptance(
        tmp_path=tmp_path,
        factory=factory,
        operation_id=operation_id,
        source=source,
        initial_settings=settings_false,
        settings=settings_true,
        monkeypatch=monkeypatch,
    )
    assert authorized["authorization"]["certificate_policy"] == "STRICT"
    assert "certificate_policy" not in job
    with Session(engine) as session:
        stored = session.get(ResourceOnboardingOperation, operation_id)
        assert stored is not None
        persisted = authorization_projection(session, stored)
        assert persisted is not None
        assert persisted["certificate_policy"] == "STRICT"


def test_root_durable_legacy_test_dedicated_job_without_five_fields_preserves_policy(
    cert_db, tmp_path, monkeypatch
):
    engine, (user_id, _other_id, _pool_id, _environment_id) = cert_db
    source = RegistrationSource(
        state="ACTIVE",
        marker=MARKER,
        declared=(
            {
                "provider": "primary",
                "proxmox_node": "root-legacy-test-node",
                "proxmox_vm_id": VM_ID + 111,
                "connection_id": "root-legacy-test-cid",
                "certificate_policy": "TEST_DEDICATED_EXCEPTION",
            },
        ),
    )
    source_raw = json.dumps(
        {
            "version": 1,
            "state": "ACTIVE",
            "source_version_marker": MARKER,
            "declarations": list(source.declared),
        },
        separators=(",", ":"),
    )
    settings_false = _settings(enabled=False, source=source_raw)
    settings_true = _settings(enabled=True, source=source_raw)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with Session(engine) as session:
        hospital = session.scalar(select(Hospital))
        environment = RemoteEnvironment(
            id=uuid4(),
            hospital_id=hospital.id,
            name=f"Root legacy dedicated {uuid4().hex}",
            environment_type=EnvironmentType.TEST,
            workspace_policy=WorkspacePolicy.DEDICATED,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        instance = WorkspaceInstance(
            id=uuid4(),
            dedicated_environment_id=environment.id,
            proxmox_node="root-legacy-test-node",
            proxmox_vm_id=VM_ID + 111,
            vm_name="Root legacy test VM",
            guacamole_connection_id="root-legacy-test-cid",
            status=WorkspaceInstanceStatus.MAINTENANCE,
        )
        operation = ResourceOnboardingOperation(
            id=uuid4(),
            actor_user_id=user_id,
            operation_key=str(uuid4()),
            mode=ResourceOnboardingMode.CREDENTIAL_UPDATE,
            proxmox_node=instance.proxmox_node,
            proxmox_vm_id=instance.proxmox_vm_id,
            pve_selection_marker="2" * 64,
            source_version_marker=MARKER,
            pool_id=None,
            dedicated_environment_id=environment.id,
            compatibility_key=None,
            instance_id=instance.id,
            active_reservation=True,
            connection_id=instance.guacamole_connection_id,
            metadata_fingerprint="3" * 64,
            status=ResourceOnboardingStatus.AWAITING_INPUT,
            stage=ResourceOnboardingStage.AWAITING_INPUT,
            reason_code="INPUT_REQUIRED",
        )
        session.add_all([environment, instance, operation])
        session.commit()
        operation_id = operation.id
    authorized, job, _store = _root_authorize_without_acceptance(
        tmp_path=tmp_path,
        factory=factory,
        operation_id=operation_id,
        source=source,
        initial_settings=settings_false,
        settings=settings_true,
        monkeypatch=monkeypatch,
    )
    assert authorized["authorization"]["certificate_policy"] == "TEST_DEDICATED_EXCEPTION"
    assert "certificate_policy" not in job


def test_company_policy_uses_site_authority_for_non_test_assignments(cert_db):
    engine, (_user_id, _other_id, _pool_id, _environment_id) = cert_db
    settings = _settings(enabled=True)
    with Session(engine) as session:
        hospital = session.scalar(select(Hospital))
        normal_pool = WorkspacePool(
            id=uuid4(),
            name=f"Certificate policy ordinary pool {uuid4().hex}",
            compatibility_key="ordinary-pool-compatibility",
            enabled=True,
        )
        production = RemoteEnvironment(
            id=uuid4(),
            hospital_id=hospital.id,
            name=f"Certificate policy production dedicated {uuid4().hex}",
            environment_type=EnvironmentType.PRODUCTION,
            workspace_policy=WorkspacePolicy.DEDICATED,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        session.add_all([normal_pool, production])
        session.commit()
        assert validate_final_registration_policy(
            session,
            proxmox_node=NODE,
            proxmox_vm_id=VM_ID + 3,
            connection_id=f"{CID}-ordinary-pool",
            source_version_marker=MARKER,
            pool_id=normal_pool.id,
            dedicated_environment_id=None,
            compatibility_key=normal_pool.compatibility_key,
            certificate_policy="COMPANY_TEST_VM_EXCEPTION",
            certificate_exception_approval=CERTIFICATE_EXCEPTION_APPROVAL,
            settings=settings,
        ) is None
        assert validate_final_registration_policy(
            session,
            proxmox_node=NODE,
            proxmox_vm_id=VM_ID + 4,
            connection_id=f"{CID}-production-dedicated",
            source_version_marker=MARKER,
            pool_id=None,
            dedicated_environment_id=production.id,
            compatibility_key=None,
            certificate_policy="COMPANY_TEST_VM_EXCEPTION",
            certificate_exception_approval=CERTIFICATE_EXCEPTION_APPROVAL,
            settings=settings,
        ) is None


def test_cli_binds_root_acceptance_before_worker_and_reuses_it_after_flip(
    cert_db, monkeypatch, capsys
):
    engine, (user_id, _other_id, pool_id, _environment_id) = cert_db
    settings_on = _settings(enabled=True, source=_source_raw())
    settings_off = _settings(enabled=False, source=_source_raw())
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with Session(engine) as session:
        operation = create_operation(
            session,
            actor_user_id=user_id,
            operation_key=uuid4(),
            mode="CREATE",
            proxmox_node=NODE,
            proxmox_vm_id=VM_ID + 1,
            pve_selection_marker="b" * 64,
            pool_id=pool_id,
            dedicated_environment_id=None,
            compatibility_key=None,
            instance_id=None,
            retry_of=None,
        )
        operation.status = "QUEUED"
        operation.stage = "ACCEPTED"
        operation.credentials_received = True
        session.commit()
        operation_id = operation.id

    acceptance = {
        "certificate_policy": "COMPANY_TEST_VM_EXCEPTION",
        "certificate_exception_approval": CERTIFICATE_EXCEPTION_APPROVAL,
        "company_test_rdp_certificate_exception_enabled": True,
        "source_version_marker": MARKER,
        "configuration_identity": configuration_identity(MARKER, True),
    }

    monkeypatch.setattr("app.cli._session_local", lambda: factory)
    monkeypatch.setattr("app.cli.get_settings", lambda: settings_on)
    monkeypatch.setattr("app.workspaces.registration.get_settings", lambda: settings_on)
    monkeypatch.setattr(
        sys,
        "stdin",
        io.TextIOWrapper(
            io.BytesIO((json.dumps({"acceptance": acceptance}) + "\n").encode("utf-8"))
        ),
    )
    assert resource_onboarding_command("authorize", str(operation_id)) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["result"] == "PASS"
    assert first["authorization"] == acceptance

    monkeypatch.setattr(
        sys,
        "stdin",
        io.TextIOWrapper(
            io.BytesIO(
                (
                    json.dumps(
                        {"acceptance": {**acceptance, "operation_id": str(operation_id)}}
                    )
                    + "\n"
                ).encode("utf-8")
            )
        ),
    )
    assert resource_onboarding_command("authorize", str(operation_id)) == 1
    rejected = json.loads(capsys.readouterr().out)
    assert rejected["reason_code"] == "PROTOCOL_INVALID"

    with Session(engine) as session:
        stored_authorization = authorization_projection(
            session, session.get(type(operation), operation_id)
        )
        assert stored_authorization is not None
        assert {key: stored_authorization[key] for key in acceptance} == acceptance
        audit_count = session.scalar(
            select(AuditLog.id).where(
                AuditLog.action == "RESOURCE_ONBOARDING_AUTHORIZED",
                AuditLog.object_id == operation_id,
            )
        )
        assert audit_count is not None

    # A setting flip after root acceptance cannot create a fresh strict job or
    # rewrite the accepted policy; the same proof remains the only valid one.
    monkeypatch.setattr("app.cli.get_settings", lambda: settings_off)
    monkeypatch.setattr("app.workspaces.registration.get_settings", lambda: settings_off)
    monkeypatch.setattr(
        sys,
        "stdin",
        io.TextIOWrapper(
            io.BytesIO((json.dumps({"acceptance": acceptance}) + "\n").encode("utf-8"))
        ),
    )
    assert resource_onboarding_command("authorize", str(operation_id)) == 0
    second = json.loads(capsys.readouterr().out)
    assert second["result"] == "PASS"
    assert second["authorization"] == acceptance


def test_company_policy_admission_and_catalog_keep_nla(cert_db, tmp_path):
    engine, (_user_id, _other_id, pool_id, _environment_id) = cert_db
    settings = _settings(enabled=True, source=_source_raw())
    with Session(engine) as session:
        instance = WorkspaceInstance(
            id=uuid4(),
            pool_id=pool_id,
            dedicated_environment_id=None,
            proxmox_node=NODE,
            proxmox_vm_id=VM_ID,
            vm_name="Certificate policy VM",
            compatibility_key="cert-policy-compatibility",
            guacamole_connection_id=CID,
            registration_source_marker=MARKER,
            status=WorkspaceInstanceStatus.AVAILABLE,
        )
        session.add(instance)
        session.commit()
        assert admission_reason(instance, settings) is None

        strict_source = json.dumps(
            {
                "version": 1,
                "state": "ACTIVE",
                "source_version_marker": MARKER,
                "declarations": [
                    {
                        "provider": "primary",
                        "proxmox_node": "strict-history-node",
                        "proxmox_vm_id": VM_ID + 10,
                        "connection_id": "strict-history-cid",
                        "certificate_policy": "STRICT",
                    },
                    {
                        "provider": "primary",
                        "proxmox_node": NODE,
                        "proxmox_vm_id": VM_ID,
                        "connection_id": CID,
                        "certificate_policy": "COMPANY_TEST_VM_EXCEPTION",
                    },
                ],
            },
            separators=(",", ":"),
        )
        strict_instance = WorkspaceInstance(
            id=uuid4(),
            pool_id=pool_id,
            dedicated_environment_id=None,
            proxmox_node="strict-history-node",
            proxmox_vm_id=VM_ID + 10,
            vm_name="Historical strict VM",
            compatibility_key="cert-policy-compatibility",
            guacamole_connection_id="strict-history-cid",
            registration_source_marker=MARKER,
            status=WorkspaceInstanceStatus.AVAILABLE,
        )
        session.add(strict_instance)
        session.commit()
        assert (
            admission_reason(
                strict_instance,
                _settings(enabled=False, source=strict_source),
            )
            is None
        )

    catalog = tmp_path / "catalog.properties"
    catalog.write_text(
        "connection.cert-policy-test-cid.protocol=rdp\n"
        "connection.cert-policy-test-cid.parameter.hostname=redacted\n"
        "connection.cert-policy-test-cid.parameter.port=3389\n"
        "connection.cert-policy-test-cid.parameter.username=controlled-user\n"
        "connection.cert-policy-test-cid.parameter.password=redacted-secret\n"
        "connection.cert-policy-test-cid.parameter.security=nla\n"
        "connection.cert-policy-test-cid.parameter.ignore-cert=true\n",
        encoding="utf-8",
    )
    validate_catalog(
        catalog,
        connection_id=CID,
        environment_type=EnvironmentType.TEST,
        workspace_policy=WorkspacePolicy.POOL,
        environment_status=RemoteEnvironmentStatus.ENABLED,
        certificate_policy="COMPANY_TEST_VM_EXCEPTION",
        company_test_policy_enabled=True,
    )
