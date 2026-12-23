import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app import cli
from app.api.resource_onboarding import get_onboarding_proxmox_provider
from app.core.config import get_settings
from app.db.models import (
    AuditLog,
    EnvironmentType,
    FileTransferRecord,
    GuacamoleMaintenanceFence,
    Hospital,
    ProxmoxRefreshControl,
    ProxmoxStatus,
    RemoteEnvironment,
    ResourceOnboardingOperation,
    TransferDirection,
    TransferStatus,
    User,
    UserRole,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
    WorkspacePool,
    utcnow,
)
from app.registration_source import RegistrationSource
from app.workspaces import onboarding_rpc
from app.workspaces.assets import ensure_windows_asset_inventory
from app.workspaces.onboarding import assert_new_activity_allowed
from app.workspaces.resource_evaluator import evaluate_remote_environment
from app.workspaces.onboarding_rpc import OnboardingRpcError, _safe_json, _validate_response

BASE = "/api/v1/admin/resource-onboarding"
PROFILE = {
    "hostname": "desktop.example.test",
    "port": 3389,
    "username": "example-user",
    "domain": "EXAMPLE",
    "revision": "d" * 64,
}


@pytest.fixture
def asset(local_context, monkeypatch):
    client, session, admin = local_context
    hospital = Hospital(name="Synthetic", external_hospital_id="test")
    session.add(hospital)
    session.flush()
    environment = RemoteEnvironment(
        hospital_id=hospital.id,
        name="Synthetic",
        environment_type=EnvironmentType.TEST,
        workspace_policy=WorkspacePolicy.DEDICATED,
    )
    session.add(environment)
    session.flush()
    instance = WorkspaceInstance(
        dedicated_environment_id=environment.id,
        proxmox_node="test-node",
        proxmox_vm_id=412,
        guacamole_connection_id="test-profile",
        vm_name="Example",
        vm_power_enabled=False,
        status=WorkspaceInstanceStatus.AVAILABLE,
    )
    session.add(instance)
    session.commit()
    source = RegistrationSource("ACTIVE", str(uuid4()), ({
        "proxmox_node": "test-node", "proxmox_vm_id": 412,
        "connection_id": "test-profile", "certificate_policy": "STRICT",
        "provider": "primary",
    },))
    monkeypatch.setattr("app.workspaces.registration.current_source", lambda: source)
    monkeypatch.setattr(get_settings(), "resource_onboarding_enabled", True)
    submitted, reads = [], []

    class Host:
        enabled = True

        def connection(self, instance_id, connection_id, node, vm_id):
            assert (instance_id, connection_id, node, vm_id) == (
                instance.id, "test-profile", "test-node", 412
            )
            reads.append(instance_id)
            return PROFILE.copy()

        def submit(self, operation_id, credentials):
            submitted.append(credentials)
            return {
                "operation_id": str(operation_id), "status": "QUEUED", "stage": "ACCEPTED",
                "reason_code": "NONE", "sequence": 1, "credentials_received": True,
            }

    def get_vm_status(node, vm_id):
        assert (node, vm_id) == ("test-node", 412)
        return SimpleNamespace(node=node, vm_id=vm_id, name="Example", status=ProxmoxStatus.STOPPED)

    monkeypatch.setattr("app.api.resource_onboarding.OnboardingRpcClient", lambda settings: Host())
    client.app.dependency_overrides[get_onboarding_proxmox_provider] = lambda: SimpleNamespace(
        get_vm_status=get_vm_status
    )
    path = f"{BASE}/instances/{instance.id}/connection"
    assert client.get(path).status_code == 401
    assert client.post("/api/v1/auth/local/login", json={
        "username": "admin", "password": "Admin-Password-123!",
    }).is_success
    return SimpleNamespace(
        client=client, session=session, admin=admin, instance=instance, source=source,
        path=path, reads=reads, submitted=submitted, host=Host,
    )


def _payload(asset, **updates):
    return {
        "operation_key": str(uuid4()),
        "mode": "CREDENTIAL_UPDATE",
        "instance_id": str(asset.instance.id),
        "credentials": {
            "revision": PROFILE["revision"], "username_action": "KEEP", "domain_action": "KEEP",
            **updates,
        },
    }


