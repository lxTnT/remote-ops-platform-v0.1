"""Original snapshot requests retain their fences across host and API restarts."""

from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from test_p2_004_admin import _client
from test_p2_004_admin import admin_context as admin_context
from test_vm_power_worker import lab as lab

from app.api.errors import AppError
from app.api.vm_snapshots import list_snapshots
from app.db.models import (
    AuditLog,
    User,
    UserStatus,
    VmSnapshotCapability,
    VmSnapshotOperation,
    WorkspaceInstance,
    utcnow,
)
from app.proxmox.power import PowerError, PowerRejected
from app.tasks.vm_snapshots import SnapshotWorker
from app.workspaces.onboarding import _maintenance_has_active_facts, assert_new_activity_allowed
from app.workspaces.resource_evaluator import evaluate_remote_environment
from app.workspaces.service import acquire_lease
from app.workspaces.vm_snapshots import request_snapshot


class SnapshotPeer:
    def __init__(self, power):
        self.power = power
        self.submissions = []
        self.snapshots = {}
        self.permissions = True
        self.lose_response = False
        self.task_result = "running"
        self.snapshot_time = 1700000001
        self.guest = "A"
        self.restored_to = None

    def preflight(self, target):
        if not self.permissions:
            raise PowerRejected("SNAPSHOT_PERMISSION_REQUIRED")

    def check_admission(self, target):
        # Synthetic PVE fixture: use its active registration source as the host would.
        from app.core.config import get_settings
        from app.registration_source import SourceError, active_source

        settings = get_settings()
        try:
            allowed = active_source(settings.registration_source_json, settings.registration_enabled)
        except SourceError:
            raise PowerRejected("SNAPSHOT_ASSET_UNREGISTERED") from None
        if not allowed.permits(target.node, target.vm_id, target.connection_id):
            raise PowerRejected("SNAPSHOT_ASSET_UNREGISTERED")

    def submit(self, target, action, name, description, original_running, expected_time):
        self.submissions.append((action, name))
        assert original_running is self.power.running
        if action == "CREATE":
            assert name not in self.snapshots
            self.snapshots[name] = (description, self.guest)
        else:
            self.verify(target, name, description, expected_time)
            self.guest = self.snapshots[name][1]
            self.restored_to = name
        if self.lose_response:
            raise PowerError("SNAPSHOT_TASK_UNCONFIRMED")
        return "original-" + str(len(self.submissions))

    def task_state(self, target, action, upid):
        assert upid.startswith("original-")
        return self.task_result

    def verify(self, target, name, description, expected_time=None):
        if self.snapshots.get(name, (None, None))[0] != description or (
            expected_time is not None and expected_time != self.snapshot_time
        ):
            raise PowerRejected("SNAPSHOT_IDENTITY_INVALID")

        return self.snapshot_time

    def verify_restored(self, target, name, description, expected_time):
        self.verify(target, name, description, expected_time)
        if self.restored_to != name:
            raise PowerError("SNAPSHOT_RESTORE_UNCONFIRMED")
        return self.snapshot_time


@pytest.fixture
def snapshot_lab(lab, monkeypatch):
    import json

    from app.core.config import get_settings

    db, ids, target, power_worker, power = lab
    marker = str(uuid4())
    monkeypatch.setenv("APP_REGISTRATION_ENABLED", "true")
    monkeypatch.setenv(
        "APP_REGISTRATION_SOURCE_JSON",
        json.dumps(
            dict(
                version=1,
                state="ACTIVE",
                source_version_marker=marker,
                declarations=[
                    dict(
                        provider="primary",
                        proxmox_node=target.node,
                        proxmox_vm_id=target.vm_id,
                        connection_id=target.connection_id,
                        certificate_policy="STRICT",
                    )
                ],
            )
        ),
    )
    get_settings.cache_clear()
    with db.begin() as s:
        s.get(WorkspaceInstance, ids.asset).registration_source_marker = marker
    power.config = power.config.model_copy(update={"snapshot_vm_ids": [target.vm_id]})
    power.ready = True
    provider = SnapshotPeer(power)
    worker = SnapshotWorker(db, power, provider)
    worker.tick(target)
    return SimpleNamespace(
        db=db,
        ids=ids,
        target=target,
        power=power,
        power_worker=power_worker,
        provider=provider,
        worker=worker,
    )


