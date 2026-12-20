"""C3 production API/transaction/history tests with isolated synthetic SQLite IO."""

from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session
from test_workspace_leases import _client, _seed
from test_workspace_leases import workspace_db as _workspace_db_fixture

from app.api.workspaces import WorkspaceRebindRequest
from app.core.config import get_settings
from app.db.models import (
    AuditLog,
    FileTransferRecord,
    GuacamoleLaunchClaim,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    GuacamoleMaintenanceFence,
    GuacamoleRevokeOutbox,
    RemoteEnvironment,
    RemoteSession,
    TransferDirection,
    TransferStatus,
    User,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
    utcnow,
)
from app.proxmox.provider import FakeProxmoxProvider, ProxmoxStatus, ProxmoxVmSnapshot
from app.registration_source import parse_source, selection_marker
from app.workspaces import bindings
from app.workspaces.reuse import binding_fingerprint

workspace_db = _workspace_db_fixture


@pytest.fixture(params=[False, True], ids=["dedicated", "pool"])
def c3(request, monkeypatch, workspace_db):
    user, admin, environment, instance, second = _seed(workspace_db, pooled=request.param)
    marker = str(uuid4())
    target = ProxmoxVmSnapshot(
        "c3-prepared-node",
        990_013,
        "Provider name must not replace business name",
        ProxmoxStatus.RUNNING,
        None,
        None,
        None,
        None,
        utcnow(),
    )

    def declaration(node, vmid, cid):
        return {
            "provider": "primary",
            "proxmox_node": node,
            "proxmox_vm_id": vmid,
            "connection_id": cid,
            "certificate_policy": "STRICT",
        }

    source = {
        "version": 1,
        "state": "ACTIVE",
        "source_version_marker": marker,
        "declarations": [
            declaration(
                instance.proxmox_node, instance.proxmox_vm_id, instance.guacamole_connection_id
            ),
            declaration(target.node, target.vm_id, "c3-prepared-cid"),
        ],
    }
    monkeypatch.setenv("APP_REGISTRATION_SOURCE_JSON", json.dumps(source))
    monkeypatch.setenv("APP_REGISTRATION_ENABLED", "true")
    get_settings.cache_clear()
    with workspace_db() as session:
        resource = session.get(WorkspaceInstance, instance.id)
        resource.status = WorkspaceInstanceStatus.MAINTENANCE
        resource.registration_source_marker = marker
        resource.reuse_verified_at = utcnow()
        resource.reuse_verified_by = admin.id
        resource.reuse_verification_key_hash = "a" * 64
        session.commit()
    provider = FakeProxmoxProvider({(target.node, target.vm_id): target})
    yield SimpleNamespace(
        factory=workspace_db,
        user=user,
        admin=admin,
        environment=environment,
        instance=instance,
        provider=provider,
        source=source,
        target=target,
        path=f"/api/v1/admin/workspace-instances/{instance.id}",
    )
    get_settings.cache_clear()


def command(c):
    with c.factory() as session:
        resource = session.get(WorkspaceInstance, c.instance.id)
        marker = bindings.binding_marker(resource, parse_source(c.source))
    return {
        "idempotency_key": str(uuid4()),
        "expected_binding_marker": marker,
        "rdp_source_version_marker": c.source["source_version_marker"],
        "pve_selection_marker": selection_marker(
            c.target.node, c.target.vm_id, c.target.name, c.target.status.value
        ),
        "proxmox_node": c.target.node,
        "proxmox_vm_id": c.target.vm_id,
        "guacamole_connection_id": "c3-prepared-cid",
    }


def add_old_lease(c, *, status=WorkspaceLeaseStatus.RELEASED, fingerprint=True):
    with c.factory() as session:
        instance = session.get(WorkspaceInstance, c.instance.id)
        environment = session.get(RemoteEnvironment, c.environment.id)
        lease = WorkspaceLease(
            id=uuid4(),
            workspace_instance_id=instance.id,
            remote_environment_id=environment.id,
            user_id=c.user.id,
            status=status,
            reason="synthetic C3 history",
            started_at=utcnow() - timedelta(hours=1),
            expected_end_at=utcnow() + timedelta(hours=1),
            released_at=utcnow() if status == WorkspaceLeaseStatus.RELEASED else None,
        )
        if fingerprint:
            pool = (
                session.get(bindings.WorkspacePool, instance.pool_id) if instance.pool_id else None
            )
            lease.release_binding_fingerprint = binding_fingerprint(environment, instance, pool)
        session.add(lease)
        session.commit()
        return lease