@pytest.fixture
def update_cli(asset, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_session_local", lambda: sessionmaker(bind=asset.session.get_bind()))
    monkeypatch.setattr(get_settings(), "registration_enabled", True)
    monkeypatch.setattr(get_settings(), "registration_source_json", json.dumps(asset.source.mapping()))

    def observe(session, operation_id, result):
        marker = session.get(ResourceOnboardingOperation, operation_id).pve_selection_marker
        session.rollback()
        return {"pve_selection_marker": marker, "vm_name": "Example"}

    monkeypatch.setattr(cli, "_fresh_onboarding_pve_proof", observe)

    def command(action, operation, payload=None, *, success=True):
        monkeypatch.setattr(cli, "_read_onboarding_stdin", lambda: payload or {})
        status = cli.resource_onboarding_command(action, operation)
        reply = json.loads(capsys.readouterr().out)
        assert status == (0 if success else 1), reply
        return reply

    return command


def _reserve(asset, update_cli):
    saved = asset.client.post(f"{BASE}/operations", json=_payload(asset, port=3391))
    assert saved.status_code == 202, saved.text
    operation = saved.json()["id"]
    assert update_cli("authorize", operation)["operation"]["status"] == "QUEUED"
    return operation


_BEGIN = {"connection_revision": PROFILE["revision"]}
_APPLIED = {**_BEGIN, "outcome": "APPLIED", "applied_revision": "c" * 64}


@pytest.mark.parametrize("legacy_key", [None, "previous-pool"])
def test_inventory_edit_during_other_asset_transfer_and_terminal_replay(asset, update_cli, legacy_key):
    session = asset.session
    inventory = ensure_windows_asset_inventory(session)
    environment_id = asset.instance.dedicated_environment_id
    asset.instance.dedicated_environment_id = None
    asset.instance.pool_id = inventory.id
    asset.instance.compatibility_key = legacy_key
    other = WorkspaceInstance(
        dedicated_environment_id=environment_id,
        proxmox_node="test-node", proxmox_vm_id=413, guacamole_connection_id="other-profile",
        vm_name="Other asset", status=WorkspaceInstanceStatus.IN_USE,
    )
    session.add(other)
    session.flush()
    lease = WorkspaceLease(
        user_id=asset.admin.id, workspace_instance_id=other.id, remote_environment_id=environment_id,
        status=WorkspaceLeaseStatus.IN_USE, started_at=utcnow(),
        expected_end_at=utcnow() + timedelta(hours=1),
    )
    session.add(lease)
    session.flush()
    transfer = FileTransferRecord(
        transfer_id="fixture", lease_id=lease.id, operator_id=asset.admin.id,
        direction=TransferDirection.UPLOAD, extension="txt", file_name_digest="a" * 64,
        reason_code="TRANSFER_STARTED",
    )
    session.add(transfer)
    session.commit()
    operation = _reserve(asset, update_cli)
    assert update_cli("inspect", operation)["asset_update"] is None
    started = update_cli("begin-asset-update", operation, _BEGIN)
    assert started["operation"]["status"] == "APPLYING"
    assert started["asset_update"]["outcome"] == "PENDING"
    assert update_cli("begin-asset-update", operation, _BEGIN)["asset_update"] == started["asset_update"]
    assert update_cli("begin-maintenance", operation, success=False)["reason_code"] == "CONFIRMATION_REQUIRED"
    assert session.get(GuacamoleMaintenanceFence, "GLOBAL").phase == "IDLE"
    assert_new_activity_allowed(session, target_instance_id=other.id)
    session.rollback()
    inventory_view = asset.client.get("/api/v1/admin/windows-assets")
    assert inventory_view.status_code == 200, inventory_view.text
    activity = {row["id"]: row["activity"] for row in inventory_view.json()["items"]}
    assert activity[str(asset.instance.id)]["connection_update_status"] == "APPLYING"
    assert activity[str(asset.instance.id)]["unavailable_reason"] == "RESOURCE_ONBOARDING_IN_PROGRESS"
    assert activity[str(other.id)]["connection_update_status"] is None
    assert activity[str(other.id)]["occupied"]
    assert not asset.client.get(asset.path).json()["editable"]
    finished = update_cli("finish-asset-update", operation, _APPLIED)
    assert finished["operation"]["status"] == "COMPLETED"
    assert finished["operation"]["result_instance_id"] == str(asset.instance.id)
    assert finished["asset_update"] == _APPLIED
    assert update_cli("finish-asset-update", operation, _APPLIED)["asset_update"] == _APPLIED
    assert update_cli("inspect", operation)["asset_update"] == _APPLIED
    conflict = update_cli("finish-asset-update", operation, {**_BEGIN, "outcome": "NOT_APPLIED"}, success=False)
    assert conflict["reason_code"] == "CONFIRMATION_REQUIRED"
    session.expire_all()
    assert session.get(ResourceOnboardingOperation, UUID(operation)).active_reservation is None
    assert session.get(GuacamoleMaintenanceFence, "GLOBAL").generation == 0
    assert asset.instance.compatibility_key == legacy_key
    assert transfer.status == TransferStatus.STARTED
    assert lease.status == WorkspaceLeaseStatus.IN_USE
    assert len(session.scalars(select(AuditLog).filter_by(
        action="RESOURCE_ONBOARDING_ASSET_UPDATE_FINISHED", object_id=UUID(operation)
    )).all()) == 1


def test_asset_update_failure_and_confirmation(asset, update_cli):
    operation = _reserve(asset, update_cli)
    invalid = update_cli("begin-asset-update", operation, {"connection_revision": "a" * 64}, success=False)
    assert invalid["reason_code"] == "CREDENTIAL_INPUT_CONFLICT"
    update_cli("finish-asset-update", operation, _APPLIED, success=False)
    update_cli("begin-asset-update", operation, _BEGIN)
    update_cli("finish-asset-update", operation, _APPLIED | {"applied_revision": "not-a-revision"}, success=False)
    unknown = update_cli("report", operation, {
        "sequence": 4, "status": "NEEDS_ATTENTION", "stage": "NEEDS_ATTENTION",
        "reason_code": "CONFIG_EFFECT_UNKNOWN",
    })
    assert unknown["operation"]["status"] == "NEEDS_ATTENTION"
    assert not asset.client.get(asset.path).json()["editable"]
    receipt = update_cli("inspect", operation)
    assert receipt["asset_update"]["outcome"] == "PENDING"
    assert "connection_id" not in receipt["operation"]
    resumed = update_cli("begin-asset-update", operation, _BEGIN)
    assert resumed["operation"]["status"] == "APPLYING"
    assert resumed["asset_update"] == receipt["asset_update"]
    failed = update_cli("finish-asset-update", operation, {**_BEGIN, "outcome": "NOT_APPLIED"})
    assert failed["operation"]["status"] == "FAILED"
    assert failed["operation"]["result_instance_id"] is None
    assert asset.client.get(asset.path).json()["editable"]
    update_cli("finish-asset-update", operation, _APPLIED, success=False)


def test_asset_update_rechecks_actor_and_binding_before_finish(asset, update_cli):
    operation = _reserve(asset, update_cli)
    update_cli("begin-asset-update", operation, _BEGIN)
    actor = asset.session.get(User, asset.admin.id)
    actor.role = UserRole.OPERATOR
    asset.session.commit()
    assert update_cli("finish-asset-update", operation, _APPLIED, success=False)["reason_code"] == "ACTOR_NOT_AUTHORIZED"
    actor.role = UserRole.ADMIN
    asset.instance.guacamole_connection_id = "target-changed"
    asset.session.commit()
    assert update_cli("finish-asset-update", operation, _APPLIED, success=False)["reason_code"] == "TARGET_CHANGED"
    assert asset.session.get(ResourceOnboardingOperation, UUID(operation)).active_reservation


def test_mismatched_real_pool_rejected_before_credentials(asset):
    pool = WorkspacePool(name="Actual pool", enabled=True, compatibility_key="required")
    asset.session.add(pool)
    asset.session.flush()
    asset.instance.dedicated_environment_id = None
    asset.instance.pool_id = pool.id
    asset.instance.compatibility_key = "legacy"
    asset.session.commit()
    response = asset.client.post(f"{BASE}/operations", json=_payload(asset, port=3391))
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "WORKSPACE_COMPATIBILITY_INVALID"
    assert not asset.submitted
    assert not asset.session.scalar(select(ResourceOnboardingOperation.id))


def test_operations_filter_is_exact_before_pagination_when_submit_ack_is_lost(asset, update_cli):
    operation = _reserve(asset, update_cli)
    session = asset.session
    other = WorkspaceInstance(
        dedicated_environment_id=asset.instance.dedicated_environment_id,
        proxmox_node="test-node", proxmox_vm_id=413, guacamole_connection_id="other-profile",
        vm_name="Second asset", status=WorkspaceInstanceStatus.AVAILABLE,
    )
    session.add(other)
    session.flush()
    session.add(ResourceOnboardingOperation(
        actor_user_id=asset.admin.id, operation_key=str(uuid4()), mode="CREDENTIAL_UPDATE",
        proxmox_node=other.proxmox_node, proxmox_vm_id=other.proxmox_vm_id,
        instance_id=other.id, created_at=utcnow() + timedelta(minutes=3),
        metadata_fingerprint="a" * 64, pve_selection_marker="b" * 64,
    ))
    session.commit()
    url = f"{BASE}/operations"
    assert asset.client.get(url, params={"limit": 1}).json()["total"] == 2
    page = asset.client.get(url, params={"limit": 1, "instance_id": str(asset.instance.id)})
    assert page.headers["cache-control"] == "no-store"
    assert page.json()["total"] == 1
    assert [row["id"] for row in page.json()["items"]] == [operation]
    assert asset.client.get(url, params={"instance_id": str(uuid4())}).json()["total"] == 0
    assert asset.client.get(url, params={"instance_id": "invalid"}).status_code == 422


def test_pending_asset_update_keeps_other_member_requestable(asset, update_cli):
    from test_fe013k_asset_list_runtime import _acquire, _asset, _environment, _link

    session = asset.session
    pool = ensure_windows_asset_inventory(session)
    target = asset.instance
    target.dedicated_environment_id = None
    target.pool_id = pool.id
    target.proxmox_status = ProxmoxStatus.RUNNING
    target.proxmox_last_synced_at = utcnow()
    other = _asset(pool, 9910, 413)
    operator = User(name="Synthetic operator")
    session.add_all([other, operator, ProxmoxRefreshControl(id=1, enabled=False)])
    environment = _environment(session, "Shared test")
    session.flush()
    _link(session, environment, target, other)
    session.commit()
    assert set(evaluate_remote_environment(session, environment.id).safe_instance_ids) == {target.id, other.id}
    operation = _reserve(asset, update_cli)
    update_cli("begin-asset-update", operation, _BEGIN)
    assert evaluate_remote_environment(session, environment.id).safe_instance_ids == (other.id,)
    reservation = _acquire(session, environment, operator)
    assert reservation.workspace_instance_id == other.id
    update_cli("finish-asset-update", operation, _APPLIED)
    assert evaluate_remote_environment(session, environment.id).safe_instance_ids == (target.id,)


@pytest.mark.parametrize("changes", [
    {"hostname": "new.example.test", "port": 3391, "password": ""},
    {"username_action": "SET", "username": "new-name", "domain_action": "CLEAR"},
    {"password": "Synthetic-only-secret"},
])
def test_edit_imported_asset_only_submits_changed_values(asset, changes):
    response = asset.client.get(asset.path)
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        **PROFILE, "editable": True, "instance_id": str(asset.instance.id),
        "reason_code": None, "occupant_name": None,
    }
    body = _payload(asset, **changes)
    saved = asset.client.post(f"{BASE}/operations", json=body)
    assert saved.status_code == 202, saved.text
    assert "Synthetic-only-secret" not in saved.text and "new.example.test" not in saved.text
    expected = dict(body["credentials"])
    if expected.pop("password", None):
        expected["password"] = changes["password"]
    if expected["domain_action"] == "CLEAR":
        expected["domain"] = None
    assert asset.submitted == [expected]
    replay = asset.client.post(f"{BASE}/operations", json=body)
    assert replay.json()["id"] == saved.json()["id"]
    assert len(asset.reads) == 2
    assert not asset.client.get(asset.path).json()["editable"]
    stored = asset.session.get(ResourceOnboardingOperation, UUID(saved.json()["id"]))
    assert not stored.vm_power_enabled
    assert stored.connection_id == asset.instance.guacamole_connection_id
    assert stored.dedicated_environment_id == asset.instance.dedicated_environment_id
    for audit in asset.session.scalars(select(AuditLog)):
        assert "Synthetic-only-secret" not in str(audit.change_summary)


