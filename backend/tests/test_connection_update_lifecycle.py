import json
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from test_workspace_leases import _seed
from test_workspace_leases import workspace_db as workspace_db

from app.api.errors import AppError
from app.cli import resource_onboarding_command
from app.core.config import Settings
from app.db.models import (
    Hospital,
    ProxmoxStatus,
    RemoteEnvironment,
    RemoteEnvironmentAsset,
    ResourceOnboardingOperation,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseStatus,
    WorkspaceReuseStatus,
    utcnow,
)
from app.onboarding_contract import OnboardingMode
from app.registration_source import RegistrationSource, configuration_identity
from app.workspaces.assets import ensure_windows_asset_inventory
from app.workspaces.onboarding import (
    assert_new_activity_allowed,
    create_operation,
    lock_maintenance_fence,
    report_operation,
)
from app.workspaces.resource_evaluator import evaluate_remote_environment
from app.workspaces.service import acquire_lease
from app.workspaces.vm_power import VmPowerControl


def _reserve(session, admin, instance, key=None):
    return create_operation(
        session,
        actor_user_id=admin.id,
        operation_key=key or uuid4(),
        mode=OnboardingMode.CREDENTIAL_UPDATE,
        proxmox_node=None,
        proxmox_vm_id=None,
        pve_selection_marker="a" * 64,
        connection_revision="b" * 64,
        pool_id=None,
        dedicated_environment_id=None,
        compatibility_key=None,
        instance_id=instance.id,
        retry_of=None,
    )


@pytest.fixture
def update_case(workspace_db, monkeypatch):
    operator, admin, environment, asset, _ = _seed(workspace_db)
    declaration = {
        "provider": "primary",
        "proxmox_node": asset.proxmox_node,
        "proxmox_vm_id": asset.proxmox_vm_id,
        "connection_id": asset.guacamole_connection_id,
        "certificate_policy": "STRICT",
    }
    other = {**declaration, "proxmox_vm_id": 1000000, "connection_id": "other"}
    source = RegistrationSource("ACTIVE", str(uuid4()), (declaration, other))
    settings = Settings(
        database_url="sqlite://",
        registration_enabled=True,
        registration_source_json=json.dumps(source.mapping()),
    )
    monkeypatch.setattr("app.workspaces.registration.get_settings", lambda: settings)
    monkeypatch.setattr("app.cli.get_settings", lambda: settings)
    monkeypatch.setattr("app.cli._session_local", lambda: workspace_db)

    def observe(session, operation_id, result):
        session.rollback()
        return {**result, "pve_selection_marker": "a" * 64, "vm_name": "Unchanged guest"}

    monkeypatch.setattr("app.cli._fresh_onboarding_pve_proof", observe)
    return operator, admin, environment, asset, source, settings


@pytest.fixture
def invoke(monkeypatch, capsys):
    def execute(operation_id, action, payload, *, success=True):
        monkeypatch.setattr("app.cli._read_onboarding_stdin", lambda: payload)
        code = resource_onboarding_command(action, str(operation_id))
        output = json.loads(capsys.readouterr().out)
        assert code == (0 if success else 1), output
        return output

    return execute