def test_normal_rebind_replay_and_exact_common_history(c3):
    c = c3
    old = add_old_lease(c)
    unknown = add_old_lease(c, fingerprint=False)
    body = command(c)
    with _client(c.factory, user=c.user, admin=c.admin, proxmox_provider=c.provider) as client:
        options = client.get(c.path + "/rebind-options")
        assert options.status_code == 200, options.text
        assert (
            options.json()["total"] == 1
            and options.json()["expected_binding_marker"] == body["expected_binding_marker"]
        )
        result = client.post(c.path + "/rebindings", json=body)
        assert result.status_code == 200, result.text
        first = result.json()
        assert not first["idempotent_replay"]
        assert first["current"]["status"] == "MAINTENANCE" and first["current"]["reuse_status"] == (
            "CLEANUP_REQUIRED" if c.instance.pool_id else "READY"
        )
        assert (
            first["current"]["vm_name"] == c.instance.vm_name and first["current"]["vm_ip"] is None
        )
        assert (
            first["record"]["before"]["guacamole_connection_id"]
            == c.instance.guacamole_connection_id
        )
        assert first["record"]["after"]["guacamole_connection_id"] == "c3-prepared-cid"
        assert (
            client.patch(
                f"/api/v1/workspace-instances/{c.instance.id}", json={"proxmox_vm_id": 77}
            ).status_code
            == 409
        )
        with c.factory() as session:
            session.get(User, c.admin.id).name = "Directory name changed after binding action"
            session.commit()
        replay = client.post(c.path + "/rebindings", json=body)
        assert replay.status_code == 200, replay.text
        assert (
            replay.json()["idempotent_replay"]
            and replay.json()["record"]["id"] == first["record"]["id"]
        )
        conflict = client.post(c.path + "/rebindings", json=body | {"proxmox_vm_id": 123})
        assert replay.json()["record"] == first["record"]
        assert conflict.status_code == 409
        assert conflict.json()["error"]["code"] == "REBIND_IDEMPOTENCY_CONFLICT"
        history = client.get(c.path + "/binding-history", params={"limit": 1}).json()
        assert history["total"] == 1 and len(history["items"]) == 1
        mine = client.get("/api/v1/leases/mine", params={"scope": "history"}).json()["items"]
        by_id = {x["id"]: x for x in mine}
        assert by_id[str(old.id)]["binding_history_state"] == "RECORDED"
        assert by_id[str(unknown.id)]["binding_history_state"] == "UNKNOWN"
        assert "guacamole_connection_id" not in json.dumps(
            mine
        ) and "proxmox_node" not in json.dumps(mine)
        rows = client.get("/api/v1/admin/workspace-leases").json()["items"]
        by_id = {x["lease_id"]: x for x in rows}
        assert (
            by_id[str(old.id)]["historical_binding"]["guacamole_connection_id"]
            == c.instance.guacamole_connection_id
        )
        # This pair predates allocation snapshots. Only the authenticated old
        # binding can be found by VM number; the unknown lease stays unknown.
        original_vm = by_id[str(old.id)]["historical_binding"]["proxmox_vm_id"]
        for vm, expected in [(original_vm, [str(old.id)]), (c.target.vm_id, [])]:
            filtered = client.get(
                "/api/v1/admin/workspace-leases",
                params={"scope": "history", "asset": f"VM {vm}"},
            ).json()
            assert [row["lease_id"] for row in filtered["items"]] == expected
        assert by_id[str(old.id)]["proxmox"] is None and by_id[str(unknown.id)]["vm_name"] is None
    with c.factory() as session:
        resource = session.get(WorkspaceInstance, c.instance.id)
        assert (
            resource.observation_binding_revision == 1
            and resource.proxmox_status_reason == "binding_changed"
        )
        assert resource.reuse_verified_at is None and resource.reuse_verification_key_hash is None
        assert (
            session.scalar(
                select(func.count(AuditLog.id)).where(AuditLog.action == bindings.ACTION)
            )
            == 1
        )
        assert (
            session.get(WorkspaceLease, old.id).release_binding_fingerprint
            == old.release_binding_fingerprint
        )