def test_occupied_after_read_shows_holder_without_disclosing_connection(asset):
    assert asset.client.get(asset.path).json()["editable"]
    holder = User(name="Example operator")
    asset.session.add(holder)
    asset.session.flush()
    asset.session.add(WorkspaceLease(
        user_id=holder.id, workspace_instance_id=asset.instance.id,
        remote_environment_id=asset.instance.dedicated_environment_id,
        status=WorkspaceLeaseStatus.DISCONNECTED,
        started_at=utcnow(), expected_end_at=utcnow() + timedelta(hours=1),
    ))
    asset.session.commit()
    busy = asset.client.get(asset.path).json()
    assert busy["occupant_name"] == holder.name and not busy["editable"]
    assert not any(busy[key] for key in PROFILE)
    blocked = asset.client.post(f"{BASE}/operations", json=_payload(asset, port=3391))
    assert blocked.status_code == 409
    assert len(asset.reads) == 1 and not asset.submitted


def test_version_binding_and_admin_are_required(asset):
    stale = _payload(asset, revision="e" * 64, port=3391)
    rejected = asset.client.post(f"{BASE}/operations", json=stale)
    assert rejected.status_code == 409 and rejected.json()["error"]["code"] == "SOURCE_CHANGED"
    unversioned = _payload(asset, password="example-secret")
    del unversioned["credentials"]["revision"]
    assert asset.client.post(f"{BASE}/operations", json=unversioned).status_code == 409
    asset.source.declared[0]["connection_id"] = "changed"
    assert not asset.client.get(asset.path).json()["editable"]
    blocked = asset.client.post(f"{BASE}/operations", json=_payload(asset, port=3391))
    assert blocked.status_code == 409
    asset.session.get(User, asset.admin.id).role = UserRole.OPERATOR
    asset.session.commit()
    assert asset.client.get(asset.path).status_code == 403
    assert asset.client.post(f"{BASE}/operations", json=stale).status_code == 403
    assert not asset.submitted and not asset.session.scalar(select(ResourceOnboardingOperation.id))