def request(test, *, request_id=None, purpose="Before client change", restore=None):
    request_id = request_id or uuid4()
    with test.db() as db:
        op = request_snapshot(
            db,
            test.ids.asset,
            test.ids.admin,
            request_id,
            purpose=None if restore else purpose,
            restore=restore,
        )
        assert op.id == request_id
        return op.id, op.state


def state(test, op_id):
    with test.db() as db:
        op = db.get(VmSnapshotOperation, op_id)
        return op.state, op.error_code, op.active_instance_id


def test_create_and_verified_restore_keep_original_request_and_asset_fence(snapshot_lab):
    t = snapshot_lab
    sid, stage = request(t)
    assert stage == "QUEUED" and request(t, request_id=sid) == (sid, stage)
    with pytest.raises(AppError, match="identifier already used"):
        request(t, request_id=sid, purpose="Different")
    with pytest.raises(AppError) as conflict:
        request(t)
    assert conflict.value.code == "SNAPSHOT_IN_PROGRESS"
    with t.db() as db:
        assert _maintenance_has_active_facts(db)
        assert not evaluate_remote_environment(db, t.ids.env, for_update=True).requestable
        with pytest.raises(AppError) as stopped:
            assert_new_activity_allowed(db, target_instance_id=t.ids.asset)
        assert stopped.value.code == "SNAPSHOT_IN_PROGRESS"
        with pytest.raises(AppError):
            acquire_lease(
                db,
                environment_id=t.ids.env,
                user_id=t.ids.user,
                duration_minutes=30,
                reason="request",
                idempotency_key=str(uuid4()),
            )
    t.worker.tick(t.target)
    assert state(t, sid) == ("TRACKING", None, t.ids.asset)
    recovered = SnapshotWorker(t.db, t.power, t.provider)
    recovered.tick(t.target)
    assert len(t.provider.submissions) == 1
    t.provider.task_result = "ok"
    recovered.tick(t.target)
    assert state(t, sid) == ("SUCCEEDED", None, None)
    with t.db() as db:
        history = list_snapshots(t.ids.asset, db, db.get(User, t.ids.admin))
        assert [s.id for s in history.snapshots] == [sid]
        assert history.can_operate
    t.provider.guest = "B"
    rid, _ = request(t, restore=sid)
    recovered.tick(t.target)
    t.power.ready = False
    recovered.tick(t.target)
    assert state(t, rid)[0] == "VERIFYING"
    with t.db() as db:
        assert not evaluate_remote_environment(db, t.ids.env).requestable
    t.power.ready = True
    restarted = SnapshotWorker(t.db, t.power, t.provider)
    restarted.tick(t.target)
    assert state(t, rid) == ("SUCCEEDED", None, None)
    assert request(t, request_id=rid, restore=sid) == (rid, "SUCCEEDED")
    assert t.provider.guest == "A" and len(t.provider.submissions) == 2
    with t.db() as db:
        assert evaluate_remote_environment(db, t.ids.env).requestable
        assert (
            db.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(AuditLog.action == "VM_SNAPSHOT_SUCCEEDED")
            )
            == 2
        )


def test_unknown_reply_holds_lock_without_reissuing(snapshot_lab):
    t = snapshot_lab
    t.provider.lose_response = True
    sid, _ = request(t)
    t.worker.tick(t.target)
    assert state(t, sid) == ("UNKNOWN", "SNAPSHOT_TASK_UNCONFIRMED", t.ids.asset)
    SnapshotWorker(t.db, t.power, t.provider).tick(t.target)
    assert request(t, request_id=sid) == (sid, "UNKNOWN")
    assert len(t.provider.submissions) == 1
    with t.db() as db:
        assert not list_snapshots(t.ids.asset, db, db.get(User, t.ids.admin)).snapshots
        assert not evaluate_remote_environment(db, t.ids.env).requestable


@pytest.mark.parametrize(
    "change, expected",
    [
        ("actor", "SNAPSHOT_NOT_AUTHORIZED"),
        ("target", "SNAPSHOT_BINDING_CHANGED"),
        ("acl", "SNAPSHOT_PERMISSION_REQUIRED"),
        ("allowlist", "SNAPSHOT_BINDING_CHANGED"),
    ],
)
def test_queue_rechecks_authority_and_binding_before_single_issue(snapshot_lab, change, expected):
    t = snapshot_lab
    sid, _ = request(t)
    if change == "actor":
        with t.db.begin() as db:
            db.get(User, t.ids.admin).status = UserStatus.DISABLED
    elif change == "target":
        with t.db.begin() as db:
            db.get(WorkspaceInstance, t.ids.asset).guacamole_connection_id = "changed"
    elif change == "acl":
        t.provider.permissions = False
    else:
        t.power.config = t.power.config.model_copy(update={"snapshot_vm_ids": []})
    t.worker.tick(t.target)
    assert state(t, sid) == ("FAILED", expected, None)
    assert not t.provider.submissions


