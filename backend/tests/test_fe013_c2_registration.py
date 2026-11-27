import json
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy import select
from test_workspace_leases import _client, _seed
from test_workspace_leases import workspace_db as workspace_db

from app.core.config import get_settings
from app.db.models import AuditLog, ProxmoxStatus, WorkspaceInstance
from app.proxmox.provider import FakeProxmoxProvider, ProxmoxVmSnapshot
from app.registration_source import SourceError, parse_source, selection_marker
from app.workspaces.registration import admission_reason


@pytest.fixture
def c2(monkeypatch, workspace_db):
    operator, admin, environment, legacy, _ = _seed(workspace_db)
    marker = str(uuid4())
    projection = {
        "version": 1,
        "state": "ACTIVE",
        "source_version_marker": marker,
        "declarations": [
            {
                "provider": "primary",
                "proxmox_node": "synthetic-node",
                "proxmox_vm_id": 901,
                "connection_id": "synthetic-new-cid",
                "certificate_policy": "STRICT",
            }
        ],
    }
    monkeypatch.setenv("APP_REGISTRATION_SOURCE_JSON", json.dumps(projection))
    monkeypatch.setenv("APP_REGISTRATION_ENABLED", "true")
    get_settings.cache_clear()
    vm = ProxmoxVmSnapshot(
        "synthetic-node",
        901,
        "Source name",
        ProxmoxStatus.RUNNING,
        None,
        None,
        None,
        None,
        datetime.now(timezone.utc).replace(tzinfo=None),
    )
    provider = FakeProxmoxProvider({(vm.node, vm.vm_id): vm})
    yield workspace_db, operator, admin, environment, legacy, marker, provider
    get_settings.cache_clear()


def selected_payload(environment, marker, provider):
    vm = next(iter(provider.snapshots.values()))
    return {
        "dedicated_environment_id": str(environment.id),
        "proxmox_node": vm.node,
        "proxmox_vm_id": vm.vm_id,
        "guacamole_connection_id": "synthetic-new-cid",
        "pve_selection_marker": selection_marker(vm.node, vm.vm_id, vm.name, vm.status.value),
        "rdp_source_version_marker": marker,
        "vm_name": "Browser cannot choose name",
        "vm_ip": "192.0.2.250",
    }


def test_sources_post_readback_and_consumed_declaration(c2):
    factory, user, admin, env, legacy, marker, provider = c2
    with _client(factory, user=user, admin=admin, proxmox_provider=provider) as client:
        sources = client.get("/api/v1/admin/workspace-registration/pve-instances").json()
        assert sources["total"] == 1 and set(sources["items"][0]) == {
            "node",
            "vm_id",
            "name",
            "status",
            "selection_marker",
        }
        path = "/api/v1/admin/workspace-registration/rdp-options"
        params = {"proxmox_node": "synthetic-node", "proxmox_vm_id": 901}
        result = client.get(path, params=params)
        assert result.headers["Cache-Control"] == "no-store"
        options = result.json()
        assert options["asset_resolution"] == "USE_APPROVED"
        assert options["asset_resolution_reason"] is None
        assert options["registered_instance_id"] is None
        assert options["items"][0]["connection_id"] == "synthetic-new-cid"
        other_node = client.get(path, params={**params, "proxmox_node": "other-node"}).json()
        assert other_node["asset_resolution"] == "NEW_CONNECTION"
        assert other_node["asset_resolution_reason"] is None
        assert other_node["registered_instance_id"] is None
        assert other_node["items"] == []
        response = client.post(
            "/api/v1/workspace-instances",
            json={**selected_payload(env, marker, provider), "vm_power_enabled": False},
        )
        assert response.status_code == 201, response.text
        body = response.json()
        assert body["vm_power_enabled"] is False and body["vm_power_revision"] == 0
        edit = client.patch("/api/v1/workspace-instances/" + body["id"], json={
            "vm_power_enabled": True, "vm_power_revision": 0,
        })
        assert edit.json()["vm_power_enabled"] is True and edit.json()["vm_power_revision"] == 1
        assert client.patch("/api/v1/workspace-instances/" + body["id"], json={
            "vm_power_enabled": False, "vm_power_revision": 0,
        }).status_code == 409
        assert (
            body["vm_name"] == "Source name"
            and body["vm_ip"] is None
            and body["status"] == "MAINTENANCE"
        )
        registered = client.get(path, params=params).json()
        assert registered["reason"] == "NO_APPROVED_UNBOUND_TARGETS"
        assert registered["asset_resolution"] == "REGISTERED"
        assert registered["asset_resolution_reason"] is None
        assert registered["registered_instance_id"] == body["id"]
        duplicate = client.post(
            "/api/v1/workspace-instances", json=selected_payload(env, marker, provider)
        )
        assert duplicate.status_code == 409
        assert (
            client.patch(
                "/api/v1/workspace-instances/" + body["id"], json={"proxmox_vm_id": 902}
            ).status_code
            == 409
        )
        assert (
            client.patch(
                "/api/v1/workspace-instances/" + body["id"],
                json={"proxmox_vm_id": 901, "guacamole_connection_id": ""},
            ).status_code
            == 200
        )
        ordinary = client.get("/api/v1/workspace-instances/" + body["id"]).json()
        assert "registration_source_marker" not in ordinary and "proxmox_node" not in ordinary
    with factory() as session:
        row = session.scalar(
            select(WorkspaceInstance).where(WorkspaceInstance.proxmox_vm_id == 901)
        )
        assert row.registration_source_marker == marker
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.object_id == row.id, AuditLog.action == "WORKSPACE_INSTANCE_CREATED"
            )
        )
        assert audit.change_summary["registration_sources"]["rdp_source_version_marker"] == marker
        assert admission_reason(session.get(WorkspaceInstance, legacy.id)) is None