def test_invalid_values_never_reach_host_or_echo_credentials(asset):
    for change in (
        {"port": 0}, {"hostname": "https://invalid.test"}, {"hostname": "bad\nhost"},
        {"port": True}, {"password": ""}, {"password": "private\nvalue"},
        {"username_action": "SET", "username": " "}, {"domain_action": "SET", "domain": ""},
    ):
        result = asset.client.post(f"{BASE}/operations", json=_payload(asset, **change))
        assert result.status_code == 422
        assert "private" not in result.text
    assert not asset.reads and not asset.submitted


def test_only_matching_minimal_projection_accepted():
    instance_id = uuid4()
    message = {
        "version": 1, "action": "connection", "operation_id": str(instance_id), "ok": True,
        **PROFILE,
    }
    assert _validate_response("connection", instance_id, message) == message
    for invalid in (
        {"operation_id": str(uuid4())}, {"port": True}, {"password": "private"},
        {"username": {"unexpected": "private"}}, {"revision": ""}, {"extra": "ignored"},
    ):
        with pytest.raises(OnboardingRpcError):
            _validate_response("connection", instance_id, message | invalid)
    with pytest.raises(OnboardingRpcError):
        _safe_json(b'{"password":"private"}')


@pytest.mark.parametrize("lost_response", [False, True])
def test_rejected_input_and_unknown_submission_have_distinct_reservations(
    asset, monkeypatch, lost_response
):
    def rejection(operation_id):
        return {
            "version": 1, "operation_id": str(operation_id), "ok": True,
            "status": "FAILED", "stage": "FAILED", "reason_code": "SOURCE_CHANGED",
            "credentials_received": False, "sequence": 1,
        }

    def submit(self, operation_id, credentials):
        if lost_response:
            raise OnboardingRpcError("HOST_UNAVAILABLE")
        reply = dict(rejection(operation_id), action="submit", accepted=False)
        with pytest.raises(OnboardingRpcError):
            _validate_response("submit", operation_id, reply | {"stage": "ACCEPTED"})
        return _validate_response("submit", operation_id, reply)

    monkeypatch.setattr(asset.host, "submit", submit)
    original = _payload(asset, port=3391)
    result = asset.client.post(f"{BASE}/operations", json=original)
    assert result.status_code == 202
    operation_id = UUID(result.json()["id"])
    if lost_response:
        assert result.json()["status"] == "AWAITING_INPUT"
        assert not asset.client.get(asset.path).json()["editable"]
        for revision in (None, "b" * 64):
            retry = _payload(asset, password="synthetic", revision=revision)
            retry["operation_key"] = original["operation_key"]
            conflict = asset.client.post(f"{BASE}/operations", json=retry)
            assert conflict.status_code == 409
            assert conflict.json()["error"]["code"] == "CREDENTIAL_INPUT_CONFLICT"
        monkeypatch.setattr(
            asset.host, "status",
            lambda self, identity: dict(
                rejection(identity), action="status", backend_reachable=True
            ),
            raising=False,
        )
        result = asset.client.get(f"{BASE}/operations/{operation_id}")
    assert result.json()["status"] == "FAILED"
    assert not result.json()["credentials_received"]
    assert asset.client.get(asset.path).json()["editable"]
    assert asset.session.scalar(select(AuditLog).where(
        AuditLog.object_id == operation_id,
        AuditLog.action == "RESOURCE_ONBOARDING_UPDATE_FAILED",
    ))