def test_busy_source_and_foreign_snapshot_are_rejected(snapshot_lab):
    t = snapshot_lab
    with pytest.raises(AppError) as e:
        request(t, restore=uuid4())
    assert e.value.code == "SNAPSHOT_NOT_FOUND"
    with t.db() as db:
        acquire_lease(
            db,
            environment_id=t.ids.env,
            user_id=t.ids.user,
            duration_minutes=30,
            reason="Use",
            idempotency_key=str(uuid4()),
        )
    with pytest.raises(AppError) as e:
        request(t)
    assert e.value.code == "SNAPSHOT_TARGET_BUSY"
    with t.db.begin() as db:
        db.get(VmSnapshotCapability, t.ids.asset).observed_at = utcnow() - timedelta(minutes=5)
    with pytest.raises(AppError) as e:
        request(t)
    assert e.value.code == "SNAPSHOT_WORKER_UNAVAILABLE"


def test_restore_preserves_stopped_guest_and_does_not_force_start(snapshot_lab):
    t = snapshot_lab
    t.power.running = t.power.ready = False
    sid, _ = request(t)
    t.worker.tick(t.target)
    t.provider.task_result = "ok"
    t.worker.tick(t.target)
    assert state(t, sid) == ("SUCCEEDED", None, None)
    rid, _ = request(t, restore=sid)
    t.worker.tick(t.target)
    t.worker.tick(t.target)
    assert state(t, rid) == ("SUCCEEDED", None, None)
    assert not t.power.submissions
    with t.db() as db:
        assert not evaluate_remote_environment(db, t.ids.env).requestable


def test_operator_cannot_read_or_submit_snapshots(admin_context):
    db, _admin, operator = admin_context
    client = _client(db, admin=None, operator=operator)
    base = f"/api/v1/admin/workspace-instances/{uuid4()}/snapshots"
    assert client.get(base).status_code == 403
    assert (
        client.post(base, json={"request_id": str(uuid4()), "purpose": "test"}).status_code == 403
    )
    assert (
        client.post(
            base + f"/{uuid4()}/restore", json={"request_id": str(uuid4()), "confirmed": True}
        ).status_code
        == 403
    )


def test_restore_task_failure_keeps_original_reservation_on_restart(snapshot_lab):
    t = snapshot_lab
    sid, _ = request(t)
    t.worker.tick(t.target)
    t.provider.task_result = "ok"
    t.worker.tick(t.target)
    rid, _ = request(t, restore=sid)
    t.worker.tick(t.target)
    t.provider.task_result = "failed"
    t.worker.tick(t.target)
    restarted = SnapshotWorker(t.db, t.power, t.provider)
    restarted.tick(t.target)
    assert state(t, rid) == ("UNKNOWN", "SNAPSHOT_PVE_TASK_FAILED", t.ids.asset)
    assert len(t.provider.submissions) == 2
    with t.db() as db:
        assert not evaluate_remote_environment(db, t.ids.env).requestable
        assert _maintenance_has_active_facts(db)


def test_snapshot_replaces_unissued_idle_countdown_and_not_inflight_power(snapshot_lab):
    from app.workspaces.vm_power import mark_released, power_control
    from app.workspaces.wake_request import assert_power_edit_allowed

    t = snapshot_lab
    with t.db.begin() as db:
        mark_released(db, db.get(WorkspaceInstance, t.ids.asset), utcnow() - timedelta(hours=1))
    sid, _ = request(t)
    with t.db() as db:
        ctl = power_control(db, t.ids.asset)
        assert ctl.phase == "ONLINE" and ctl.idle_due_at is None
        with pytest.raises(AppError) as e:
            assert_power_edit_allowed(db, t.ids.asset)
        assert e.value.code == "SNAPSHOT_IN_PROGRESS"
    t.power_worker._prepare(t.target, t.power.config.target_digest(t.target), "SHUTDOWN")
    assert not t.power.submissions
    t.worker.tick(t.target)
    t.provider.task_result = "ok"
    t.worker.tick(t.target)
    assert state(t, sid) == ("SUCCEEDED", None, None)
    with t.db.begin() as db:
        ctl = power_control(db, t.ids.asset, lock=True)
        assert ctl.idle_due_at is None
        ctl.phase = "STOPPING"
    with pytest.raises(AppError) as e:
        request(t, restore=sid)
    assert e.value.code == "SNAPSHOT_TARGET_BUSY"