@pytest.mark.parametrize("status", ["AVAILABLE", "MAINTENANCE", "ERROR", "OFFLINE"])
def test_imported_asset_edit_preserves_inventory_history_and_recovery(
    workspace_db, update_case, invoke, status
):
    operator, admin, environment, asset, source, _ = update_case
    key = uuid4()
    historical_marker = str(uuid4())
    original_name = asset.vm_name
    with workspace_db() as session:
        lock_maintenance_fence(session)
        inventory = ensure_windows_asset_inventory(session)
        target = session.get(WorkspaceInstance, asset.id)
        target.dedicated_environment_id = None
        target.pool_id = inventory.id
        target.compatibility_key = inventory.compatibility_key
        target.registration_source_marker = historical_marker
        target.status = WorkspaceInstanceStatus(status)
        target.vm_power_enabled = False
        target.reuse_status = WorkspaceReuseStatus.CLEANUP_REQUIRED
        session.get(RemoteEnvironment, environment.id).asset_list_enabled = True
        session.add(RemoteEnvironmentAsset(
            remote_environment_id=environment.id, workspace_instance_id=asset.id
        ))
        history = WorkspaceLease(
            user_id=operator.id,
            remote_environment_id=environment.id,
            workspace_instance_id=asset.id,
            started_at=utcnow() - timedelta(days=2),
            expected_end_at=utcnow() - timedelta(days=1),
            released_at=utcnow() - timedelta(days=1),
            status=WorkspaceLeaseStatus.RELEASED,
            allocated_proxmox_vm_id=1000000,
            allocated_vm_name="Historical guest",
        )
        session.add(history)
        session.commit()
        operation = _reserve(session, admin, asset, key)
        assert operation.vm_power_enabled is False
        assert operation.source_version_marker == source.marker
        assert _reserve(session, admin, asset, key).id == operation.id
        session.expunge_all()
        with pytest.raises(AppError, match="already in progress"):
            _reserve(session, admin, asset)
        session.rollback()
    for wrong in ({"preflight": True}, {"preflight": True, "connection_revision": "c" * 64}):
        refused = invoke(operation.id, "authorize", wrong, success=False)
        assert refused["reason_code"] == "CREDENTIAL_INPUT_CONFLICT"
    preflight = invoke(
        operation.id, "authorize", {"preflight": True, "connection_revision": "b" * 64}
    )
    assert preflight["operation"]["connection_id"] == asset.guacamole_connection_id
    accepted = invoke(operation.id, "authorize", {})
    assert accepted["operation"]["declarations"] == list(source.declared)
    generation = invoke(operation.id, "begin-maintenance", {})["generation"]
    applied = {
        "generation": generation,
        "connection_id": asset.guacamole_connection_id,
        "source_version_marker": source.marker,
    }
    invoke(operation.id, "complete", applied)
    replay = invoke(operation.id, "complete", applied)
    assert replay["operation"]["result_instance_id"] == str(asset.id)
    witness = invoke(operation.id, "inspect", {})["registration_result"]
    assert witness["result_instance_id"] == str(asset.id)
    finished = invoke(operation.id, "end-maintenance", {
        "generation": generation, "result_instance_id": str(asset.id)
    })
    assert finished["operation"]["status"] == "COMPLETED"
    assert invoke(operation.id, "inspect", {})["registration_result"] == witness
    with workspace_db() as session:
        current = session.get(WorkspaceInstance, asset.id)
        assert current.status == WorkspaceInstanceStatus(status)
        assert current.reuse_status == WorkspaceReuseStatus.CLEANUP_REQUIRED
        assert current.vm_power_enabled is False
        assert current.vm_name == original_name
        assert current.registration_source_marker == historical_marker
        assert current.pool_id == inventory.id
        assert session.get(RemoteEnvironmentAsset, (environment.id, asset.id))
        assert session.get(WorkspaceLease, history.id).allocated_proxmox_vm_id == 1000000
        assert session.get(ResourceOnboardingOperation, operation.id).active_reservation is None
        assert_new_activity_allowed(session, target_instance_id=asset.id)


@pytest.mark.parametrize("parked", [True, False])
def test_reservation_blocks_allocation_and_wake(workspace_db, update_case, parked):
    operator, admin, environment, asset, _, _ = update_case
    with workspace_db() as session:
        if parked:
            session.get(WorkspaceInstance, asset.id).proxmox_status = ProxmoxStatus.STOPPED
            session.add(VmPowerControl(
                instance_id=asset.id,
                enabled=True,
                node=asset.proxmox_node,
                vm_id=asset.proxmox_vm_id,
                connection_id=asset.guacamole_connection_id,
                target_digest="a" * 64,
                scope_environment_id=environment.id,
                phase="PARKED",
                capability_observed_at=utcnow(),
            ))
            session.commit()
        _reserve(session, admin, asset)
    with workspace_db() as session:
        with pytest.raises(AppError) as blocked:
            acquire_lease(
                session, user_id=operator.id, environment_id=environment.id,
                reason="synthetic", idempotency_key=str(uuid4())
            )
        assert blocked.value.status_code == 409
        assert session.scalar(select(WorkspaceLease.id)) is None
        if parked:
            assert session.get(VmPowerControl, asset.id).wake_request_id is None