def test_normal_api_round_trip_keeps_old_lease_technical_identity(c3):
    c = c3
    old = add_old_lease(c)
    unknown = add_old_lease(c, fingerprint=False)
    original = ProxmoxVmSnapshot(
        c.instance.proxmox_node,
        c.instance.proxmox_vm_id,
        "Original provider display name",
        ProxmoxStatus.RUNNING,
        None,
        None,
        None,
        None,
        utcnow(),
    )
    c.provider.snapshots[(original.node, original.vm_id)] = original
    with c.factory() as session:
        lease_before = {
            col.key: getattr(session.get(WorkspaceLease, old.id), col.key)
            for col in WorkspaceLease.__table__.columns
        }
    with _client(c.factory, user=c.user, admin=c.admin, proxmox_provider=c.provider) as client:
        first = client.post(c.path + "/rebindings", json=command(c))
        assert first.status_code == 200, first.text
        with c.factory() as session:
            record = session.scalar(select(AuditLog).where(AuditLog.action == bindings.ACTION))
            first_summary = json.loads(json.dumps(record.change_summary))
        options = client.get(c.path + "/rebind-options")
        assert options.status_code == 200, options.text
        payload = options.json()
        target = next(x for x in payload["items"] if x["proxmox_vm_id"] == original.vm_id)
        body = {
            "idempotency_key": str(uuid4()),
            "expected_binding_marker": payload["expected_binding_marker"],
            "rdp_source_version_marker": payload["source_version_marker"],
            **{
                k: target[k]
                for k in (
                    "proxmox_node",
                    "proxmox_vm_id",
                    "guacamole_connection_id",
                    "pve_selection_marker",
                )
            },
        }
        second = client.post(c.path + "/rebindings", json=body)
        assert second.status_code == 200, second.text
        assert second.json()["current"]["status"] == "MAINTENANCE"
        assert first.json()["record"]["before"]["observation_binding_revision"] == 0
        assert second.json()["record"]["after"]["observation_binding_revision"] == 2
        mine = client.get("/api/v1/leases/mine", params={"scope": "history"})
        assert mine.status_code == 200, mine.text
        own = {row["id"]: row for row in mine.json()["items"]}
        assert own[str(old.id)]["binding_history_state"] == "RECORDED"
        assert own[str(unknown.id)]["binding_history_state"] == "UNKNOWN"
        assert "proxmox_node" not in json.dumps(mine.json())
        history = client.get("/api/v1/admin/workspace-leases")
        assert history.status_code == 200, history.text
        rows = {row["lease_id"]: row for row in history.json()["items"]}
        assert rows[str(old.id)]["historical_binding"] == {
            "proxmox_node": original.node,
            "proxmox_vm_id": original.vm_id,
            "guacamole_connection_id": c.instance.guacamole_connection_id,
        }
    with c.factory() as session:
        resolved = bindings.lease_binding_snapshots(session, [old])
        assert set(resolved[old.id]) == {
            "proxmox_node",
            "proxmox_vm_id",
            "guacamole_connection_id",
            "pool_id",
            "dedicated_environment_id",
            "compatibility_key",
        }
        assert lease_before == {
            col.key: getattr(session.get(WorkspaceLease, old.id), col.key)
            for col in WorkspaceLease.__table__.columns
        }
        first_record = session.scalar(
            select(AuditLog)
            .where(AuditLog.action == bindings.ACTION)
            .order_by(AuditLog.occurred_at, AuditLog.id)
        )
        assert first_record.change_summary == first_summary


@pytest.mark.parametrize(
    "change,code",
    [
        ({"expected_binding_marker": "f" * 64}, "RESOURCE_BINDING_CHANGED"),
        ({"rdp_source_version_marker": str(uuid4())}, "RESOURCE_REGISTRATION_SOURCE_CHANGED"),
        ({"pve_selection_marker": "e" * 64}, "RESOURCE_BINDING_CHANGED"),
        ({"guacamole_connection_id": "not-declared"}, "REBIND_TARGET_NOT_APPROVED"),
    ],
)
def test_bad_commands_have_no_binding_or_audit_write(c3, change, code):
    c = c3
    body = command(c) | change
    with _client(c.factory, user=c.user, admin=c.admin, proxmox_provider=c.provider) as client:
        result = client.post(c.path + "/rebindings", json=body)
        assert result.status_code == 409, result.text
        assert result.json()["error"]["code"] == code
    with c.factory() as session:
        assert (
            session.get(WorkspaceInstance, c.instance.id).guacamole_connection_id
            == c.instance.guacamole_connection_id
        )
        assert (
            session.scalar(
                select(func.count(AuditLog.id)).where(AuditLog.action == bindings.ACTION)
            )
            == 0
        )


def test_admin_and_payload_boundaries_precede_external_io(c3):
    from app.api.auth import get_current_user, require_admin
    from app.api.errors import AppError

    c = c3

    class NoIO:
        def discover_vms(self):
            raise AssertionError("unauthorized external IO")

    with _client(c.factory, user=c.user, proxmox_provider=NoIO()) as client:
        client.app.dependency_overrides.pop(require_admin)

        def anonymous():
            raise AppError("AUTH_REQUIRED", "Authentication required", 401)

        client.app.dependency_overrides[get_current_user] = anonymous
        assert client.get(c.path + "/rebind-options").status_code == 401
        assert client.get(c.path + "/binding-history").status_code == 401
        assert client.post(c.path + "/rebindings", json=command(c)).status_code == 401

    with _client(c.factory, user=c.user, proxmox_provider=NoIO()) as client:
        assert client.get(c.path + "/rebind-options").status_code == 403
        assert client.get(c.path + "/binding-history").status_code == 403
        assert client.post(c.path + "/rebindings", json=command(c)).status_code == 403
    with _client(c.factory, user=c.user, admin=c.admin, proxmox_provider=NoIO()) as client:
        for extra in (
            {"pool_id": str(uuid4())},
            {"password": "never-accepted"},
            {"status": "AVAILABLE"},
            {"vm_ip": "not-a-target"},
        ):
            assert client.post(c.path + "/rebindings", json=command(c) | extra).status_code == 422