def test_actor_confirmation_and_duplicate_idempotency_collision(snapshot_lab):
    from pydantic import ValidationError

    from app.api.vm_snapshots import RestoreSnapshot

    t = snapshot_lab
    for invalid in [False, 1, "true"]:
        with pytest.raises(ValidationError):
            RestoreSnapshot(request_id=uuid4(), confirmed=invalid)
    cid, _ = request(t)
    with t.db() as db, pytest.raises(AppError) as e:
        request_snapshot(db, t.ids.asset, t.ids.user, cid, purpose="Before client change")
    assert e.value.status_code == 403


def test_known_task_stays_fenced_until_exact_snapshot_parent(snapshot_lab):
    t = snapshot_lab
    sid, _ = request(t)
    t.worker.tick(t.target)
    t.provider.task_result = "ok"
    t.worker.tick(t.target)
    rid, _ = request(t, restore=sid)
    t.worker.tick(t.target)
    t.provider.restored_to = "foreign"
    t.worker.tick(t.target)
    with t.db() as db:
        assert db.get(VmSnapshotOperation, rid).active_instance_id == t.ids.asset
        assert not evaluate_remote_environment(db, t.ids.env).requestable
    t.provider.restored_to = "ro-" + sid.hex
    t.worker.tick(t.target)
    assert state(t, rid) == ("SUCCEEDED", None, None)


def test_admin_normal_http_entry_points_own_and_read_back_original_operation(snapshot_lab):
    from app.auth.local import hash_password
    from app.db.models import LocalCredential

    t = snapshot_lab
    with t.db.begin() as db:
        db.add(
            LocalCredential(
                user_id=t.ids.admin,
                username="admin",
                password_hash=hash_password("Admin-Password-123!"),
                password_must_change=False,
            )
        )
    with t.db() as db:
        client = _client(t.db, admin=db.get(User, t.ids.admin))
    path = f"/api/v1/admin/workspace-instances/{t.ids.asset}/snapshots"
    assert client.get(path).json()["can_operate"] is True
    body = {"request_id": str(uuid4()), "purpose": "  Pre-upgrade  "}
    submitted = client.post(path, json=body)
    assert submitted.status_code == 202, submitted.text
    assert submitted.json()["id"] == body["request_id"] and submitted.json()["created_at"].endswith(
        "Z"
    )
    assert client.post(path, json=body).json() == submitted.json()
    t.worker.tick(t.target)
    t.provider.task_result = "ok"
    t.worker.tick(t.target)
    view = client.get(path).json()
    assert len(view["snapshots"]) == 1 and view["snapshots"][0]["purpose"] == "Pre-upgrade"
    endpoint = path + "/" + body["request_id"] + "/restore"
    restore = {"request_id": str(uuid4()), "confirmed": False}
    assert client.post(endpoint, json=restore).status_code == 422
    restore["confirmed"] = True
    assert client.post(endpoint, json=restore).status_code == 202
    t.worker.tick(t.target)
    t.worker.tick(t.target)
    after = client.get(path).json()
    assert len(after["operations"]) == 2 and after["active_operation_id"] is None
    assert (
        after["operations"][0]["state"] == "SUCCEEDED"
        and after["operations"][0]["snapshot_id"] == body["request_id"]
    )
    assert len(after["snapshots"]) == 1


def test_parked_snapshot_restore_preserve_original_shutdown_and_wake_chain(
    snapshot_lab, monkeypatch
):
    from test_vm_power_worker import idle, wake

    from app.workspaces.vm_power import VmPowerControl

    t = snapshot_lab
    idle(t.db, t.ids)
    t.power_worker.tick(t.target)
    shutdown = t.power.upid
    t.power.running = False
    t.power.task_result = "ok"
    t.power_worker.tick(t.target)
    with t.db() as db:
        assert db.get(VmPowerControl, t.ids.asset).phase == "PARKED"
    history = []

    def verify(target, anchor, *, verified_snapshot_tasks=frozenset()):
        history.append((anchor, verified_snapshot_tasks))

    monkeypatch.setattr(t.power, "verify_task_history", verify)
    sid, _ = request(t)
    t.worker.tick(t.target)
    t.provider.task_result = "ok"
    t.worker.tick(t.target)
    rid, _ = request(t, restore=sid)
    t.worker.tick(t.target)
    t.worker.tick(t.target)
    assert state(t, rid) == ("SUCCEEDED", None, None)
    with t.db() as db:
        assert db.get(VmPowerControl, t.ids.asset).phase == "PARKED"
    assert history == [(shutdown, frozenset()), (shutdown, frozenset({"original-1"}))]
    wake(t.db, t.ids)
    t.power_worker.tick(t.target)
    assert t.power.submissions == ["SHUTDOWN", "START"]
    assert history[-1] == (shutdown, frozenset({"original-1", "original-2"}))