def test_missing_input_requires_an_exact_durable_status_or_confirmation():
    operation = uuid4()
    receipt = {
        "version": 1, "action": "resolve-input", "ok": True, "operation_id": str(operation),
        "status": "FAILED", "stage": "FAILED", "reason_code": "INPUT_NOT_RECEIVED",
        "sequence": 1, "credentials_received": False,
    }
    assert _validate_response("resolve-input", operation, receipt) == receipt
    for invalid in [
        {"action": "submit"}, {"action": "confirm"}, {"status": "QUEUED"}, {"stage": "AWAITING_INPUT"},
        {"sequence": 2}, {"credentials_received": True}, {"credentials_received": 0},
        {"operation_id": str(uuid4())}, {"accepted": True},
        {"action": "status", "backend_reachable": False},
        {"ok": False, "code": "INPUT_NOT_RECEIVED"},
    ]:
        with pytest.raises(OnboardingRpcError, match="PROTOCOL_INVALID"):
            _validate_response(invalid.get("action", "resolve-input"), operation, receipt | invalid)


def test_missing_input_receipt_cannot_release_already_accepted_edit(asset, update_cli, monkeypatch):
    operation = _reserve(asset, update_cli)
    receipt = {
        "version": 1, "action": "status", "ok": True, "operation_id": operation,
        "status": "FAILED", "stage": "FAILED", "reason_code": "INPUT_NOT_RECEIVED",
        "sequence": 1, "credentials_received": False, "backend_reachable": True,
    }
    monkeypatch.setattr(asset.host, "status", lambda self, identity: receipt, raising=False)
    checked = asset.client.get(f"{BASE}/operations/{operation}")
    assert checked.json()["status"] == "QUEUED"
    assert checked.json()["credentials_received"]
    assert not asset.client.get(asset.path).json()["editable"]
    pending = update_cli("begin-asset-update", operation, _BEGIN)
    assert pending["asset_update"]["outcome"] == "PENDING"
    assert asset.client.get(f"{BASE}/operations/{operation}").json()["status"] == "APPLYING"
    assert asset.session.get(ResourceOnboardingOperation, UUID(operation)).active_reservation