def test_lease_without_slot_still_blocks_and_atomic_audit_failure(c3, monkeypatch):
    c = c3
    lease = add_old_lease(c, status=WorkspaceLeaseStatus.LEASED)
    body = command(c)
    with _client(c.factory, user=c.user, admin=c.admin, proxmox_provider=c.provider) as client:
        response = client.post(c.path + "/rebindings", json=body)
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "WORKSPACE_IN_USE"
    with c.factory() as session:
        row = session.get(WorkspaceLease, lease.id)
        row.status = WorkspaceLeaseStatus.RELEASED
        row.released_at = utcnow()
        session.commit()

    def reject_audit(session, context, instances):
        if any(isinstance(x, AuditLog) and x.action == bindings.ACTION for x in session.new):
            raise RuntimeError("synthetic audit storage failure")

    event.listen(Session, "before_flush", reject_audit)
    try:
        with c.factory() as session, pytest.raises(RuntimeError):
            bindings.rebind_instance(
                session,
                instance_id=c.instance.id,
                actor_user_id=c.admin.id,
                payload=WorkspaceRebindRequest(**command(c)),
                provider=c.provider,
            )
    finally:
        event.remove(Session, "before_flush", reject_audit)
    with c.factory() as session:
        assert (
            session.get(WorkspaceInstance, c.instance.id).guacamole_connection_id
            == c.instance.guacamole_connection_id
        )
        assert (
            session.scalar(
                select(func.count(AuditLog.id)).where(AuditLog.action == bindings.ACTION)
            )
            == 0
        )


@pytest.mark.parametrize(
    "fact",
    [
        "slot",
        "session",
        "pending",
        "connected",
        "authorized",
        "committed",
        "consumed",
        "unknown_claim",
        "transfer",
        "unknown_transfer",
        "unknown_lease",
        "required_revoke",
        "revoke_generation_missing",
        "stale_unfinished_revoke",
    ],
)
def test_complete_activity_complement_blocks_without_normal_lease_slot(c3, fact):
    c = c3
    lease = add_old_lease(c)
    body = command(c)
    with c.factory() as session:
        if fact == "slot":
            session.add(WorkspaceLeaseSlot(workspace_instance_id=c.instance.id, lease_id=lease.id))
        elif fact == "session":
            session.add(
                RemoteSession(
                    lease_id=lease.id, guacamole_session_id=str(uuid4()), connected_at=utcnow()
                )
            )
        elif fact in {"pending", "connected"}:
            session.add(
                GuacamoleLaunchIntent(
                    lease_id=lease.id,
                    idempotency_key_hash="a" * 64,
                    request_fingerprint="b" * 64,
                    connection_id=c.instance.guacamole_connection_id,
                    launch_reference=str(uuid4()),
                    status=GuacamoleLaunchIntentStatus(fact.upper()),
                    expires_at=utcnow() + timedelta(minutes=5),
                )
            )
        elif fact in {"authorized", "committed", "consumed", "unknown_claim"}:
            session.add(
                GuacamoleLaunchClaim(
                    lease_id=lease.id,
                    launch_reference=str(uuid4()),
                    redeem_attempt_id=uuid4(),
                    operation="CONNECT",
                    state="UNKNOWN" if fact == "unknown_claim" else fact.upper(),
                    claim_expires_at=utcnow() + timedelta(minutes=5),
                )
            )
        elif fact in {"transfer", "unknown_transfer"}:
            session.add(
                FileTransferRecord(
                    transfer_id=str(uuid4()),
                    lease_id=lease.id,
                    operator_id=c.user.id,
                    direction=TransferDirection.UPLOAD,
                    status=TransferStatus.STARTED,
                    extension="txt",
                    file_name_digest="d" * 64,
                    reason_code="NONE",
                )
            )
        elif "revoke" in fact:
            row = session.get(WorkspaceLease, lease.id)
            row.release_generation = 2
            session.add(
                GuacamoleRevokeOutbox(
                    lease_id=lease.id,
                    launch_reference=str(uuid4()),
                    reason="SYNTHETIC",
                    status="READY",
                    required_for_release=True,
                    release_generation=None
                    if fact == "revoke_generation_missing"
                    else (1 if fact == "stale_unfinished_revoke" else 2),
                )
            )
        session.commit()
        if fact in {"unknown_transfer", "unknown_lease"}:
            session.connection().exec_driver_sql("PRAGMA ignore_check_constraints=ON")
            table = "file_transfer_records" if fact == "unknown_transfer" else "workspace_leases"
            session.connection().exec_driver_sql(f"UPDATE {table} SET status='IMPORTED_UNKNOWN'")
            session.commit()
    with _client(c.factory, user=c.user, admin=c.admin, proxmox_provider=c.provider) as client:
        response = client.post(c.path + "/rebindings", json=body)
        assert response.status_code == 409, response.text
        assert response.json()["error"]["code"] == "WORKSPACE_IN_USE"