@pytest.mark.parametrize("state", ["missing", "staged", "duplicate", "disabled"])
def test_asset_resolution_keeps_existing_asset_visible_when_approval_source_is_unavailable(
    c2, monkeypatch, state
):
    factory, user, admin, _, legacy, _, provider = c2
    source = json.loads(get_settings().registration_source_json)
    if state == "missing":
        monkeypatch.delenv("APP_REGISTRATION_SOURCE_JSON")
    elif state == "staged":
        source["state"] = "STAGED"
        monkeypatch.setenv("APP_REGISTRATION_SOURCE_JSON", json.dumps(source))
    elif state == "duplicate":
        source["declarations"].append(
            {**source["declarations"][0], "connection_id": "duplicate-mapping"}
        )
        monkeypatch.setenv("APP_REGISTRATION_SOURCE_JSON", json.dumps(source))
    else:
        monkeypatch.setenv("APP_REGISTRATION_ENABLED", "false")
    get_settings.cache_clear()
    with _client(factory, user=user, admin=admin, proxmox_provider=provider) as client:
        path = "/api/v1/admin/workspace-registration/rdp-options"
        registered = client.get(
            path,
            params={"proxmox_node": legacy.proxmox_node, "proxmox_vm_id": legacy.proxmox_vm_id},
        ).json()
        unregistered = client.get(
            path, params={"proxmox_node": "synthetic-node", "proxmox_vm_id": 901}
        ).json()
        assert registered["availability"] == unregistered["availability"] == "UNAVAILABLE"
        assert registered["reason"] == "CATALOG_OPTION_SOURCE_UNAVAILABLE"
        assert unregistered["reason"] == registered["reason"]
        assert registered["asset_resolution"] == "REGISTERED"
        assert registered["asset_resolution_reason"] is None
        assert registered["registered_instance_id"] == str(legacy.id)
        assert unregistered["asset_resolution"] == "BLOCKED"
        assert unregistered["asset_resolution_reason"] == "CATALOG_OPTION_SOURCE_UNAVAILABLE"
        assert unregistered["registered_instance_id"] is None
        assert unregistered["items"] == []