@pytest.mark.parametrize(
    "initial,after", [("QUEUED", "FAILED"), ("ISSUING", "ISSUING"), ("UNKNOWN", "UNKNOWN")]
)
def test_api_expires_only_unsent_operations_when_worker_removed(snapshot_lab, initial, after):
    import threading

    from app.core.config import get_settings
    from app.tasks.workspace_finalizer import WorkspaceFinalizer

    t = snapshot_lab
    sid, _ = request(t)
    with t.db.begin() as db:
        op = db.get(VmSnapshotOperation, sid)
        op.created_at -= timedelta(minutes=7)
        op.state = initial
    runner = WorkspaceFinalizer(t.db, get_settings(), t.power)
    runner.expire_snapshot_queue(threading.Event())
    assert state(t, sid) == (
        after,
        "SNAPSHOT_QUEUE_EXPIRED" if after == "FAILED" else None,
        None if after == "FAILED" else t.ids.asset,
    )


def test_recreated_same_name_and_description_cannot_be_restored(snapshot_lab):
    t = snapshot_lab
    sid, _ = request(t)
    t.worker.tick(t.target)
    t.provider.task_result = "ok"
    t.worker.tick(t.target)
    with t.db() as db:
        created = db.get(VmSnapshotOperation, sid)
        assert created.pve_snapshot_time == t.provider.snapshot_time
    rid, _ = request(t, restore=sid)
    t.provider.snapshot_time += 10
    t.worker.tick(t.target)
    assert state(t, rid) == ("FAILED", "SNAPSHOT_IDENTITY_INVALID", None)
    assert [kind for kind, _ in t.provider.submissions] == ["CREATE"]


def to_inventory(t):
    from app.db.models import WorkspaceInstanceStatus, WorkspaceReuseStatus
    from app.workspaces.assets import ensure_windows_asset_inventory

    with t.db.begin() as db:
        asset = db.get(WorkspaceInstance, t.ids.asset)
        asset.pool_id = ensure_windows_asset_inventory(db).id
        asset.dedicated_environment_id = None
        asset.status = WorkspaceInstanceStatus.MAINTENANCE
        asset.reuse_status = WorkspaceReuseStatus.CLEANUP_REQUIRED


def finish_snapshot(t):
    t.worker.tick(t.target)
    t.provider.task_result = "ok"
    t.worker.tick(t.target)


def test_unassigned_registered_inventory_round_trip_preserves_original_status_and_no_lease(
    snapshot_lab,
):
    from app.db.models import WorkspaceLease
    from app.workspaces.assets import WINDOWS_ASSET_INVENTORY_POOL_ID

    t = snapshot_lab
    to_inventory(t)
    with t.db() as db:
        assert not evaluate_remote_environment(db, t.ids.env).requestable
        assert list_snapshots(t.ids.asset, db, db.get(User, t.ids.admin)).can_operate
    sid, _ = request(t)
    finish_snapshot(t)
    t.provider.guest = "B"
    rid, _ = request(t, restore=sid)
    finish_snapshot(t)
    assert state(t, rid) == ("SUCCEEDED", None, None) and t.provider.guest == "A"
    with t.db() as db:
        asset = db.get(WorkspaceInstance, t.ids.asset)
        assert (
            asset.status.value,
            asset.reuse_status.value,
            asset.pool_id,
            asset.dedicated_environment_id,
        ) == ("MAINTENANCE", "CLEANUP_REQUIRED", WINDOWS_ASSET_INVENTORY_POOL_ID, None)
        assert db.scalar(select(func.count()).select_from(WorkspaceLease)) == 0
        assert not evaluate_remote_environment(db, t.ids.env).requestable