@pytest.mark.parametrize(
    "condition,code",
    [
        ("disabled", "CATALOG_OPTION_SOURCE_UNAVAILABLE"),
        ("missing_source", "CATALOG_OPTION_SOURCE_UNAVAILABLE"),
        ("staged", "CATALOG_OPTION_SOURCE_UNAVAILABLE"),
        ("missing_old", "REBIND_OLD_TARGET_NOT_DECLARED"),
        ("not_maintenance", "INSTANCE_NOT_IN_MAINTENANCE"),
        ("bound_target", "WORKSPACE_INSTANCE_CONFLICT"),
        ("bound_vm_only", "WORKSPACE_INSTANCE_CONFLICT"),
        ("bound_cid_only", "WORKSPACE_INSTANCE_CONFLICT"),
        ("same_vm", "REBIND_TARGET_NOT_APPROVED"),
        ("same_vm_only", "REBIND_TARGET_NOT_APPROVED"),
        ("same_cid_only", "REBIND_TARGET_NOT_APPROVED"),
        ("policy", "TARGET_CHANGED"),
        ("old_policy", "TARGET_CHANGED"),
        ("fence", "WORKSPACE_CONFIGURATION_MAINTENANCE"),
    ],
)
def test_source_policy_state_and_uniqueness_prerequisites(c3, monkeypatch, condition, code):
    c = c3
    body = command(c)
    if condition == "disabled":
        monkeypatch.setenv("APP_REGISTRATION_ENABLED", "false")
    elif condition == "missing_source":
        monkeypatch.setenv("APP_REGISTRATION_SOURCE_JSON", "")
    elif condition == "staged":
        monkeypatch.setenv(
            "APP_REGISTRATION_SOURCE_JSON", json.dumps(c.source | {"state": "STAGED"})
        )
    elif condition == "missing_old":
        monkeypatch.setenv(
            "APP_REGISTRATION_SOURCE_JSON",
            json.dumps(c.source | {"declarations": c.source["declarations"][1:]}),
        )
    elif condition in {"policy", "old_policy"}:
        source = json.loads(json.dumps(c.source))
        source["declarations"][1 if condition == "policy" else 0]["certificate_policy"] = (
            "TEST_DEDICATED_EXCEPTION"
        )
        monkeypatch.setenv("APP_REGISTRATION_SOURCE_JSON", json.dumps(source))
    elif condition == "same_vm":
        body |= {
            "proxmox_node": c.instance.proxmox_node,
            "proxmox_vm_id": c.instance.proxmox_vm_id,
            "guacamole_connection_id": c.instance.guacamole_connection_id,
        }
    elif condition == "same_vm_only":
        body |= {"proxmox_node": c.instance.proxmox_node, "proxmox_vm_id": c.instance.proxmox_vm_id}
    elif condition == "same_cid_only":
        body["guacamole_connection_id"] = c.instance.guacamole_connection_id
    get_settings.cache_clear()
    with c.factory() as session:
        if condition == "not_maintenance":
            session.get(WorkspaceInstance, c.instance.id).status = WorkspaceInstanceStatus.AVAILABLE
        elif condition in {"bound_target", "bound_vm_only", "bound_cid_only"}:
            session.add(
                WorkspaceInstance(
                    dedicated_environment_id=c.environment.id,
                    proxmox_node=c.target.node
                    if condition != "bound_cid_only"
                    else "another-occupied-node",
                    proxmox_vm_id=c.target.vm_id,
                    vm_name="Occupied target",
                    guacamole_connection_id="c3-prepared-cid"
                    if condition != "bound_vm_only"
                    else "another-occupied-cid",
                    status=WorkspaceInstanceStatus.OFFLINE,
                )
            )
        elif condition == "fence":
            session.add(
                GuacamoleMaintenanceFence(
                    scope="GLOBAL", phase="APPLYING", holder_operation_id=uuid4(), generation=1
                )
            )
        session.commit()
    with _client(c.factory, user=c.user, admin=c.admin, proxmox_provider=c.provider) as client:
        response = client.post(c.path + "/rebindings", json=body)
        assert response.status_code == 409, response.text
        assert response.json()["error"]["code"] == code, response.text


