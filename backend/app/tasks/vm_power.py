"""Bounded power transitions for a private, allowlisted worker deployment."""

import argparse
import logging
import signal
import threading
import time
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.api.errors import AppError
from app.db.models import (
    ProxmoxStatus,
    WorkspaceCollaboration,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceReuseStatus,
    utcnow,
)
from app.db.session import SessionLocal
from app.proxmox.power import (
    Action,
    PowerConfig,
    PowerError,
    PowerProvider,
    PowerRejected,
    Target,
    check_upid,
)
from app.proxmox.service import complete_locked_observation, reserve_locked_observation
from app.workspaces.onboarding import (
    _activity_reason,
    assert_new_activity_allowed,
    lock_maintenance_fence,
)
from app.workspaces.vm_power import (
    VmPowerControl,
    VmPowerOperation,
    audit_power,
    dedicated_scope,
    mark_released,
    matches,
    power_control,
)
from app.workspaces.vm_snapshots import parked_origin, snapshot_operation, verified_parked_tasks
from app.workspaces.wake_request import wake_authorized

logger = logging.getLogger(__name__)
TASK_TIMEOUT = timedelta(minutes=5)


def _locked(
    session: Session, target: Target, *, require_open: bool = True
) -> tuple[WorkspaceInstance, VmPowerControl | None]:
    fence = lock_maintenance_fence(session)
    if require_open and fence.phase != "IDLE":
        raise PowerError("POWER_DEPLOYMENT_MAINTENANCE")
    instance = session.scalar(
        select(WorkspaceInstance)
        .where(WorkspaceInstance.id == target.instance_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if instance is None:
        raise PowerError("POWER_TARGET_MISMATCH")
    return instance, power_control(session, target.instance_id, lock=True)


def _available(session: Session, ctl: VmPowerControl, instance: WorkspaceInstance) -> None:
    assert_new_activity_allowed(
        session,
        target_instance_id=instance.id,
        proxmox_node=instance.proxmox_node,
        proxmox_vm_id=instance.proxmox_vm_id,
        connection_id=instance.guacamole_connection_id,
    )
    if (
        not matches(ctl, instance)
        or ctl.scope_environment_id is None
        or ctl.scope_environment_id != dedicated_scope(session, instance)
    ):
        raise PowerError("POWER_SCOPE_CHANGED")
    if (
        instance.status != WorkspaceInstanceStatus.AVAILABLE
        or instance.reuse_status != WorkspaceReuseStatus.READY
        or _activity_reason(session, instance.id) is not None
        or session.scalar(
            select(WorkspaceCollaboration.id)
            .where(
                WorkspaceCollaboration.instance_id == instance.id,
                WorkspaceCollaboration.state != "closed",
            )
            .limit(1)
        )
        is not None
    ):
        raise PowerError("POWER_TARGET_BUSY")


def _review(
    session: Session,
    ctl: VmPowerControl,
    reason: str,
    operation: VmPowerOperation | None = None,
    *,
    uncertain: bool = False,
) -> None:
    if ctl.phase == "REVIEW" and ctl.last_error == reason:
        return
    ctl.phase, ctl.last_error = "REVIEW", reason
    if operation is not None:
        operation.error = reason
        operation.state = "UNKNOWN" if uncertain else "FAILED"
        if not uncertain:
            operation.completed_at = utcnow()
    audit_power(
        session,
        "VM_POWER_REVIEW_REQUIRED",
        ctl.instance_id,
        "FAILURE",
        {
            "reason_code": reason,
            "operation_id": str(ctl.operation_id) if ctl.operation_id else None,
        },
    )


class PowerWorker:
    def __init__(self, factory: sessionmaker[Session], provider: PowerProvider):
        self.factory = factory
        self.provider = provider
        self._capability: dict[UUID, tuple[float, bool]] = {}

    def _target_verified(self, target: Target) -> bool:
        checked = self._capability.get(target.instance_id)
        if checked and time.monotonic() - checked[0] < 30:
            return checked[1]
        try:
            self.provider.check_capability(target)
        except PowerError:
            verified = False
        else:
            verified = True
        self._capability[target.instance_id] = (time.monotonic(), verified)
        return verified

    def tick(self, target: Target) -> None:
        """Process one target, without holding SQL locks during network IO."""
        digest = self.provider.config.target_digest(target)
        verified = self._target_verified(target)
        with self.factory.begin() as db:
            asset, ctl = _locked(db, target)
            if snapshot_operation(db, target.instance_id, lock=True):
                return
            compatible = (
                asset.proxmox_node,
                asset.proxmox_vm_id,
                asset.guacamole_connection_id,
            ) == (target.node, target.vm_id, target.connection_id)
            if (
                compatible
                and verified
                and ctl
                and ctl.target_digest != digest
                and not ctl.enabled
                and ctl.phase == "ONLINE"
                and not ctl.operation_id
                and not ctl.wake_request_id
            ):
                # A newly provisioned, verified allowlist binding can supersede
                # a disarmed target with no retained operation or park provenance.
                ctl.node, ctl.vm_id = target.node, target.vm_id
                ctl.connection_id, ctl.target_digest = target.connection_id, digest
            binding_changed = not compatible or bool(ctl and ctl.target_digest != digest)
            if binding_changed:
                if ctl and (ctl.enabled or ctl.operation_id or ctl.wake_request_id):
                    _review(db, ctl, "POWER_SCOPE_CHANGED")
                else:
                    return
            now = utcnow()
            if ctl is None:
                if not verified:
                    return
                scope = dedicated_scope(db, asset)
                db.add(
                    VmPowerControl(
                        instance_id=asset.id,
                        node=target.node,
                        vm_id=target.vm_id,
                        connection_id=target.connection_id,
                        target_digest=digest,
                        capability_observed_at=now,
                        scope_environment_id=scope,
                        enabled=asset.vm_power_enabled and scope is not None,
                    )
                )
                return
            if not binding_changed and verified:
                if ctl.capability_observed_at < now - timedelta(seconds=15):
                    ctl.capability_observed_at = now
                if ctl.phase in {"ONLINE", "IDLE"}:
                    scope = dedicated_scope(db, asset)
                    if ctl.phase == "IDLE" and (
                        not asset.vm_power_enabled or scope != ctl.scope_environment_id
                    ):
                        ctl.phase, ctl.idle_due_at = "ONLINE", None
                    ctl.scope_environment_id = scope
                    ctl.enabled = asset.vm_power_enabled and scope is not None
                elif ctl.phase == "PARKED":
                    if asset.proxmox_status == ProxmoxStatus.RUNNING and ctl.operation_id:
                        parked = db.get(VmPowerOperation, ctl.operation_id)
                        if (
                            parked
                            and parked.completed_at
                            and asset.proxmox_last_synced_at
                            and asset.proxmox_last_synced_at > parked.completed_at
                        ):
                            # The VM was already started outside this workflow.
                            # Discard the old shutdown as a future wake authority.
                            ctl.phase, ctl.operation_id = "ONLINE", None
                    ctl.enabled = (
                        asset.vm_power_enabled
                        and ctl.scope_environment_id is not None
                        and ctl.scope_environment_id == dedicated_scope(db, asset)
                    )
            if not verified and not binding_changed:
                # Expire the capability immediately. Track any submitted operation
                # but require fresh permission and a new release for another shutdown.
                ctl.capability_observed_at = min(
                    ctl.capability_observed_at, now - timedelta(seconds=91)
                )
                if ctl.phase == "IDLE":
                    ctl.phase, ctl.idle_due_at = "ONLINE", None
                ctl.enabled = False
            phase, pending, op_id, due = (
                ctl.phase,
                ctl.wake_request_id,
                ctl.operation_id,
                ctl.idle_due_at,
            )
            op = db.get(VmPowerOperation, op_id) if op_id else None
            action, state, issued, upid = (
                (op.action, op.state, op.issued_at, op.task_upid)
                if op
                else (None, None, None, None)
            )
            allow_new = asset.vm_power_enabled and ctl.enabled and verified and not binding_changed
        if (
            pending
            and not allow_new
            and not (
                action == "START"
                and state in {"ISSUING", "TRACKING", "WAIT_RDP", "UNKNOWN", "SUCCEEDED"}
            )
        ):
            self._fail_request(pending)
            return
        if phase == "READY" and pending:
            # The API resumes READY with its current admission policy and transfer volume.
            return
        if phase == "REVIEW" and pending:
            self._fail_request(pending)
            return
        if binding_changed:
            return
        awaiting_start = phase == "STARTING" and action == "SHUTDOWN" and state == "SUCCEEDED"
        if (
            phase in {"STOPPING", "STARTING", "REVIEW"}
            and op_id
            and action
            and issued
            and not awaiting_start
        ):
            if state in {"TRACKING", "WAIT_RDP", "UNKNOWN"} and upid:
                self._observe(target, digest, op_id, action, upid, issued)
            elif state == "ISSUING" and issued < now - timedelta(seconds=30):
                self._set_error(target, op_id, "POWER_SUBMISSION_UNKNOWN", uncertain=True)
            return
        if not allow_new:
            return
        if phase == "IDLE" and due and due <= now:
            self._prepare(target, digest, "SHUTDOWN")
        elif phase == "STARTING" and pending:
            self._prepare(target, digest, "START")

    def _fail_request(self, request_id: UUID) -> None:
        from app.workspaces.service import fail_wake_acquisition

        with self.factory() as session:
            fail_wake_acquisition(session, request_id)

    def recover_task(self, operation_id: UUID, upid: str) -> None:
        """Attach only the original task found by an operator in PVE's task history."""
        with self.factory() as db:
            operation = db.get(VmPowerOperation, operation_id)
            if operation is None or operation.state != "UNKNOWN":
                raise PowerError("POWER_RECOVERY_NOT_REQUIRED")
            target = next(
                (t for t in self.provider.config.targets if t.instance_id == operation.instance_id),
                None,
            )
            if not target or self.provider.config.target_digest(target) != operation.target_digest:
                raise PowerError("POWER_TARGET_MISMATCH")
            action = operation.action
            if not check_upid(upid, target, action, self.provider.identity):
                raise PowerError("POWER_TASK_ID_UNCONFIRMED")
            issued = operation.issued_at.replace(tzinfo=timezone.utc).timestamp()
            if abs(int(upid.split(":")[4], 16) - issued) > 60:
                raise PowerError("POWER_TASK_TIME_MISMATCH")
        self.provider.task_state(target, action, upid)
        with self.factory.begin() as db:
            _, ctl = _locked(db, target)
            operation = db.get(VmPowerOperation, operation_id, with_for_update=True)
            if (
                not ctl
                or ctl.operation_id != operation_id
                or ctl.phase != "REVIEW"
                or operation is None
                or operation.state != "UNKNOWN"
                or operation.task_upid not in (None, upid)
            ):
                raise PowerError("POWER_RECOVERY_CHANGED")
            used = db.scalar(
                select(VmPowerOperation.id)
                .where(VmPowerOperation.task_upid == upid, VmPowerOperation.id != operation_id)
                .limit(1)
            )
            if used:
                raise PowerError("POWER_TASK_ALREADY_BOUND")
            operation.state, operation.task_upid = "TRACKING", upid
            ctl.phase = "STOPPING" if action == "SHUTDOWN" else "STARTING"
            audit_power(
                db,
                "VM_POWER_RECOVERY_ATTACHED",
                ctl.instance_id,
                "SUCCESS",
                {"operation_id": str(operation_id)},
            )

    def _prepare(self, target: Target, digest: str, action: Action) -> None:
        # Preflight can race a release, new reservation, rebind or maintenance.
        # Compare the original deadline/reservation again under the shared fence.
        with self.factory.begin() as db:
            _, ctl = _locked(db, target)
            if ctl is None or snapshot_operation(db, target.instance_id, lock=True):
                return
            original = (
                ctl.phase,
                ctl.wake_request_id,
                ctl.idle_due_at,
                ctl.target_digest,
                ctl.operation_id,
            )
            previous = db.get(VmPowerOperation, ctl.operation_id) if ctl.operation_id else None
            if (
                action == "START"
                and previous
                and previous.action == "START"
                and previous.state in {"ISSUING", "TRACKING", "WAIT_RDP", "UNKNOWN"}
            ):
                return
            origin = parked_origin(db, ctl) if action == "START" else None
            parked_upid = origin.task_upid if origin else None
            verified_tasks = verified_parked_tasks(db, origin) if origin else frozenset()
        reason = None
        try:
            if action == "START" and not parked_upid:
                raise PowerError("POWER_PARK_PROVENANCE_LOST")
            if verified_tasks:
                self.provider.verify_task_history(
                    target, parked_upid, verified_snapshot_tasks=verified_tasks
                )
            else:
                self.provider.verify_task_history(target, parked_upid)
            snapshot = self.provider.state(target)
            if action == "START":
                if snapshot.status != ProxmoxStatus.STOPPED:
                    raise PowerError("POWER_VM_STATE_CHANGED")
                if not self.provider.can_start(target, snapshot):
                    raise PowerError("POWER_CAPACITY_INSUFFICIENT")
            elif snapshot.status != ProxmoxStatus.RUNNING:
                raise PowerError("POWER_VM_STATE_CHANGED")
        except PowerError as exc:
            reason = str(exc)
        checked_at = time.monotonic()
        with self.factory.begin() as db:
            asset, ctl = _locked(db, target)
            if (
                not ctl
                or not ctl.enabled
                or not asset.vm_power_enabled
                or ctl.target_digest != digest
                or (
                    ctl.phase,
                    ctl.wake_request_id,
                    ctl.idle_due_at,
                    ctl.target_digest,
                    ctl.operation_id,
                )
                != original
            ):
                return
            now = utcnow()
            if action == "SHUTDOWN" and (
                ctl.phase != "IDLE" or not ctl.idle_due_at or ctl.idle_due_at > now
            ):
                return
            if action == "START" and (ctl.phase != "STARTING" or not ctl.wake_request_id):
                return
            if snapshot_operation(db, target.instance_id, lock=True):
                return
            try:
                _available(db, ctl, asset)
                if action == "START":
                    if ctl.wake_request_id is None or not wake_authorized(
                        db, ctl.wake_request_id, asset.id, now
                    ):
                        raise PowerError("POWER_REQUEST_NOT_AUTHORIZED")
                    another = db.scalar(
                        select(VmPowerOperation.id)
                        .where(
                            VmPowerOperation.node == target.node,
                            VmPowerOperation.action == "START",
                            VmPowerOperation.state.in_(
                                ("ISSUING", "TRACKING", "WAIT_RDP", "UNKNOWN")
                            ),
                        )
                        .limit(1)
                        .with_for_update(read=True)
                    )
                    if another:
                        return
                if reason:
                    raise PowerError(reason)
                # A contended database lock can outlive the external preflight. Repeat
                # the reads on the next tick rather than issuing against stale facts.
                if time.monotonic() - checked_at > 2:
                    return
            except (PowerError, AppError) as exc:
                _review(db, ctl, exc.code if isinstance(exc, AppError) else str(exc))
                return
            operation_id = uuid4()
            db.add(
                VmPowerOperation(
                    id=operation_id,
                    instance_id=asset.id,
                    action=action,
                    state="ISSUING",
                    node=target.node,
                    vm_id=target.vm_id,
                    target_digest=digest,
                    issued_at=now,
                )
            )
            ctl.phase = "STARTING" if action == "START" else "STOPPING"
            ctl.operation_id = operation_id
            ctl.idle_due_at = None
            ctl.last_error = None
            audit_power(
                db,
                "VM_POWER_DISPATCHED",
                asset.id,
                "SUCCESS",
                {"operation_id": str(operation_id), "action": action},
            )
        # Only this stack frame owns the one dispatch. Even a lost response cannot re-enter it.
        try:
            upid = self.provider.submit(target, action)
        except PowerRejected as exc:
            self._set_error(target, operation_id, str(exc), uncertain=False)
            return
        except PowerError as exc:
            self._set_error(target, operation_id, str(exc), uncertain=True)
            return
        with self.factory.begin() as db:
            _, ctl = _locked(db, target, require_open=False)
            operation = db.get(VmPowerOperation, operation_id, with_for_update=True)
            if (
                ctl
                and ctl.operation_id == operation_id
                and operation
                and operation.state in {"ISSUING", "UNKNOWN"}
                and operation.task_upid is None
            ):
                operation.task_upid = upid
                operation.state = "TRACKING"

    def _set_error(self, target: Target, op_id: UUID, reason: str, *, uncertain: bool) -> None:
        with self.factory.begin() as db:
            _, ctl = _locked(db, target, require_open=False)
            op = db.get(VmPowerOperation, op_id, with_for_update=True)
            if ctl and ctl.operation_id == op_id and op and op.state not in {"FAILED", "SUCCEEDED"}:
                _review(db, ctl, reason, op, uncertain=uncertain)

    def _observe(
        self,
        target: Target,
        digest: str,
        op_id: UUID,
        action: Action,
        upid: str,
        issued_at: datetime,
    ) -> None:
        try:
            state = self.provider.task_state(target, action, upid)
            if state == "failed":
                self._set_error(target, op_id, "POWER_TASK_FAILED", uncertain=False)
                return
            if state != "ok":
                if utcnow() - issued_at > TASK_TIMEOUT:
                    self._set_error(target, op_id, "POWER_TASK_TIMEOUT", uncertain=True)
                return
            with self.factory.begin() as db:
                asset, ctl = _locked(db, target)
                if not ctl or ctl.operation_id != op_id or ctl.target_digest != digest:
                    return
                ticket = reserve_locked_observation(
                    asset,
                    now=utcnow(),
                    timeout_seconds=25,
                    trigger="ADMIN",
                    provider_identity=digest,
                )
            snapshot = self.provider.state(target)
            expected = ProxmoxStatus.RUNNING if action == "START" else ProxmoxStatus.STOPPED
            if snapshot.status != expected:
                raise PowerError("POWER_STATE_NOT_CONFIRMED")
            ready = action != "START" or self.provider.rdp_ready(target)
            with self.factory.begin() as db:
                asset, ctl = _locked(db, target)
                op = db.get(VmPowerOperation, op_id, with_for_update=True)
                if (
                    not ctl
                    or ctl.operation_id != op_id
                    or ctl.target_digest != digest
                    or not matches(ctl, asset)
                    or not op
                    or op.state in {"FAILED", "SUCCEEDED"}
                ):
                    return
                completion = complete_locked_observation(
                    db,
                    asset,
                    ticket,
                    snapshot=snapshot,
                    current_provider_identity=digest,
                    service_actor="vm-power-worker",
                )
                if not completion.accepted:
                    return
                if not ready:
                    if utcnow() - issued_at > TASK_TIMEOUT:
                        _review(db, ctl, "POWER_RDP_NOT_READY", op)
                    else:
                        op.state = "WAIT_RDP"
                    return
                op.state, op.completed_at, op.error = "SUCCEEDED", utcnow(), None
                if dedicated_scope(db, asset) != ctl.scope_environment_id:
                    _review(db, ctl, "POWER_SCOPE_CHANGED")
                    return
                ctl.last_error = None
                if action == "SHUTDOWN":
                    ctl.phase = "STARTING" if ctl.wake_request_id else "PARKED"
                elif ctl.wake_request_id:
                    ctl.phase = "READY"
                else:
                    ctl.phase = "ONLINE"
                    db.flush()
                    mark_released(db, asset, utcnow())
                audit_power(
                    db,
                    "VM_POWER_COMPLETED",
                    asset.id,
                    "SUCCESS",
                    {"operation_id": str(op_id), "action": action},
                )
        except PowerError as exc:
            if utcnow() - issued_at >= TASK_TIMEOUT:
                self._set_error(target, op_id, str(exc), uncertain=True)


def main() -> None:
    # Retained 0040 rollback only. Do not start the pre-capacity scheduler or
    # snapshot dispatcher, even if an obsolete service unit is still enabled.
    raise SystemExit("POWER_DISABLED_RETAINED_0040")


def _legacy_main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True, type=argparse.FileType("rb"))
    parser.add_argument("--recover-operation", type=UUID)
    parser.add_argument("--upid")
    args = parser.parse_args()
    try:
        with args.config as config_file:
            config = PowerConfig.model_validate_json(config_file.read(512 * 1024))
        from app.proxmox.snapshots import SnapshotProvider
        from app.tasks.vm_snapshots import SnapshotWorker

        worker = PowerWorker(SessionLocal, PowerProvider(config))
        snapshots = SnapshotWorker(SessionLocal, worker.provider, SnapshotProvider(worker.provider))
    except (ValueError, OSError, PowerError):
        raise SystemExit("POWER_WORKER_CONFIGURATION_INVALID") from None
    if args.recover_operation is not None or args.upid is not None:
        if not args.recover_operation or not args.upid:
            parser.error("--recover-operation and --upid must be supplied together")
        worker.recover_task(args.recover_operation, args.upid)
        return
    stopping = threading.Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: stopping.set())
    while not stopping.is_set():
        for target in config.targets:
            if stopping.is_set():
                break
            try:
                snapshots.tick(target)
                worker.tick(target)
            except (PowerError, AppError):
                logger.warning("Power target temporarily unavailable")
            except Exception:
                # Avoid logging SQL parameters, catalog addresses, raw PVE replies or credentials.
                logger.error("Power worker iteration failed")
        stopping.wait(2)


if __name__ == "__main__":
    main()
