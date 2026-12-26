"""An authenticated, lease-bound address lookup is required for every new RDP socket."""

from datetime import timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_workspace_leases import _seed
from test_workspace_leases import workspace_db as workspace_db

from app.api.dependencies import get_db
from app.core.config import get_settings
from app.db.models import (
    GuacamoleLaunchClaim,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    HospitalAccessGrant,
    WorkspaceLease,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
    utcnow,
)
from app.main import create_app
from app.proxmox.guest_network import GuestAddress
from app.workspaces import network
from app.workspaces.network import AssetNetwork, Observation

PATH = "/api/v1/guacamole/guest-endpoint"
HEADER = {"X-Guacamole-Control-Key": "synthetic-scoped-control-key"}


@pytest.mark.parametrize("reconnect", [False, True])
@pytest.mark.parametrize("mode", ["AUTO", "MANUAL", None])
def test_launch_claim_contract_for_old_and_new_gateways(workspace_db, monkeypatch, reconnect, mode):
    """Old clients omit the contract in both phases, including idempotent replays."""
    monkeypatch.setenv("APP_GUACAMOLE_CONTROL_KEY", HEADER["X-Guacamole-Control-Key"])
    get_settings.cache_clear()
    operator, _, env, asset, _ = _seed(workspace_db)
    with workspace_db.begin() as db:
        db.add(HospitalAccessGrant(user_id=operator.id, hospital_id=env.hospital_id))
        lease = WorkspaceLease(
            user_id=operator.id, workspace_instance_id=asset.id, remote_environment_id=env.id,
            status=WorkspaceLeaseStatus.DISCONNECTED if reconnect else WorkspaceLeaseStatus.LEASED,
            reason="synthetic", expected_end_at=utcnow() + timedelta(hours=1),
        )
        db.add(lease)
        db.flush()
        intent = GuacamoleLaunchIntent(
            lease_id=lease.id, launch_reference=f"remote-launch:{uuid4()}",
            connection_id=asset.guacamole_connection_id, idempotency_key_hash="f" * 64,
            request_fingerprint="e" * 64, catalog_digest="a" * 64,
            status=(GuacamoleLaunchIntentStatus.CONNECTED if reconnect
                    else GuacamoleLaunchIntentStatus.PENDING),
            expires_at=utcnow() + timedelta(minutes=2),
        )
        db.add(intent)
        db.add(WorkspaceLeaseSlot(workspace_instance_id=asset.id, lease_id=lease.id))
        if mode:
            db.add(AssetNetwork(
                instance_id=asset.id, node=asset.proxmox_node, vm_id=asset.proxmox_vm_id,
                connection_id=asset.guacamole_connection_id, mode=mode,
                vm_uuid=uuid4(), mac="02:00:00:00:00:01", subnet="172.22.41.0/24",
            ))

    def session():
        with workspace_db() as db:
            yield db

    app = create_app()
    app.dependency_overrides[get_db] = session
    url = "/api/v1/guacamole/launch-authorizations"
    base = {"lease_id": str(lease.id), "launch_reference": intent.launch_reference}
    auth = dict(base, redeem_attempt_id=str(uuid4()),
                operation="RECONNECT" if reconnect else "INITIAL_REDEEM")
    commit = dict(base, browser_session_digest="1" * 64)
    capability = {"endpoint_contract": "live-v1"}
    try:
        with TestClient(app) as client:
            assert client.post(url, json=auth | capability).status_code == 401
            if mode == "AUTO":
                assert client.post(url, json=auth, headers=HEADER).status_code == 409
                wrong = dict(auth, endpoint_contract="static")
                assert client.post(url, json=wrong, headers=HEADER).status_code == 422
                with workspace_db() as db:
                    assert not db.query(GuacamoleLaunchClaim).count()
            old_or_live = capability if mode == "AUTO" else {}
            response = client.post(url, json=auth | old_or_live, headers=HEADER)
            assert response.status_code == 200, response.text
            authorization = response.json()["authorization_id"]
            path = f"{url}/{authorization}/commit"
            if mode == "AUTO":
                assert client.post(url, json=auth, headers=HEADER).status_code == 409
                assert client.post(path, json=commit, headers=HEADER).status_code == 409
                with workspace_db() as db:
                    assert db.query(GuacamoleLaunchClaim).one().state == "AUTHORIZED"
            accepted = client.post(path, json=commit | old_or_live, headers=HEADER)
            assert accepted.status_code == 200 and accepted.json()["status"] == "COMMITTED"
            assert client.post(path, json=commit | capability, headers=HEADER).status_code == 200
            if mode == "AUTO":
                assert client.post(path, json=commit, headers=HEADER).status_code == 409
    finally:
        get_settings.cache_clear()