def test_source_change_during_unlocked_provider_io_has_no_partial_write(c3, monkeypatch):
    c = c3
    body = command(c)
    original = c.provider.discover_vms

    def changed_source():
        monkeypatch.setenv(
            "APP_REGISTRATION_SOURCE_JSON",
            json.dumps(c.source | {"source_version_marker": str(uuid4())}),
        )
        get_settings.cache_clear()
        return original()

    monkeypatch.setattr(c.provider, "discover_vms", changed_source)
    with _client(c.factory, user=c.user, admin=c.admin, proxmox_provider=c.provider) as client:
        response = client.post(c.path + "/rebindings", json=body)
        assert (
            response.status_code == 409
            and response.json()["error"]["code"] == "RESOURCE_REGISTRATION_SOURCE_CHANGED"
        )
    with c.factory() as session:
        assert (
            session.get(WorkspaceInstance, c.instance.id).guacamole_connection_id
            == c.instance.guacamole_connection_id
        )
        assert (
            session.scalar(
                select(func.count(AuditLog.id)).where(AuditLog.action == bindings.ACTION)
            )
            == 0
        )


def test_pool_environment_fingerprint_and_unrelated_user_never_guess(c3):
    c = c3
    lease = add_old_lease(c)
    body = command(c)
    with _client(c.factory, user=c.user, admin=c.admin, proxmox_provider=c.provider) as client:
        assert client.post(c.path + "/rebindings", json=body).status_code == 200
    with c.factory() as session:
        other = User(feishu_user_id=str(uuid4()), name="Other synthetic user")
        session.add(other)
        session.flush()
        wrong_env = RemoteEnvironment(
            hospital_id=c.environment.hospital_id,
            name="Different environment",
            environment_type=c.environment.environment_type,
            workspace_policy=WorkspacePolicy.DEDICATED,
            status=c.environment.status,
        )
        session.add(wrong_env)
        session.flush()
        wrong = WorkspaceLease(
            id=uuid4(),
            workspace_instance_id=c.instance.id,
            remote_environment_id=wrong_env.id,
            user_id=other.id,
            status=WorkspaceLeaseStatus.RELEASED,
            reason="different environment",
            started_at=utcnow(),
            expected_end_at=utcnow(),
            released_at=utcnow(),
            release_binding_fingerprint=lease.release_binding_fingerprint,
        )
        session.add(wrong)
        session.commit()
        assert wrong.id not in bindings.lease_binding_snapshots(session, [lease, wrong])
        other_id = other.id
    with c.factory() as session:
        other = session.get(User, other_id)
    with _client(c.factory, user=other) as client:
        rows = client.get("/api/v1/leases/mine", params={"scope": "history"}).json()["items"]
        assert [x["id"] for x in rows] == [str(wrong.id)] and rows[0][
            "binding_history_state"
        ] == "UNKNOWN"