@pytest.mark.parametrize(
    "condition,code",
    [
        ("status-edit", "SNAPSHOT_INVENTORY_REVIEW_REQUIRED"),
        ("unregistered", "SNAPSHOT_ASSET_UNREGISTERED"),
        ("revoked", "SNAPSHOT_ASSET_UNREGISTERED"),
        ("failed-release", "SNAPSHOT_INVENTORY_REVIEW_REQUIRED"),
    ],
)
def test_inventory_declaration_and_maintenance_exceptions_fail_closed(
    snapshot_lab, monkeypatch, condition, code
):
    from app.core.config import get_settings
    from app.workspaces.service import release_lease

    t = snapshot_lab
    if condition == "failed-release":
        with t.db() as db:
            lease = acquire_lease(
                db,
                environment_id=t.ids.env,
                user_id=t.ids.user,
                duration_minutes=30,
                reason="first",
                idempotency_key=str(uuid4()),
            )
            lease_id = lease.id
            release_lease(db, lease_id=lease_id, user_id=t.ids.user, force=False)
        with t.db.begin() as db:
            audit = db.scalar(
                select(AuditLog).where(
                    AuditLog.object_id == lease_id,
                    AuditLog.action.in_(("LEASE_RELEASED", "LEASE_NO_SESSION_RELEASED")),
                )
            )
            assert audit is not None
            audit.change_summary = {
                **audit.change_summary,
                "reuse_status": "CLEANUP_REQUIRED",
                "reuse_reason_codes": ["DIRECTORY_CLEANUP_FAILED"],
            }
    to_inventory(t)
    if condition == "status-edit":
        with t.db.begin() as db:
            db.add(
                AuditLog(
                    actor_user_id=t.ids.admin,
                    action="WORKSPACE_INSTANCE_UPDATED",
                    object_type="WORKSPACE_INSTANCE",
                    object_id=t.ids.asset,
                    result="SUCCESS",
                    change_summary={"fields": ["status"]},
                )
            )
    if condition == "unregistered":
        with t.db.begin() as db:
            db.get(WorkspaceInstance, t.ids.asset).registration_source_marker = None
    if condition == "revoked":
        monkeypatch.setenv("APP_REGISTRATION_ENABLED", "false")
        get_settings.cache_clear()
    with pytest.raises(AppError) as error:
        request(t)
    assert error.value.code == code


def link_shared(t):
    from app.db.models import (
        EnvironmentType,
        Hospital,
        RemoteEnvironment,
        RemoteEnvironmentAsset,
        RemoteEnvironmentStatus,
        WorkspacePolicy,
    )
    from app.workspaces.assets import ensure_windows_asset_inventory

    hospital, second, other = uuid4(), uuid4(), uuid4()
    with t.db.begin() as db:
        db.add(
            Hospital(
                id=hospital,
                external_hospital_id="synthetic-shared",
                feishu_record_id="demo",
                name="second",
            )
        )
        db.flush()
        db.add(
            RemoteEnvironment(
                id=second,
                hospital_id=hospital,
                name="shared",
                workspace_policy=WorkspacePolicy.DEDICATED,
                environment_type=EnvironmentType.TEST,
                status=RemoteEnvironmentStatus.ENABLED,
                asset_list_enabled=True,
            )
        )
        first = db.get(RemoteEnvironment, t.ids.env)
        first.asset_list_enabled = True
        asset = db.get(WorkspaceInstance, t.ids.asset)
        pool = ensure_windows_asset_inventory(db)
        asset.dedicated_environment_id = None
        asset.pool_id = pool.id
        db.add(
            WorkspaceInstance(
                id=other,
                pool_id=asset.pool_id,
                vm_name="other",
                proxmox_node="qa",
                proxmox_vm_id=999,
                status=asset.status,
                reuse_status=asset.reuse_status,
                guacamole_connection_id="other",
            )
        )
        db.flush()
        db.add_all(
            [
                RemoteEnvironmentAsset(remote_environment_id=e, workspace_instance_id=t.ids.asset)
                for e in (t.ids.env, second)
            ]
        )
    return second, other


