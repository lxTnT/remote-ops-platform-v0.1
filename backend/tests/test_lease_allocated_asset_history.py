"""Preserve the allocated VM through a release and a supported rebind."""

from dataclasses import replace
from uuid import uuid4

from sqlalchemy import select
from test_fe013_c3_bindings import c3 as _c3_fixture
from test_fe013_c3_bindings import command
from test_fe013_c3_bindings import workspace_db as _workspace_db_fixture
from test_workspace_leases import _client

from app.api.workspaces import get_guacamole_provider
from app.db.models import WorkspaceInstance
from app.guacamole.provider import FakeGuacamoleProvider

c3 = _c3_fixture
workspace_db = _workspace_db_fixture
LEASES = "/api/v1/admin/workspace-leases"


def _assert_history(client, expected):
    listing = client.get(LEASES, params={"scope": "history", "status": "RELEASED"})
    assert listing.status_code == 200, listing.text
    assert {
        item["lease_id"]: item["allocated_asset"] for item in listing.json()["items"]
    } == expected
    for lease_id, asset in expected.items():
        vm = asset["proxmox_vm_id"]
        for keyword in (str(vm), f"VM{vm}", f"VM {vm}", asset["vm_name"]):
            page = client.get(
                LEASES, params={"scope": "history", "asset": keyword, "limit": 1}
            ).json()
            assert page["total"] == 1
            assert page["items"][0]["lease_id"] == lease_id
        options = client.get(
            "/api/v1/admin/workspace-lease-options",
            params={"scope": "history", "kind": "asset", "q": f"VM{vm}"},
        )
        assert [row["value"] for row in options.json()["items"]] == [str(vm)]
        response = client.get(f"{LEASES}/{lease_id}/audit-timeline")
        assert response.status_code == 200, response.text
        detail = response.json()["lease"]
        assert detail["status"] == "RELEASED"
        assert detail["allocated_asset"] == asset


def _refresh_and_open(client, asset_path, *, pooled):
    refreshed = client.post(f"{asset_path}/proxmox-refresh")
    assert refreshed.status_code == 200, refreshed.text
    if pooled:
        opened = client.post(
            f"{asset_path}/reuse-verifications",
            json={"idempotency_key": str(uuid4()), "confirmed": True},
        )
    else:
        opened = client.patch(asset_path, json={"status": "AVAILABLE"})
    assert opened.status_code == 200, opened.text
    assert opened.json()["status"] == "AVAILABLE"


def _acquire_and_release(client, environment_id, instance_id):
    acquired = client.post(
        f"/api/v1/remote-environments/{environment_id}/leases",
        json={"idempotency_key": str(uuid4()), "reason": "Synthetic lease allocation history"},
    )
    assert acquired.status_code == 201, acquired.text
    assert acquired.json()["workspace_instance_id"] == str(instance_id)
    lease_id = acquired.json()["id"]
    released = client.post(f"/api/v1/leases/{lease_id}/release")
    assert released.status_code == 200, released.text
    assert released.json()["status"] == "RELEASED"
    return lease_id


def test_lease_history_keeps_original_asset_after_rebind_and_reallocation(c3):
    original = c3.instance
    c3.provider.snapshots[(original.proxmox_node, original.proxmox_vm_id)] = replace(
        c3.target,
        node=original.proxmox_node,
        vm_id=original.proxmox_vm_id,
        name="Provider display name",
    )
    asset_path = f"/api/v1/workspace-instances/{original.id}"
    first_asset = {"proxmox_vm_id": original.proxmox_vm_id, "vm_name": original.vm_name}
    second_asset = {"proxmox_vm_id": c3.target.vm_id, "vm_name": "Renamed allocation asset"}
    pooled = original.pool_id is not None
    with _client(c3.factory, user=c3.user, admin=c3.admin, proxmox_provider=c3.provider) as client:
        client.app.dependency_overrides[get_guacamole_provider] = lambda: FakeGuacamoleProvider()
        if pooled:
            with c3.factory() as session:
                spare_id = session.scalars(
                    select(WorkspaceInstance.id).where(
                        WorkspaceInstance.pool_id == original.pool_id,
                        WorkspaceInstance.id != original.id,
                    )
                ).one()
            spare = client.patch(
                f"/api/v1/workspace-instances/{spare_id}", json={"status": "MAINTENANCE"}
            )
            assert spare.status_code == 200, spare.text
        _refresh_and_open(client, asset_path, pooled=pooled)
        first_id = _acquire_and_release(client, c3.environment.id, original.id)
        # The first release is visible even though this asset has never been rebound.
        _assert_history(client, {first_id: first_asset})

        maintained = client.patch(asset_path, json={"status": "MAINTENANCE"})
        assert maintained.status_code == 200, maintained.text
        rebound = client.post(f"{c3.path}/rebindings", json=command(c3))
        assert rebound.status_code == 200, rebound.text
        assert rebound.json()["current"]["proxmox_vm_id"] == c3.target.vm_id
        renamed = client.patch(asset_path, json={"vm_name": second_asset["vm_name"]})
        assert renamed.status_code == 200, renamed.text
        _refresh_and_open(client, asset_path, pooled=pooled)
        second_id = _acquire_and_release(client, c3.environment.id, original.id)
        assert second_id != first_id
        _assert_history(client, {first_id: first_asset, second_id: second_asset})