def test_locked_evaluation_refreshes_cached_asset_and_reservation(workspace_db, update_case):
    _, admin, environment, asset, _, _ = update_case
    with workspace_db() as reader:
        cached_hospital = reader.get(Hospital, environment.hospital_id)
        cached_instance = reader.get(WorkspaceInstance, asset.id)
        assert evaluate_remote_environment(reader, environment.id).requestable
        with workspace_db() as writer:
            operation = _reserve(writer, admin, asset)
        lock_maintenance_fence(reader)
        blocked = evaluate_remote_environment(reader, environment.id, for_update=True)
        assert not blocked.requestable and not blocked.wakeable_instance_ids
        assert "INSTANCE_ACTIVE_FACTS" in blocked.members[0].reason_codes
        reader.commit()
        with workspace_db() as writer:
            report_operation(
                writer, operation_id=operation.id, sequence=1, status="FAILED",
                stage="FAILED", reason_code="SOURCE_CHANGED",
            )
            writer.get(Hospital, environment.hospital_id).enabled = False
            writer.get(WorkspaceInstance, asset.id).status = WorkspaceInstanceStatus.MAINTENANCE
            writer.commit()
        assert cached_hospital.enabled
        assert cached_instance.status == WorkspaceInstanceStatus.AVAILABLE
        lock_maintenance_fence(reader)
        refreshed = evaluate_remote_environment(reader, environment.id, for_update=True)
        assert not refreshed.requestable
        assert not cached_hospital.enabled
        assert cached_instance.status == WorkspaceInstanceStatus.MAINTENANCE
        assert "INSTANCE_ACTIVE_FACTS" not in refreshed.members[0].reason_codes


def test_update_rejects_policy_substitution_and_changed_mapping(workspace_db, update_case, invoke):
    _, admin, _, asset, source, settings = update_case
    with workspace_db() as session:
        operation = _reserve(session, admin, asset)
    acceptance = {
        "certificate_policy": "TEST_DEDICATED_EXCEPTION",
        "certificate_exception_approval": None,
        "company_test_rdp_certificate_exception_enabled": False,
        "source_version_marker": source.marker,
        "configuration_identity": configuration_identity(source.marker, False),
    }
    rejection = invoke(operation.id, "authorize", {"acceptance": acceptance}, success=False)
    assert rejection["reason_code"] == "SOURCE_CHANGED"
    source.declared[0]["connection_id"] = "replaced"
    settings.registration_source_json = json.dumps(source.mapping())
    rejected = invoke(operation.id, "authorize", {"preflight": True}, success=False)
    assert rejected["reason_code"] == "SOURCE_CHANGED"


def test_reserved_member_is_skipped_and_pre_effect_failure_releases_only_its_reservation(
    workspace_db, monkeypatch
):
    operator, admin, environment, first, second = _seed(workspace_db, pooled=True)
    declaration = {
        "provider": "primary",
        "proxmox_node": first.proxmox_node,
        "proxmox_vm_id": first.proxmox_vm_id,
        "connection_id": first.guacamole_connection_id,
        "certificate_policy": "STRICT",
    }
    source = RegistrationSource("ACTIVE", str(uuid4()), (declaration,))
    monkeypatch.setattr("app.workspaces.registration.current_source", lambda: source)
    with workspace_db() as session:
        operation = _reserve(session, admin, first)
    with workspace_db() as session:
        lease = acquire_lease(
            session, user_id=operator.id, environment_id=environment.id,
            reason="synthetic", idempotency_key=str(uuid4())
        )
        assert lease.workspace_instance_id == second.id
        report_operation(
            session, operation_id=operation.id, sequence=1, status="FAILED",
            stage="FAILED", reason_code="SOURCE_CHANGED",
        )
        assert_new_activity_allowed(session, target_instance_id=first.id)
        assert session.get(WorkspaceLease, lease.id).workspace_instance_id == second.id
        assert session.get(WorkspaceInstance, first.id).status == WorkspaceInstanceStatus.AVAILABLE


@pytest.mark.parametrize("phase", ["STARTING", "STOPPING", "PARKED", "REVIEW"])
def test_active_power_jobs_and_parked_wake_are_not_editable(workspace_db, update_case, phase):
    _, admin, environment, asset, _, _ = update_case
    with workspace_db() as session:
        session.add(VmPowerControl(
            instance_id=asset.id,
            enabled=True,
            node=asset.proxmox_node,
            vm_id=asset.proxmox_vm_id,
            connection_id=asset.guacamole_connection_id,
            target_digest="a" * 64,
            scope_environment_id=environment.id,
            phase=phase,
            wake_request_id=uuid4() if phase == "PARKED" else None,
            capability_observed_at=utcnow(),
        ))
        session.commit()
        with pytest.raises(AppError) as rejected:
            _reserve(session, admin, asset)
        assert rejected.value.code == "INSTANCE_POWER_OPERATION"
        assert session.scalar(select(ResourceOnboardingOperation.id)) is None