@pytest.mark.parametrize(
    "policy,site_enabled,already_bound,decision,blocker",
    [
        ("STRICT", False, True, "BLOCKED", "APPROVED_RDP_CONNECTION_ALREADY_BOUND"),
        (
            "TEST_DEDICATED_EXCEPTION",
            True,
            False,
            "BLOCKED",
            "APPROVED_RDP_POLICY_INCOMPATIBLE_WITH_INVENTORY",
        ),
        (
            "COMPANY_TEST_VM_EXCEPTION",
            False,
            False,
            "BLOCKED",
            "COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_DISABLED",
        ),
        ("COMPANY_TEST_VM_EXCEPTION", True, False, "USE_APPROVED", None),
    ],
)
def test_asset_resolution_blocks_incompatible_inventory_routes_without_changing_legacy_options(
    c2, monkeypatch, policy, site_enabled, already_bound, decision, blocker
):
    factory, user, admin, _, legacy, marker, provider = c2
    source = json.loads(get_settings().registration_source_json)
    declaration = source["declarations"][0]
    declaration["certificate_policy"] = policy
    if already_bound:
        declaration["connection_id"] = legacy.guacamole_connection_id
    monkeypatch.setenv("APP_REGISTRATION_SOURCE_JSON", json.dumps(source))
    monkeypatch.setenv(
        "APP_COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_ENABLED", str(site_enabled).lower()
    )
    get_settings.cache_clear()
    with _client(factory, user=user, admin=admin, proxmox_provider=provider) as client:
        result = client.get(
            "/api/v1/admin/workspace-registration/rdp-options",
            params={"proxmox_node": "synthetic-node", "proxmox_vm_id": 901},
        )
        assert result.status_code == 200, result.text
        options = result.json()
        assert options["availability"] == "AVAILABLE"
        assert options["source_version_marker"] == marker
        assert options["asset_resolution"] == decision
        assert options["asset_resolution_reason"] == blocker
        assert options["registered_instance_id"] is None
        if already_bound:
            assert options["items"] == []
            assert options["reason"] == "NO_APPROVED_UNBOUND_TARGETS"
        else:
            assert options["reason"] is None
            assert options["items"][0]["compatibility_marker"] == policy


def test_registration_inherits_confirmed_pool_version_before_pool_is_enabled(c2):
    factory, user, admin, env, _, marker, provider = c2
    with _client(factory, user=user, admin=admin, proxmox_provider=provider) as client:
        response = client.post(
            "/api/v1/workspace-pools",
            json={"name": "first-member-pool", "compatibility_key": "original-policy"},
        )
        assert response.status_code == 201, response.text
        pool = response.json()
        assert pool["enabled"] is False
        assert "compatibility_key" not in pool

        response = client.patch(
            f"/api/v1/workspace-pools/{pool['id']}",
            json={"compatibility_key": "current-policy"},
        )
        assert response.status_code == 200, response.text
        current = response.json()
        payload = selected_payload(env, marker, provider)
        payload.pop("dedicated_environment_id")
        payload.update(pool_id=pool["id"], pool_config_version=pool["pool_config_version"])
        rejected = client.post("/api/v1/workspace-instances", json=payload)
        assert rejected.status_code == 409
        assert rejected.json()["error"]["code"] == "WORKSPACE_POOL_CONFIGURATION_CHANGED"

        payload["pool_config_version"] = current["pool_config_version"]
        accepted = client.post("/api/v1/workspace-instances", json=payload)
        assert accepted.status_code == 201, accepted.text
        assert accepted.json()["compatibility_key"] == "current-policy"
        assert accepted.json()["status"] == "MAINTENANCE"
        assert accepted.json()["reuse_status"] == "CLEANUP_REQUIRED"


@pytest.mark.parametrize(
    "change",
    [
        {"status": "AVAILABLE"},
        {"guacamole_connection_id": None},
        {"rdp_source_version_marker": str(uuid4())},
        {"proxmox_vm_id": 902},
        {"pve_selection_marker": "0" * 64},
    ],
)
def test_registration_rejects_raw_or_changed_sources_without_partial_write(c2, change):
    factory, user, admin, env, legacy, marker, provider = c2
    with _client(factory, user=user, admin=admin, proxmox_provider=provider) as client:
        payload = {**selected_payload(env, marker, provider), **change}
        result = client.post("/api/v1/workspace-instances", json=payload)
        assert result.status_code in (409, 422)
    with factory() as session:
        assert (
            session.scalar(
                select(WorkspaceInstance).where(WorkspaceInstance.proxmox_node == "synthetic-node")
            )
            is None
        )