def test_old_observation_terminal_release_event_and_outbox_keep_old_identity(c3):
    from app.api.errors import AppError
    from app.db.models import GuacamoleEventReceipt
    from app.guacamole.service import _canonical_event_payload, record_disconnect_event
    from app.proxmox.service import complete_locked_observation, reserve_locked_observation
    from app.tasks.guacamole_revoke import run_revoke_once
    from app.workspaces.service import complete_release, release_lease, retry_release_revokes

    c = c3
    lease = add_old_lease(c)
    eid = uuid4()
    reference = "old-c3-launch"
    session_id = "old-c3-session"
    event_values = dict(
        event_id=eid,
        event_type="DISCONNECT",
        lease_id=lease.id,
        connection_id=c.instance.guacamole_connection_id,
        launch_reference=reference,
        guacamole_session_id=session_id,
        ticket_digest="a" * 64,
        browser_session_digest="b" * 64,
        disconnect_reason="USER_REQUESTED",
    )
    _, payload_hash = _canonical_event_payload(**event_values)
    with c.factory() as session:
        row = session.get(WorkspaceInstance, c.instance.id)
        ticket = reserve_locked_observation(
            row, now=utcnow(), timeout_seconds=20, provider_identity="provider-c3"
        )
        old_session = RemoteSession(
            id=uuid4(),
            lease_id=lease.id,
            guacamole_session_id=session_id,
            connection_id=c.instance.guacamole_connection_id,
            launch_reference=reference,
            ticket_digest="a" * 64,
            browser_session_digest="b" * 64,
            connected_at=utcnow() - timedelta(minutes=2),
            disconnected_at=utcnow() - timedelta(minutes=1),
        )
        session.add(old_session)
        session.flush()
        session.add(
            GuacamoleEventReceipt(
                event_id=eid,
                event_type="DISCONNECT",
                lease_id=lease.id,
                connection_id=c.instance.guacamole_connection_id,
                launch_reference=reference,
                guacamole_session_id=session_id,
                ticket_digest="a" * 64,
                browser_session_digest="b" * 64,
                canonicalization_version="v1",
                payload_sha256=payload_hash,
                status="COMMITTED",
                result_http_status=200,
                result_code="GUACAMOLE_DISCONNECT_RECORDED",
                remote_session_id=old_session.id,
                committed_at=utcnow(),
            )
        )
        session.add(
            GuacamoleRevokeOutbox(
                lease_id=lease.id,
                launch_reference=reference,
                reason="LEASE_RELEASED",
                required_for_release=False,
                status="READY",
            )
        )
        session.commit()
        old_session_id = old_session.id
    body = command(c)
    with _client(c.factory, user=c.user, admin=c.admin, proxmox_provider=c.provider) as client:
        result = client.post(c.path + "/rebindings", json=body)
        assert result.status_code == 200, result.text

    class Revoke:
        def __init__(self):
            self.calls = []

        def revoke(self, **values):
            self.calls.append(values)

    provider = Revoke()
    with c.factory() as session:
        resource = session.get(WorkspaceInstance, c.instance.id)
        current = (
            resource.proxmox_node,
            resource.proxmox_vm_id,
            resource.guacamole_connection_id,
            resource.status,
        )
        old_vm = ProxmoxVmSnapshot(
            c.instance.proxmox_node,
            c.instance.proxmox_vm_id,
            "Old late observation",
            ProxmoxStatus.RUNNING,
            None,
            None,
            None,
            None,
            utcnow(),
        )
        completion = complete_locked_observation(
            session, resource, ticket, snapshot=old_vm, current_provider_identity="provider-c3"
        )
        assert not completion.accepted and completion.reason == "SUPERSEDED"
        session.commit()
        assert complete_release(session, lease.id, actor_user_id=c.admin.id).id == lease.id
        assert release_lease(session, lease_id=lease.id, user_id=c.user.id).id == lease.id
        with pytest.raises(AppError) as failed:
            retry_release_revokes(
                session, lease_id=lease.id, admin_user_id=c.admin.id, idempotency_key="old-retry"
            )
        assert failed.value.code == "LEASE_RELEASE_RECOVERY_NOT_APPLICABLE"
        session.rollback()
        values = {k: v for k, v in event_values.items() if k != "event_type"}
        replay = record_disconnect_event(
            session, **values, canonicalization_version="v1", payload_sha256=payload_hash
        )
        assert replay.replayed and replay.remote_session.id == old_session_id
        assert replay.remote_session.connection_id == c.instance.guacamole_connection_id
        session.rollback()  # Delivery worker owns its own transaction, unlike the read-only replay.
        run_revoke_once(session, provider, settings=get_settings())
        assert provider.calls == [
            {"lease_id": lease.id, "launch_reference": reference, "reason": "LEASE_RELEASED"}
        ]
        fresh = session.get(WorkspaceInstance, c.instance.id)
        assert (
            fresh.proxmox_node,
            fresh.proxmox_vm_id,
            fresh.guacamole_connection_id,
            fresh.status,
        ) == current


@pytest.mark.parametrize("field", ["proxmox_node", "proxmox_vm_id", "guacamole_connection_id"])
def test_snapshot_rejects_binding_that_contradicts_acquire_context(c3, field):
    c = c3
    lease = add_old_lease(c)
    with _client(c.factory, user=c.user, admin=c.admin, proxmox_provider=c.provider) as client:
        result = client.post(c.path + "/rebindings", json=command(c))
        assert result.status_code == 200, result.text
    with c.factory() as session:
        record = session.scalar(select(AuditLog).where(AuditLog.action == bindings.ACTION))
        summary = json.loads(json.dumps(record.change_summary))
        altered = 123456 if field == "proxmox_vm_id" else "altered-target"
        summary["before"][field] = altered
        summary["snapshots"][0]["binding"][field] = altered
        record.change_summary = summary  # Deliberately corrupt the isolated audit fixture only.
        session.commit()
        assert lease.id not in bindings.lease_binding_snapshots(session, [lease])


def test_snapshot_lookup_is_batched_bounded_and_rejects_altered_context(c3):
    c = c3
    lease = add_old_lease(c)
    with _client(c.factory, user=c.user, admin=c.admin, proxmox_provider=c.provider) as client:
        assert client.post(c.path + "/rebindings", json=command(c)).status_code == 200
        assert client.get(c.path + "/binding-history", params={"offset": 101}).status_code == 422
        assert client.get(c.path + "/binding-history", params={"limit": 101}).status_code == 422
    with c.factory() as session:
        statements = []

        def collect(conn, cursor, statement, parameters, context, executemany):
            if "audit_logs" in statement:
                statements.append(statement)

        event.listen(session.bind, "before_cursor_execute", collect)
        try:
            items = [
                SimpleNamespace(
                    id=uuid4(),
                    workspace_instance_id=lease.workspace_instance_id,
                    remote_environment_id=lease.remote_environment_id,
                    release_binding_fingerprint=lease.release_binding_fingerprint,
                )
                for _ in range(100)
            ]
            assert len(bindings.lease_binding_snapshots(session, items)) == 100
        finally:
            event.remove(session.bind, "before_cursor_execute", collect)
        assert len(statements) == 1 and "LIMIT" in statements[0]
        record = session.scalar(select(AuditLog).where(AuditLog.action == bindings.ACTION))
        value = json.loads(json.dumps(record.change_summary))
        value["snapshots"][0]["context"]["environment_id"] = str(uuid4())
        record.change_summary = value
        session.commit()
        assert lease.id not in bindings.lease_binding_snapshots(session, [lease])