def test_all_owners_in_claim_and_all_connected_hospitals_share_one_fence(snapshot_lab):
    from app.db.models import RemoteEnvironmentAsset
    from app.workspaces.service import release_lease

    t = snapshot_lab
    old, _ = request(t)
    finish_snapshot(t)
    second, other = link_shared(t)
    with pytest.raises(AppError) as mismatch:
        request(t, restore=old)
    assert mismatch.value.code == "SNAPSHOT_BINDING_CHANGED"
    with t.db() as db:
        assert not list_snapshots(t.ids.asset, db, db.get(User, t.ids.admin)).snapshots
        lease = acquire_lease(
            db,
            environment_id=second,
            user_id=t.ids.user,
            duration_minutes=30,
            reason="other hospital",
            idempotency_key=str(uuid4()),
        )
        other_lease = lease.id
    with pytest.raises(AppError) as busy:
        request(t)
    assert busy.value.code == "SNAPSHOT_TARGET_BUSY"
    with t.db() as db:
        release_lease(db, lease_id=other_lease, user_id=t.ids.user, force=False)
    sid, _ = request(t)
    with t.db() as db:
        for env in (t.ids.env, second):
            view = evaluate_remote_environment(db, env)
            assert not view.requestable and "INSTANCE_SNAPSHOT_OPERATION" in view.reason_codes
        assert_new_activity_allowed(db, target_instance_id=other)
    finish_snapshot(t)
    assert state(t, sid) == ("SUCCEEDED", None, None)
    with t.db.begin() as db:
        # Membership of another asset in the same environment does not change this asset's owners.
        db.add(RemoteEnvironmentAsset(remote_environment_id=second, workspace_instance_id=other))
    rid, _ = request(t, restore=sid)
    finish_snapshot(t)
    assert state(t, rid) == ("SUCCEEDED", None, None)
    with t.db.begin() as db:
        db.delete(db.get(RemoteEnvironmentAsset, (second, t.ids.asset)))
    with pytest.raises(AppError) as mismatch:
        request(t, restore=sid)
    assert mismatch.value.code == "SNAPSHOT_BINDING_CHANGED"


def test_recheck_scope_after_enqueue_and_missing_new_binding_never_uses_legacy_fallback(
    snapshot_lab,
):
    from app.db.models import VmSnapshotScopeBinding

    t = snapshot_lab
    sid, _ = request(t)
    link_shared(t)
    t.worker.tick(t.target)
    assert state(t, sid) == ("FAILED", "SNAPSHOT_BINDING_CHANGED", None)
    sid, _ = request(t)
    with t.db.begin() as db:
        db.delete(db.get(VmSnapshotScopeBinding, sid))
    t.worker.tick(t.target)
    assert (
        state(t, sid) == ("FAILED", "SNAPSHOT_BINDING_CHANGED", None) and not t.provider.submissions
    )


def test_legacy_single_owner_snapshots_only_restore_with_same_exclusive_owner(snapshot_lab):
    from app.db.models import VmSnapshotScopeBinding

    t = snapshot_lab
    sid, _ = request(t)
    finish_snapshot(t)
    with t.db.begin() as db:
        owner = db.get(VmSnapshotOperation, sid)
        owner.environment_id = t.ids.env
        db.delete(db.get(VmSnapshotScopeBinding, owner.id))
    rid, _ = request(t, restore=sid)
    finish_snapshot(t)
    assert state(t, rid) == ("SUCCEEDED", None, None)
    link_shared(t)
    with pytest.raises(AppError) as changed:
        request(t, restore=sid)
    assert changed.value.code == "SNAPSHOT_BINDING_CHANGED"


def inventory_with_history(t, *, compensate=False):
    """Exercise an actual lease on a listed inventory member and then remove its hospital link."""
    from app.db.models import (
        RemoteEnvironment,
        RemoteEnvironmentAsset,
        WorkspaceInstanceStatus,
        WorkspaceReuseStatus,
    )
    from app.workspaces.assets import ensure_windows_asset_inventory
    from app.workspaces.service import compensate_unreturned_acceptance_lease, release_lease

    with t.db.begin() as db:
        asset = db.get(WorkspaceInstance, t.ids.asset)
        pool = ensure_windows_asset_inventory(db)
        asset.pool_id, asset.dedicated_environment_id = pool.id, None
        asset.compatibility_key = pool.compatibility_key
        db.get(RemoteEnvironment, t.ids.env).asset_list_enabled = True
        db.add(
            RemoteEnvironmentAsset(
                remote_environment_id=t.ids.env, workspace_instance_id=t.ids.asset
            )
        )
    with t.db() as db:
        lease = acquire_lease(
            db,
            environment_id=t.ids.env,
            user_id=t.ids.user,
            duration_minutes=30,
            reason="Synthetic use",
            idempotency_key=str(uuid4()),
        )
        lease_id = lease.id
        if compensate:
            compensate_unreturned_acceptance_lease(
                db, lease_id=lease.id, user_id=t.ids.user, error_code="TEST_LAUNCH_FAILED"
            )
        else:
            release_lease(db, lease_id=lease.id, user_id=t.ids.user, force=False)
    with t.db.begin() as db:
        db.delete(db.get(RemoteEnvironmentAsset, (t.ids.env, t.ids.asset)))
        asset = db.get(WorkspaceInstance, t.ids.asset)
        asset.status, asset.reuse_status = (
            WorkspaceInstanceStatus.MAINTENANCE,
            WorkspaceReuseStatus.CLEANUP_REQUIRED,
        )
    return lease_id


