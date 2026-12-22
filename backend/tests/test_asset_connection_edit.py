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
    Hospital,
    ProxmoxStatus,
    RemoteEnvironment,
    ResourceOnboardingOperation,
    User,
    UserRole,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
    utcnow,
)
from app.registration_source import RegistrationSource
from app.workspaces import onboarding_rpc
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


def test_admin_edit_to_host_candidate_with_real_cli(asset, tmp_path, monkeypatch, capsys):
    tools = Path(__file__).resolve().parents[2] / "tools"
    monkeypatch.syspath_prepend(str(tools))
    monkeypatch.syspath_prepend(str(tools / "tests"))
    from runtime_release.onboarding import ExecutionContext, encode_json_frame, parse_json_frame
    from test_onboarding_connection_edit import fixture

    case = fixture(tmp_path, "test-profile")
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

    def invoke(action, identity, data):
        monkeypatch.setattr(cli, "_read_onboarding_stdin", lambda: data)
        status = cli.resource_onboarding_command(action, identity)
        result = json.loads(capsys.readouterr().out)
        assert status == 0, result
        return result

    monkeypatch.setattr(cli, "_fresh_onboarding_pve_proof", observe)
    case.adapter.cli = SimpleNamespace(invoke=invoke, argv=lambda action, identity: [action])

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
            self.output = encode_json_frame(case.host._dispatch(parse_json_frame(raw)))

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
    assert saved.status_code == 202 and saved.json()["status"] == "QUEUED", saved.text
    operation = saved.json()["id"]
    store = case.host.store
    authorized = case.adapter._authorized(operation, ExecutionContext(store, operation))
    assert authorized["instance_id"] == str(asset.instance.id)
    case.adapter.connection_projection(authorized, store, expected=profile["revision"])
    job = store.load_job(operation)
    private = json.loads((Path(job["job_dir"]) / "credentials.json").read_bytes())
    assert "password" not in private
    candidate, _ = case.adapter._write_candidate(job, private, authorized)
    assert candidate.read_bytes() == case.raw.replace(b"port=3389", b"port=3392")
    assert "old-secret" not in str(store.journal(operation))