def test_normal_refresh_review_and_opening_recover_each_assignment_type(c3):
    from app.api.workspaces import get_guacamole_provider
    from app.guacamole.provider import FakeGuacamoleProvider

    c = c3
    gateway = FakeGuacamoleProvider()
    with _client(c.factory, user=c.user, admin=c.admin, proxmox_provider=c.provider) as client:
        client.app.dependency_overrides[get_guacamole_provider] = lambda: gateway
        assert client.post(c.path + "/rebindings", json=command(c)).status_code == 200
        path = f"/api/v1/workspace-instances/{c.instance.id}"
        assert client.patch(path, json={"status": "AVAILABLE"}).status_code == 409
        refreshed = client.post(path + "/proxmox-refresh")
        assert refreshed.status_code == 200, refreshed.text
        if c.instance.pool_id:
            assert client.patch(path, json={"status": "AVAILABLE"}).status_code == 409
            opened = client.post(
                path + "/reuse-verifications",
                json={"idempotency_key": str(uuid4()), "confirmed": True},
            )
        else:
            opened = client.patch(path, json={"status": "AVAILABLE"})
        assert opened.status_code == 200 and opened.json()["status"] == "AVAILABLE", opened.text
        if not c.instance.pool_id:
            allocated = client.post(
                f"/api/v1/remote-environments/{c.environment.id}/leases",
                json={"idempotency_key": str(uuid4()), "reason": "normal C3 dedicated flow"},
            )
            assert allocated.status_code == 201, allocated.text
            launched = client.post(
                f"/api/v1/leases/{allocated.json()['id']}/launch",
                json={"idempotency_key": str(uuid4())},
            )
            assert launched.status_code == 200, launched.text
            assert gateway.calls[-1][0] == "c3-prepared-cid" and launched.json()[
                "workspace_instance_id"
            ] == str(c.instance.id)


@pytest.mark.parametrize(
    "reserved", ["instance", "old_vm", "new_vm", "old_cid", "new_cid", "unknown_operation"]
)
def test_old_new_operation_reservations_block_even_without_an_instance_on_the_operation(
    c3, reserved
):
    from app.db.models import ResourceOnboardingOperation

    c = c3
    body = command(c)
    with c.factory() as session:
        operation = ResourceOnboardingOperation(
            id=uuid4(),
            actor_user_id=c.admin.id,
            operation_key=str(uuid4()),
            mode="CREATE",
            proxmox_node=c.instance.proxmox_node
            if reserved == "old_vm"
            else (
                c.target.node
                if reserved in {"new_vm", "unknown_operation"}
                else "other-reserved-node"
            ),
            proxmox_vm_id=c.instance.proxmox_vm_id
            if reserved == "old_vm"
            else (c.target.vm_id if reserved in {"new_vm", "unknown_operation"} else 888_123),
            pve_selection_marker="a" * 64,
            metadata_fingerprint="b" * 64,
            active_reservation=True,
            instance_id=c.instance.id if reserved == "instance" else None,
            connection_id=c.instance.guacamole_connection_id
            if reserved == "old_cid"
            else ("c3-prepared-cid" if reserved == "new_cid" else None),
        )
        session.add(operation)
        session.commit()
        if reserved == "unknown_operation":
            session.connection().exec_driver_sql("PRAGMA ignore_check_constraints=ON")
            session.connection().exec_driver_sql(
                "UPDATE resource_onboarding_operations SET status='IMPORTED_UNKNOWN'"
            )
            session.commit()
    with _client(c.factory, user=c.user, admin=c.admin, proxmox_provider=c.provider) as client:
        response = client.post(c.path + "/rebindings", json=body)
        assert response.status_code == 409, response.text
        assert response.json()["error"]["code"] == "RESOURCE_ONBOARDING_IN_PROGRESS"
        if reserved in {"old_vm", "old_cid", "instance"}:
            assert (
                client.get(c.path + "/rebind-options").json()["reason"]
                == "RESOURCE_ONBOARDING_IN_PROGRESS"
            )