def test_auth_before_discovery_and_no_pve_for_options(c2):
    factory, user, admin, env, legacy, marker, provider = c2
    with _client(factory, user=user, proxmox_provider=provider) as client:
        assert client.get("/api/v1/admin/workspace-registration/pve-instances").status_code == 403
    assert provider.discovery_calls == 0
    with _client(factory, user=user, admin=admin, proxmox_provider=provider) as client:
        assert (
            client.get(
                "/api/v1/admin/workspace-registration/rdp-options",
                params={"proxmox_node": "synthetic-node", "proxmox_vm_id": 901},
            ).status_code
            == 200
        )
    assert provider.discovery_calls == 0


def test_unrelated_vm_changes_do_not_stale_selection_and_legacy_survives_revocation(
    c2, monkeypatch
):
    factory, user, admin, env, legacy, marker, provider = c2
    payload = selected_payload(env, marker, provider)
    provider.snapshots[("other", 999)] = ProxmoxVmSnapshot(
        "other",
        999,
        "Other",
        ProxmoxStatus.STOPPED,
        None,
        None,
        None,
        None,
        datetime.now(timezone.utc).replace(tzinfo=None),
    )
    with _client(factory, user=user, admin=admin, proxmox_provider=provider) as client:
        assert client.post("/api/v1/workspace-instances", json=payload).status_code == 201
    monkeypatch.setenv("APP_REGISTRATION_ENABLED", "false")
    get_settings.cache_clear()
    with factory() as session:
        new = session.scalar(
            select(WorkspaceInstance).where(WorkspaceInstance.proxmox_node == "synthetic-node")
        )
        assert admission_reason(new) == "CATALOG_OPTION_SOURCE_UNAVAILABLE"
        assert admission_reason(session.get(WorkspaceInstance, legacy.id)) is None


def test_projection_is_strict_and_never_accepts_credential_fields():
    with pytest.raises(SourceError):
        parse_source('{"version":1,"version":1}')
    with pytest.raises(SourceError):
        parse_source(
            {
                "version": 1,
                "state": "ACTIVE",
                "source_version_marker": str(uuid4()),
                "declarations": [],
                "password": "not-allowed",
            }
        )


def test_source_revocation_blocks_new_admission_but_keeps_existing_lease_replay_renew_and_release(
    c2, monkeypatch
):
    factory, user, admin, env, legacy, marker, provider = c2
    from app.db.models import WorkspaceInstanceStatus

    with factory() as session:
        session.get(WorkspaceInstance, legacy.id).status = WorkspaceInstanceStatus.MAINTENANCE
        session.commit()
    with _client(factory, user=user, admin=admin, proxmox_provider=provider) as client:
        created = client.post(
            "/api/v1/workspace-instances", json=selected_payload(env, marker, provider)
        )
        assert created.status_code == 201, created.text
        iid = created.json()["id"]
        refreshed = client.post("/api/v1/workspace-instances/" + iid + "/proxmox-refresh")
        assert refreshed.status_code == 200, refreshed.text
        opened = client.patch("/api/v1/workspace-instances/" + iid, json={"status": "AVAILABLE"})
        assert opened.status_code == 200, opened.text
        request = {
            "duration_minutes": 30,
            "reason": "synthetic C2 lease",
            "idempotency_key": "synthetic-c2-acquire",
        }
        leased = client.post("/api/v1/remote-environments/" + str(env.id) + "/leases", json=request)
        assert leased.status_code == 201, leased.text
        lid = leased.json()["id"]
        assert leased.json()["workspace_instance_id"] == iid
        monkeypatch.setenv("APP_REGISTRATION_ENABLED", "false")
        get_settings.cache_clear()
        replay = client.post("/api/v1/remote-environments/" + str(env.id) + "/leases", json=request)
        assert replay.status_code == 201 and replay.json()["id"] == lid
        renewed = client.post(
            "/api/v1/leases/" + lid + "/renew",
            json={"duration_minutes": 5, "idempotency_key": "synthetic-c2-renew"},
        )
        assert renewed.status_code == 200, renewed.text
        released = client.post("/api/v1/leases/" + lid + "/release")
        assert released.status_code == 200, released.text
        blocked = client.post(
            "/api/v1/remote-environments/" + str(env.id) + "/leases",
            json={**request, "idempotency_key": "synthetic-c2-new-after-revoke"},
        )
        assert blocked.status_code == 409