@pytest.mark.parametrize(
    "evidence",
    [
        "positive",
        "missing",
        "no-verdict",
        "cleanup-failed",
        "compensated",
        "superseded",
        "other-asset",
        "changed-binding",
    ],
)
def test_used_inventory_requires_positive_current_identity_and_cleanup(snapshot_lab, evidence):
    t = snapshot_lab
    lease_id = inventory_with_history(t, compensate=evidence == "compensated")
    with t.db.begin() as db:
        audit = db.scalar(
            select(AuditLog).where(
                AuditLog.object_id == lease_id,
                AuditLog.action.in_(("LEASE_NO_SESSION_RELEASED", "LEASE_RELEASED")),
            )
        )
        if evidence == "missing":
            db.delete(audit)
        elif evidence == "no-verdict":
            audit.change_summary = {"workspace_instance_id": str(t.ids.asset)}
        elif evidence == "cleanup-failed":
            audit.change_summary = {
                **audit.change_summary,
                "directory_cleanup": "DIRECTORY_CLEANUP_FAILED",
            }
        elif evidence == "other-asset":
            audit.change_summary = {**audit.change_summary, "workspace_instance_id": str(uuid4())}
        elif evidence == "changed-binding":
            db.get(
                WorkspaceInstance, t.ids.asset
            ).vm_name = "renamed-after-the-last-reviewed-binding"
        elif evidence == "superseded":
            db.add(
                AuditLog(
                    object_id=lease_id,
                    object_type="WORKSPACE_LEASE",
                    action="P2_003E_LAUNCH_COMPENSATED",
                    result="SUCCESS",
                    change_summary={"workspace_instance_id": str(t.ids.asset)},
                )
            )
    if evidence == "positive":
        sid, _ = request(t)
        finish_snapshot(t)
        assert state(t, sid) == ("SUCCEEDED", None, None)
    else:
        with pytest.raises(AppError) as rejected:
            request(t)
        assert rejected.value.code == "SNAPSHOT_INVENTORY_REVIEW_REQUIRED"
        assert not t.provider.submissions


def test_real_later_manual_reuse_review_can_requalify_only_its_bound_inventory(snapshot_lab):
    from app.db.models import WorkspaceInstanceStatus, WorkspaceReuseStatus
    from app.workspaces.service import verify_workspace_reuse

    t = snapshot_lab
    inventory_with_history(t, compensate=True)
    with pytest.raises(AppError) as initially:
        request(t)
    assert initially.value.code == "SNAPSHOT_INVENTORY_REVIEW_REQUIRED"
    with t.db() as db:
        verify_workspace_reuse(
            db, instance_id=t.ids.asset, actor_user_id=t.ids.admin, idempotency_key=str(uuid4())
        )
    with t.db.begin() as db:
        # An unassigned item in default inventory state must check the retained audit.
        asset = db.get(WorkspaceInstance, t.ids.asset)
        asset.status, asset.reuse_status = (
            WorkspaceInstanceStatus.MAINTENANCE,
            WorkspaceReuseStatus.CLEANUP_REQUIRED,
        )
    sid, _ = request(t)
    finish_snapshot(t)
    assert state(t, sid) == ("SUCCEEDED", None, None)
    with t.db.begin() as db:
        db.add(
            AuditLog(
                object_id=t.ids.asset,
                object_type="WORKSPACE_INSTANCE",
                action="WORKSPACE_INSTANCE_REBOUND",
                result="SUCCESS",
                change_summary={"source": "synthetic binding transition"},
            )
        )
    with pytest.raises(AppError) as obsolete:
        request(t)
    assert obsolete.value.code == "SNAPSHOT_INVENTORY_REVIEW_REQUIRED"