@pytest.mark.parametrize("edit", [
    "legacy", "dynamic", "rejected", "lost-ack", "lost-readback",
    "missing-input", "missing-confirm-ack",
])
def test_admin_edit_to_host_candidate_with_real_cli(asset, tmp_path, monkeypatch, capsys, edit):
    tools = Path(__file__).resolve().parents[2] / "tools"
    monkeypatch.syspath_prepend(str(tools))
    monkeypatch.syspath_prepend(str(tools / "tests"))
    from runtime_release.asset_store import AssetStore
    from runtime_release.core import ReleaseError
    from runtime_release.onboarding import ExecutionContext, encode_json_frame, parse_json_frame
    from test_onboarding_connection_edit import fixture

    case = fixture(tmp_path, "test-profile")
    verified = []
    if edit != "legacy":
        dynamic = AssetStore("synthetic", parent=tmp_path / "assets")
        dynamic.initialize()
        case.adapter.asset_store = case.host.store.asset_store = dynamic

        def verify(store, connection, version, base_digest, *, candidate):
            assert store is dynamic and connection == "test-profile"
            assert base_digest == case.state.loaded
            assert b"port=3392" in store.load(connection, version)
            verified.append(candidate)
            if edit == "rejected" and candidate:
                raise ReleaseError("READBACK_FAILED")
            if edit == "lost-readback" and verified == [True, False]:
                raise OSError("synthetic readback loss")

        case.adapter.reader.verify_asset = verify
    case.state.bindings[0].update(proxmox_vm_id=412, proxmox_node="test-node")
    case.values["APP_REGISTRATION_SOURCE_JSON"] = json.dumps(asset.source.mapping())
    case.values["APP_COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_ENABLED"] = "false"
    settings = get_settings()
    monkeypatch.setattr(settings, "registration_enabled", True)
    monkeypatch.setattr(
        settings, "registration_source_json", case.values["APP_REGISTRATION_SOURCE_JSON"]
    )
    monkeypatch.setattr(settings, "resource_onboarding_socket_path", "fixture-only")
    monkeypatch.setattr(cli, "_session_local", lambda: sessionmaker(bind=asset.session.get_bind()))
    monkeypatch.setattr(
        "app.api.resource_onboarding.OnboardingRpcClient", onboarding_rpc.OnboardingRpcClient
    )

    def observe(session, operation_id, result):
        marker = session.get(ResourceOnboardingOperation, operation_id).pve_selection_marker
        session.rollback()
        return {**result, "pve_selection_marker": marker, "vm_name": "Example"}

    commands = []

    def invoke(action, identity, data):
        commands.append(action)
        monkeypatch.setattr(cli, "_read_onboarding_stdin", lambda: data)
        status = cli.resource_onboarding_command(action, identity)
        result = json.loads(capsys.readouterr().out)
        assert status == 0, result
        if edit == "lost-ack" and action == "finish-asset-update":
            raise OSError("synthetic reply loss")
        return result

    monkeypatch.setattr(cli, "_fresh_onboarding_pve_proof", observe)
    case.adapter.cli = SimpleNamespace(invoke=invoke, argv=lambda action, identity: [action])
    dropped = []

    class InMemoryChannel:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def settimeout(self, seconds):
            assert 0 < seconds <= 5

        def connect(self, path):
            assert path == "fixture-only"

        def sendall(self, raw):
            request = parse_json_frame(raw)
            if edit.startswith("missing-") and request["action"] == "submit" and not dropped:
                dropped.append("submit")
                raise OSError("synthetic interruption before dispatch")
            try:
                response = case.host._dispatch(request)
            except ReleaseError as failure:
                response = {"version": 1, "ok": False, "code": failure.code}
            if edit == "missing-confirm-ack" and request["action"] == "resolve-input" and len(dropped) == 1:
                dropped.append("confirm")
                raise OSError("synthetic interruption after confirmation")
            self.output = encode_json_frame(response)

        def recv(self, size):
            assert len(self.output) <= size
            return self.output

    monkeypatch.setattr(onboarding_rpc, "socket", SimpleNamespace(
        socket=lambda *_: InMemoryChannel(), AF_UNIX=1, SOCK_STREAM=1,
    ))
    profile = asset.client.get(asset.path).json()
    assert profile["editable"] and "old-secret" not in str(profile)
    body = _payload(asset, revision=profile["revision"], port=3392, password="")
    saved = asset.client.post(f"{BASE}/operations", json=body)
    if edit.startswith("missing-"):
        assert saved.status_code == 202 and saved.json()["status"] == "AWAITING_INPUT"
        operation = saved.json()["id"]
        url = f"{BASE}/operations/{operation}"
        assert case.host.store.existing_jobs() == []
        checked = asset.client.get(url).json()
        assert checked["status"] == "AWAITING_INPUT" and checked["last_host_sequence"] == 0
        assert not checked["credentials_received"]
        assert not asset.client.get(asset.path).json()["editable"]
        assert case.host.store.existing_jobs() == []
        reopened = asset.client.get(
            f"{BASE}/operations", params={"instance_id": str(asset.instance.id)}
        ).json()["items"]
        assert [row["operation_key"] for row in reopened] == [body["operation_key"]]
        from test_fe013k_asset_list_runtime import _acquire, _asset, _environment, _link
        session = asset.session
        pool = ensure_windows_asset_inventory(session)
        other = _asset(pool, 9901, 441)
        operator = User(name="Other operator")
        environment = _environment(session, "Other environment")
        session.add_all([other, operator, ProxmoxRefreshControl(id=1, enabled=False)])
        session.flush()
        _link(session, environment, other)
        session.commit()
        lease = _acquire(session, environment, operator)
        assert lease.workspace_instance_id == other.id
        confirmed = asset.client.post(url + "/resolve-input", json={})
        assert confirmed.status_code == 200, confirmed.text
        if edit == "missing-confirm-ack":
            assert confirmed.json()["status"] == "AWAITING_INPUT"
            assert not asset.client.get(asset.path).json()["editable"]
            confirmed = asset.client.get(url)
        assert confirmed.json()["reason_code"] == "INPUT_NOT_RECEIVED"
        assert confirmed.json()["status"] == confirmed.json()["stage"] == "FAILED"
        assert not confirmed.json()["credentials_received"]
        assert confirmed.json()["last_host_sequence"] == 1
        assert asset.client.get(asset.path).json()["editable"]
        assert asset.client.post(url + "/resolve-input", json={}).json()["status"] == "FAILED"
        assert asset.client.get(url).json()["reason_code"] == "INPUT_NOT_RECEIVED"
        assert case.host.store.load_job(operation)["reason_code"] == "INPUT_NOT_RECEIVED"
        assert "inspect" in commands and "begin-asset-update" not in commands
        assert case.adapter.asset_store.index() == {}
        assert not verified
        late = asset.client.post(f"{BASE}/operations", json=body)
        assert late.status_code == 409 and late.json()["error"]["code"] == "CREDENTIAL_INPUT_CONFLICT"
        assert case.host.store.load_job(operation)["status"] == "FAILED"
        assert asset.client.get(asset.path).json()["revision"] == profile["revision"]
        session.expire_all()
        assert lease.status == WorkspaceLeaseStatus.LEASED
        assert session.get(ResourceOnboardingOperation, UUID(operation)).active_reservation is None
        assert len(session.scalars(select(AuditLog).filter_by(
            action="RESOURCE_ONBOARDING_UPDATE_FAILED", object_id=UUID(operation)
        )).all()) == 1
        return
    assert saved.status_code == 202 and saved.json()["status"] == "QUEUED", saved.text
    operation = saved.json()["id"]
    store = case.host.store
    if edit != "legacy":
        if edit in {"lost-ack", "lost-readback"}:
            with pytest.raises(OSError):
                case.host._process(operation)
            if edit == "lost-readback":
                store.update_job(operation, status="NEEDS_ATTENTION", stage="NEEDS_ATTENTION",
                                 reason_code="CONFIG_EFFECT_UNKNOWN")
                observed = asset.client.get(f"{BASE}/operations/{operation}").json()
                assert observed["status"] == "NEEDS_ATTENTION"
                assert not asset.client.get(asset.path).json()["editable"]
            case.host._process(operation, confirm=True)
            assert commands.count("finish-asset-update") == 1
        else:
            case.host._process(operation)
        job = store.load_job(operation)
        expected = "FAILED" if edit == "rejected" else "COMPLETED"
        assert job["status"] == expected
        assert asset.client.get(f"{BASE}/operations/{operation}").json()["status"] == expected
        assert not {"begin-maintenance", "end-maintenance", "complete"} & set(commands)
        assert verified == {
            "rejected": [True], "lost-readback": [True, False, False],
        }.get(edit, [True, False])
        assert case.catalog.read_bytes() == case.raw
        assert "old-secret" not in str(store.journal(operation))
        assert not (Path(job["job_dir"]) / "credentials.json").exists()
        refreshed = asset.client.get(asset.path).json()
        assert refreshed["editable"] and "old-secret" not in str(refreshed)
        assert refreshed["port"] == (3389 if edit == "rejected" else 3392)
        assert (refreshed["revision"] == profile["revision"]) == (edit == "rejected")
        assert asset.session.get(GuacamoleMaintenanceFence, "GLOBAL").generation == 0
        return
    authorized = case.adapter._authorized(operation, ExecutionContext(store, operation))
    assert authorized["instance_id"] == str(asset.instance.id)
    case.adapter.connection_projection(authorized, store, expected=profile["revision"])
    job = store.load_job(operation)
    private = json.loads((Path(job["job_dir"]) / "credentials.json").read_bytes())
    assert "password" not in private
    candidate, _ = case.adapter._write_candidate(job, private, authorized)
    assert candidate.read_bytes() == case.raw.replace(b"port=3389", b"port=3392")
    assert "old-secret" not in str(store.journal(operation))