@pytest.mark.parametrize("reconnect", [True, False])
def test_live_open_claim_and_changing_guest(workspace_db, monkeypatch, reconnect):
    monkeypatch.setenv("APP_HOSPITAL_ACCESS_ENFORCED", "true")
    monkeypatch.setenv("APP_GUACAMOLE_CONTROL_KEY", HEADER["X-Guacamole-Control-Key"])
    get_settings.cache_clear()
    operator, _, env, asset, _ = _seed(workspace_db)
    try:
        now = utcnow()
        with workspace_db.begin() as db:
            grant = HospitalAccessGrant(user_id=operator.id, hospital_id=env.hospital_id)
            lease = WorkspaceLease(
                user_id=operator.id, workspace_instance_id=asset.id, remote_environment_id=env.id,
                allocated_proxmox_vm_id=asset.proxmox_vm_id,
                status=(WorkspaceLeaseStatus.DISCONNECTED if reconnect
                        else WorkspaceLeaseStatus.LEASED),
                reason="synthetic", started_at=now, expected_end_at=now + timedelta(hours=1),
            )
            db.add_all([grant, lease])
            db.flush()
            intent = GuacamoleLaunchIntent(
                lease_id=lease.id, launch_reference=f"remote-launch:{uuid4()}",
                connection_id=asset.guacamole_connection_id, idempotency_key_hash="f" * 64,
                request_fingerprint="e" * 64, catalog_digest="a" * 64,
                status=(GuacamoleLaunchIntentStatus.CONNECTED if reconnect
                        else GuacamoleLaunchIntentStatus.PENDING),
                expires_at=now + timedelta(minutes=2),
            )
            db.add(intent)
            claim = GuacamoleLaunchClaim(
                lease_id=lease.id, launch_reference=intent.launch_reference, state="COMMITTED",
                operation="RECONNECT" if reconnect else "INITIAL_REDEEM",
                redeem_attempt_id=uuid4(), browser_session_digest="1" * 64,
                claim_expires_at=now + timedelta(seconds=60),
            )
            db.add(claim)
            db.add(WorkspaceLeaseSlot(workspace_instance_id=asset.id, lease_id=lease.id))

        def session():
            with workspace_db() as db:
                yield db

        app = create_app()
        app.dependency_overrides[get_db] = session
        client = TestClient(app)
        body = {
            "lease_id": str(lease.id), "launch_reference": intent.launch_reference,
            "connection_id": asset.guacamole_connection_id,
            "browser_session_digest": claim.browser_session_digest,
            "catalog_digest": intent.catalog_digest, "authorization_id": str(claim.id),
            "operation": claim.operation, "request_id": str(uuid4()),
        }
        assert client.post(PATH, json=body).status_code == 401

        def post(**changes):
            return client.post(PATH, json={**body, **changes}, headers=HEADER)

        assert post(hostname="172.22.41.9").status_code == 422
        for wrong in (
            {"connection_id": "wrong"}, {"browser_session_digest": "2" * 64},
            {"authorization_id": str(uuid4())}, {"catalog_digest": "b" * 64},
            {"launch_reference": "wrong"},
            {"operation": "INITIAL_REDEEM" if reconnect else "RECONNECT"},
        ):
            assert post(**wrong).status_code == 409
        manual = post()
        assert manual.status_code == 200 and manual.headers["Cache-Control"] == "no-store"
        assert manual.json()["mode"] == "MANUAL" and manual.json()["hostname"] == ""

        with workspace_db.begin() as db:
            db.add(AssetNetwork(
                instance_id=asset.id, node=asset.proxmox_node, vm_id=asset.proxmox_vm_id,
                connection_id=asset.guacamole_connection_id, mode="AUTO",
                vm_uuid=uuid4(), mac="02:00:00:00:00:01", subnet="172.22.41.0/24",
            ))
        results = iter(["172.22.41.21", "172.22.41.33", None, "172.22.41.54"])

        def lookup(binding, policy, settings, session):
            assert binding.instance_id == asset.id
            address = next(results)
            if address is None:
                return Observation(utcnow(), None, "DHCP_PENDING")
            if address == "172.22.41.54":
                # A policy revocation during PVE I/O must not deliver a host.
                with workspace_db.begin() as db:
                    db.delete(db.get(HospitalAccessGrant, grant.id))
            return Observation(utcnow(), GuestAddress(policy.vm_uuid, policy.mac, address), None)

        monkeypatch.setattr(network, "inspect_address", lookup)
        for host in ("172.22.41.21", "172.22.41.33"):
            request_id = str(uuid4())
            result = post(request_id=request_id)
            assert result.status_code == 200, result.text
            data = result.json()
            assert data["request_id"] == request_id and data["mode"] == "AUTO"
            assert data["hostname"] == host
            assert set(data) == {
                "request_id", "lease_id", "connection_id", "mode", "hostname", "expires_at"
            }
        failure = post()
        assert failure.status_code == 409 and "172.22.41." not in failure.text
        revoked = post()
        assert revoked.status_code in (403, 404) and "172.22.41." not in revoked.text
    finally:
        get_settings.cache_clear()
