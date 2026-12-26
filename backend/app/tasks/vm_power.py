"""Bounded power transitions for a private, allowlisted worker deployment."""

import argparse
import logging
import signal
import threading
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, sessionmaker

from app.api.errors import AppError
from app.auth.hospital_access import lock_hospital_access
from app.db.models import (
    ProxmoxStatus,
    WorkspaceCollaboration,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceReuseStatus,
    utcnow,
)
from app.db.session import SessionLocal
from app.proxmox import capacity
from app.proxmox.guest_network import AddressError, identity
from app.proxmox.power import (
    Action,
    PowerConfig,
    PowerError,
    PowerProvider,
    PowerRejected,
    RegisteredTarget,
    Target,
    _current_rdp_endpoint,
    check_upid,
)
from app.proxmox.service import complete_locked_observation, reserve_locked_observation
from app.tasks import vm_capacity as scheduler
from app.workspaces.capacity import (
    PENDING,
    CapacityNode,
    PowerEnrollment,
    enrollment_matches,
    queue_deadline,
)
from app.workspaces.network import AssetNetwork, Binding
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
from app.workspaces.wake_request import WorkspaceWakeRequest, wake_authorized

logger = logging.getLogger(__name__)
TASK_TIMEOUT = timedelta(minutes=5)
TRANSIENT = {"POWER_HTTP_ERROR", "POWER_RESPONSE_UNCONFIRMED", "POWER_CAPACITY_UNKNOWN"}
if TYPE_CHECKING:
    from app.tasks.vm_snapshots import SnapshotWorker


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


def _available(
    session: Session, ctl: VmPowerControl, instance: WorkspaceInstance, action: Action | None = None
) -> None:
    assert_new_activity_allowed(
        session,
        target_instance_id=instance.id,
        proxmox_node=instance.proxmox_node,
        proxmox_vm_id=instance.proxmox_vm_id,
        connection_id=instance.guacamole_connection_id,
    )
    network = session.get(AssetNetwork, instance.id, with_for_update=True, populate_existing=True)
    if action is None:
        # Capacity selection checks both the waiting desktop and possible victims.
        # A DHCP grace period must never be shortened to satisfy another request.
        if network and network.recovery_start:
            raise PowerError("POWER_NETWORK_RESERVED")
        action = "START" if ctl.phase == "STARTING" else "SHUTDOWN"
    if network and (
        (action == "SHUTDOWN" and network.reservation)
        or (action == "START" and network.mode == "AUTO" and (
            not network.reservation or network.reservation != ctl.wake_request_id
            or network.failures >= 3
            or (network.cooldown_until and network.cooldown_until > utcnow())
        ))
        or (network.reservation and network.reservation != ctl.wake_request_id)
        or (network.mode == "AUTO" and not Binding.of(instance).matches(network))
    ):
        raise PowerError("POWER_NETWORK_RESERVED")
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
                or_(
                    WorkspaceCollaboration.state != "closed",
                    WorkspaceCollaboration.active_parent_id.is_not(None),
                    WorkspaceCollaboration.release_after_close.is_(True),
                    WorkspaceCollaboration.activated_at.is_not(None)
                    & or_(
                        WorkspaceCollaboration.close_runtime_generation.is_(None),
                        WorkspaceCollaboration.close_witness_id.is_(None),
                        WorkspaceCollaboration.stop_operation_id.is_(None),
                        WorkspaceCollaboration.stop_generation.is_(None),
                    ),
                ),
            )
            .limit(1)
        )
        is not None
    ):
        raise PowerError("POWER_TARGET_BUSY")


def _registered_binding(
    asset: WorkspaceInstance, network: AssetNetwork | None, target: Target
) -> bool:
    if not isinstance(target, RegisteredTarget) and (not network or network.mode == "MANUAL"):
        return True
    return bool(
        asset.registration_source_marker and network and network.mode == "AUTO"
        and Binding.of(asset).matches(network)
        and network.vm_uuid == target.vm_uuid and network.mac
        and (not isinstance(target, RegisteredTarget) or network.mac == target.mac)
        and (network.node, network.vm_id, network.connection_id)
        == (target.node, target.vm_id, target.connection_id)
    )


def _recovery_origin(
    db: Session, ctl: VmPowerControl, target: Target, network: AssetNetwork, now: datetime
) -> str | None:
    """Only the successful start of this unused desktop may justify network-timeout parking."""
    if not network.recovery_start:
        return None
    if (
        network.mode != "AUTO" or network.reservation or ctl.wake_request_id
        or ctl.phase != "IDLE" or not ctl.idle_due_at or ctl.idle_due_at > now
        or ctl.operation_id != network.recovery_start
        or target.vm_uuid != network.vm_uuid
    ):
        raise PowerError("POWER_RECOVERY_PROVENANCE_LOST")
    op = db.get(
        VmPowerOperation, network.recovery_start, with_for_update=True, populate_existing=True
    )
    if (
        not op or not op.task_upid or op.state != "SUCCEEDED" or op.action != "START"
        or not op.completed_at or op.completed_at + timedelta(minutes=10) > now
        or op.instance_id != target.instance_id or op.target_digest != ctl.target_digest
        or op.node != target.node or op.vm_id != target.vm_id
        or db.scalar(select(WorkspaceLease.id).where(
            WorkspaceLease.workspace_instance_id == target.instance_id,
            WorkspaceLease.started_at >= op.issued_at,
        ).limit(1))
    ):
        raise PowerError("POWER_RECOVERY_PROVENANCE_LOST")
    return op.task_upid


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
        self._capability: dict[UUID, tuple[float, bool, Target]] = {}

    def refresh_targets(self) -> tuple[Target, ...]:
        """Join the private host's current declarations with the administrator's VM pins."""
        config = self.provider.config
        if not config.registration_digests:
            return tuple(config.targets)
        additions = []
        with self.factory() as db:
            rows = db.execute(
                select(AssetNetwork, WorkspaceInstance)
                .join(WorkspaceInstance, WorkspaceInstance.id == AssetNetwork.instance_id)
                .where(
                    AssetNetwork.mode == "AUTO", AssetNetwork.vm_uuid.is_not(None),
                    AssetNetwork.mac.is_not(None),
                    WorkspaceInstance.registration_source_marker.is_not(None),
                )
            )
            for policy, asset in rows:
                if not policy.vm_uuid or not policy.mac or not Binding.of(asset).matches(policy):
                    continue
                try:
                    candidate = RegisteredTarget(
                        instance_id=policy.instance_id, node=policy.node, vm_id=policy.vm_id,
                        connection_id=policy.connection_id, vm_uuid=policy.vm_uuid, mac=policy.mac,
                    )
                except ValueError:
                    continue
                additions.append(candidate)
        self.provider.refresh_registrations(additions)
        return self.provider.live_targets()

    def _target_verified(self, target: Target) -> bool:
        checked = self._capability.get(target.instance_id)
        if checked and checked[2] == target and time.monotonic() - checked[0] < 30:
            return checked[1]
        try:
            if isinstance(target, RegisteredTarget):
                self._check_binding(target)
            else:
                self.provider.check_capability(target)
        except PowerError as exc:
            if str(exc) in TRANSIENT:
                raise
            verified = False
        else:
            verified = True
        self._capability[target.instance_id] = (time.monotonic(), verified, target)
        return verified

    def tick(self, target: Target) -> None:
        """Process one target, without holding SQL locks during network IO."""
        digest = self.provider.config.target_digest(target)
        try:
            verified = self._target_verified(target)
        except PowerError:
            # Do not discard a reservation or prevent tracking an issued task on a read outage.
            verified = None
        with self.factory.begin() as db:
            asset, ctl = _locked(db, target)
            if snapshot_operation(db, target.instance_id, lock=True):
                return
            network = db.get(AssetNetwork, asset.id)
            compatible = (
                asset.proxmox_node,
                asset.proxmox_vm_id,
                asset.guacamole_connection_id,
            ) == (target.node, target.vm_id, target.connection_id) and _registered_binding(
                asset, network, target
            )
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
                if not verified or not compatible:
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
                        enabled=asset.vm_power_enabled and scope is not None
                        and not isinstance(target, RegisteredTarget),
                    )
                )
                return
            if not binding_changed and verified:
                if ctl.capability_observed_at < now - timedelta(seconds=15):
                    ctl.capability_observed_at = now
                if ctl.phase in {"ONLINE", "IDLE", "DORMANT", "PARKED"}:
                    scope = dedicated_scope(db, asset, staging=ctl.phase == "DORMANT")
                    enrollment = db.get(PowerEnrollment, asset.id)
                    if isinstance(target, RegisteredTarget) and enrollment is None:
                        ctl.enabled = False
                        if ctl.phase == "IDLE":
                            ctl.phase, ctl.idle_due_at = "ONLINE", None
                        return
                    if enrollment and not enrollment_matches(enrollment, digest, scope):
                        ctl.enabled = False
                        if scope is not None and scope != enrollment.environment_id:
                            ctl.last_error = "POWER_SCOPE_CHANGED"
                            ctl.phase = "REVIEW"
                        if ctl.phase == "IDLE":
                            ctl.phase, ctl.idle_due_at = "ONLINE", None
                        return
                    if ctl.phase != "PARKED":
                        if (
                            enrollment
                            and asset.vm_power_enabled
                            and not ctl.wake_request_id
                            and asset.proxmox_status == ProxmoxStatus.STOPPED
                        ):
                            if ctl.operation_id:
                                previous = db.get(VmPowerOperation, ctl.operation_id)
                                if not previous or previous.state not in {"SUCCEEDED", "FAILED"}:
                                    return
                            ctl.phase, ctl.idle_due_at, ctl.operation_id = "DORMANT", None, None
                        elif (
                            ctl.phase == "DORMANT" and asset.proxmox_status == ProxmoxStatus.RUNNING
                        ):
                            ctl.phase = "ONLINE"
                        ctl.enabled = asset.vm_power_enabled and scope is not None
                    if ctl.phase == "IDLE" and (
                        not asset.vm_power_enabled or scope != ctl.scope_environment_id
                    ):
                        ctl.phase, ctl.idle_due_at = "ONLINE", None
                    if ctl.phase != "PARKED":
                        ctl.scope_environment_id = scope
                if ctl.phase == "PARKED":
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
            if verified is False and not binding_changed:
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
            allow_new = (
                asset.vm_power_enabled
                and ctl.enabled
                and verified is not False
                and not binding_changed
            )
            reclaim = scheduler.reclaim_request(db, target) if phase == "IDLE" else None
            if phase == "STARTING" and pending and state not in PENDING:
                from app.db.models import WorkspaceLeaseAcquisition

                request = db.get(WorkspaceWakeRequest, pending)
                record = db.get(WorkspaceLeaseAcquisition, pending)
                if (
                    not request
                    or not record
                    or now
                    >= queue_deadline(request, record.created_at, db.get(CapacityNode, target.node))
                    or not wake_authorized(db, pending, asset.id, now)
                ):
                    allow_new = False
        if pending and not allow_new and not (action == "START" and state in PENDING):
            self._fail_request(pending)
            return
        if phase == "READY" and pending:
            # The API resumes READY with its current admission policy and transfer volume.
            return
        if phase == "REVIEW" and pending and state != "UNKNOWN":
            self._fail_request(pending)
            return
        if binding_changed:
            return
        awaiting_start = phase == "STARTING" and pending and state == "SUCCEEDED"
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
        if not allow_new or not verified:
            return
        if phase == "IDLE" and due and (due <= now or reclaim):
            self._prepare(target, digest, "SHUTDOWN", reclaim if due > now else None)
        elif phase == "STARTING" and pending:
            self._prepare(target, digest, "START")

    def _check_binding(self, target: Target) -> None:
        config = self.provider.config
        if config.dynamic_rdp:
            if _current_rdp_endpoint(config.endpoint_digest(target)) is None:
                raise PowerError("POWER_RESPONSE_UNCONFIRMED")
        elif config.rdp_endpoints is not None and target.instance_id not in config.rdp_endpoints:
            raise PowerError("POWER_TARGET_MISMATCH")
        self.provider.check_capability(target)

    def _fail_request(self, request_id: UUID) -> None:
        from app.workspaces.service import fail_wake_acquisition

        with self.factory() as session:
            fail_wake_acquisition(session, request_id)

    def recover_task(self, operation_id: UUID, upid: str) -> None:
        """Attach only the original task found by an operator in PVE's task history."""
        targets = self.refresh_targets()
        with self.factory() as db:
            operation = db.get(VmPowerOperation, operation_id)
            if operation is None or operation.state != "UNKNOWN":
                raise PowerError("POWER_RECOVERY_NOT_REQUIRED")
            target = next(
                (t for t in targets if t.instance_id == operation.instance_id),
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

    def _prepare(
        self, target: Target, digest: str, action: Action, reclaim: UUID | None = None
    ) -> None:
        # Preflight can race a release, new reservation, rebind or maintenance.
        # Compare the original deadline/reservation again under the shared fence.
        with self.factory.begin() as db:
            asset, ctl = _locked(db, target)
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
            entry = db.get(PowerEnrollment, target.instance_id)
            enrolled = bool(entry and enrollment_matches(entry, digest, dedicated_scope(db, asset)))
            if entry and (not enrolled or (action == "SHUTDOWN" and entry.mode != "AUTO")):
                return
            network = db.get(AssetNetwork, asset.id, with_for_update=True)
            if not _registered_binding(asset, network, target):
                return
            pin = network.mac if network and network.mode == "AUTO" else None
            policy_version = network.revision if network else None
            if isinstance(target, RegisteredTarget) and not enrolled:
                return
            recovery = None
            if network and action == "SHUTDOWN":
                if network.reservation or (network.recovery_start and (reclaim or not enrolled)):
                    return
                if network.recovery_start and (not ctl.idle_due_at or ctl.idle_due_at > utcnow()):
                    return
                try:
                    recovery = _recovery_origin(db, ctl, target, network, utcnow())
                except PowerError as exc:
                    _review(db, ctl, str(exc))
                    return
            enrollment_version = asset.vm_power_revision
            node = scheduler.locked_node(db, target.node)
            if not node.revision:
                return
            policy_revision = node.revision
            waiting_target = None
            if reclaim:
                request = db.get(WorkspaceWakeRequest, reclaim)
                if not request:
                    return
                live = (
                    self.provider.live_targets() if self.provider.config.registration_digests
                    else self.provider.config.targets
                )
                waiting_target = next(
                    (
                        t for t in live
                        if t.instance_id == request.instance_id and t.node == target.node
                    ),
                    None,
                )
                if not waiting_target:
                    return
            if action == "START" and (
                not ctl.wake_request_id
                or not node.revision
                or not scheduler.turn(db, node, ctl.wake_request_id, utcnow())
                or scheduler.start_busy(db, target.node)
                or scheduler.restoring(db, target.node)
            ):
                return
            origin = parked_origin(db, ctl) if action == "START" and not enrolled else None
            parked_upid = origin.task_upid if origin else None
            verified_tasks = verified_parked_tasks(db, origin) if origin else frozenset()
        reason = None
        sample, pools, hard_limit = None, [], False
        sampled = utcnow()
        try:
            if action == "START" and not parked_upid and not enrolled:
                raise PowerError("POWER_PARK_PROVENANCE_LOST")
            if waiting_target:
                # A request can be cancelled, its disk can fill, or another VM can
                # power off between selecting an idle desktop and shutting it down.
                self._check_binding(waiting_target)
                self.provider.verify_task_history(waiting_target, None)
                desired = self.provider.state(waiting_target)
                if desired.status != ProxmoxStatus.STOPPED:
                    return
                pools = capacity.target_pools(self.provider, waiting_target)
                sampled = utcnow()
                sample = capacity.sample_node(self.provider, waiting_target)
                if (
                    sample["qemu"].get(str(waiting_target.vm_id), {}).get("maxmem")
                    != desired.memory_max_bytes
                ):
                    return
                hard_limit = self.provider.can_start(waiting_target, desired)
            self._check_binding(target)
            if action == "START":
                try:
                    pools = capacity.target_pools(self.provider, target)
                    sampled = utcnow()
                    sample = capacity.sample_node(self.provider, target)
                except PowerError:
                    sample = None
            if recovery:
                self.provider.verify_task_history(target, None, recovery_start=recovery)
            elif verified_tasks:
                self.provider.verify_task_history(
                    target, parked_upid, verified_snapshot_tasks=verified_tasks
                )
            else:
                self.provider.verify_task_history(target, parked_upid)
            snapshot = self.provider.state(target)
            if pin and not isinstance(target, RegisteredTarget):
                conf = self.provider._call(target, f"qemu/{target.vm_id}/config?current=1")
                try:
                    if not isinstance(conf, dict) or identity(conf) != (target.vm_uuid, pin):
                        raise PowerError("POWER_TARGET_MISMATCH")
                except AddressError:
                    raise PowerError("POWER_TARGET_MISMATCH") from None
            if action == "START":
                if snapshot.status != ProxmoxStatus.STOPPED:
                    raise PowerError("POWER_VM_STATE_CHANGED")
                if (
                    sample
                    and sample["qemu"].get(str(target.vm_id), {}).get("maxmem")
                    != snapshot.memory_max_bytes
                ):
                    sample = None
                hard_limit = self.provider.can_start(target, snapshot)
            elif snapshot.status != ProxmoxStatus.RUNNING:
                raise PowerError("POWER_VM_STATE_CHANGED")
        except PowerError as exc:
            reason = str(exc)
            if reclaim or (action == "SHUTDOWN" and reason in TRANSIENT):
                return
        checked_at = time.monotonic()
        with self.factory.begin() as db:
            if action == "START" or reclaim:
                lock_hospital_access(db)
            asset, ctl = _locked(db, target)
            if (
                not ctl
                or not ctl.enabled
                or not asset.vm_power_enabled
                or asset.vm_power_revision != enrollment_version
                or scheduler.locked_node(db, target.node).revision != policy_revision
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
                ctl.phase != "IDLE"
                or not ctl.idle_due_at
                or (ctl.idle_due_at > now and not reclaim)
            ):
                return
            if action == "START" and (ctl.phase != "STARTING" or not ctl.wake_request_id):
                return
            if snapshot_operation(db, target.instance_id, lock=True):
                return
            # A new warm reservation wins over both timer- and capacity-driven
            # shutdown. It is normal contention, not a failed power operation.
            network = db.get(AssetNetwork, asset.id, with_for_update=True, populate_existing=True)
            if action == "SHUTDOWN" and network and network.reservation:
                return
            if not _registered_binding(asset, network, target):
                return
            if (network.revision if network else None) != policy_version:
                return
            try:
                _available(db, ctl, asset, action)
                if action == "SHUTDOWN":
                    current_origin = (
                        _recovery_origin(db, ctl, target, network, now) if network else None
                    )
                    if current_origin != recovery:
                        return
                entry = db.get(PowerEnrollment, asset.id)
                if enrolled and (
                    not entry or not enrollment_matches(entry, digest, ctl.scope_environment_id)
                    or (action == "SHUTDOWN" and entry.mode != "AUTO")
                ):
                    return
                if reclaim and (
                    not waiting_target
                    or not sample
                    or not scheduler.can_reclaim(
                        db,
                        target,
                        reclaim,
                        now,
                        waiting_target,
                        self.provider.config.target_digest(waiting_target),
                        sample,
                        pools,
                        sampled,
                        hard_limit,
                    )
                ):
                    return
                if action == "START":
                    if ctl.wake_request_id is None or not wake_authorized(
                        db, ctl.wake_request_id, asset.id, now, locked=True
                    ):
                        return
                    if reason in TRANSIENT:
                        sample, reason = None, None
                    if not reason and not scheduler.gate_start(
                        db, target, ctl.wake_request_id, sample, pools, sampled, hard_limit
                    ):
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
                {
                    "operation_id": str(operation_id),
                    "action": action,
                    "pressure_reclaim": bool(reclaim),
                },
            )
            scheduler.record_change(db, target.node, operation_id, snapshot.memory_max_bytes)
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
                if not uncertain:
                    scheduler.record_change(db, target.node, op_id)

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
                network = db.get(AssetNetwork, asset.id)
                auto_network = bool(network and network.mode == "AUTO")
            snapshot = self.provider.state(target)
            expected = ProxmoxStatus.RUNNING if action == "START" else ProxmoxStatus.STOPPED
            if snapshot.status != expected:
                raise PowerError("POWER_STATE_NOT_CONFIRMED")
            # AUTO leases are not issued by this worker: the API checks the guest
            # address and RDP readiness for the original reservation before renting.
            ready = action != "START" or auto_network or self.provider.rdp_ready(target)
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
                        scheduler.record_change(db, target.node, op_id)
                    else:
                        op.state = "WAIT_RDP"
                    return
                op.state, op.completed_at, op.error = "SUCCEEDED", utcnow(), None
                scheduler.record_change(db, target.node, op_id)
                if dedicated_scope(db, asset) != ctl.scope_environment_id:
                    _review(db, ctl, "POWER_SCOPE_CHANGED")
                    return
                ctl.last_error = None
                if action == "SHUTDOWN":
                    network = db.get(AssetNetwork, asset.id, with_for_update=True)
                    if network:
                        network.recovery_start = None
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


def serve(worker: PowerWorker, snapshots: "SnapshotWorker", stopping: threading.Event) -> None:
    """Bound fan-out, never run two iterations of a target concurrently.

    Snapshot discovery and periodic aggregate sampling cannot consume the
    power/reconciliation workers. State-changing paths use the SQL fence.
    """
    config = worker.provider.config
    targets = tuple(config.targets)
    representatives = {t.node: t for t in targets}
    next_refresh = 0.0
    scheduled: dict[tuple[str, str | UUID], Future[None]] = {}
    due: dict[tuple[str, str | UUID], float] = {}
    key: tuple[str, str | UUID]
    with (
        ThreadPoolExecutor(max_workers=4) as operations,
        ThreadPoolExecutor(max_workers=3) as reports,
        ThreadPoolExecutor(max_workers=2) as sampling,
    ):
        while not stopping.is_set():
            now = time.monotonic()
            if config.registration_digests and now >= next_refresh:
                next_refresh = now + 15
                try:
                    targets = worker.refresh_targets()
                    representatives = {t.node: t for t in targets}
                except Exception:
                    # Existing issued operations still need reconciliation. Every
                    # mutation revalidates the database and live host projection.
                    logger.warning("Power registration view temporarily unavailable")
            for key, future in list(scheduled.items()):
                if not future.done():
                    continue
                del scheduled[key]
                try:
                    future.result()
                except (PowerError, AppError):
                    logger.warning("Power target temporarily unavailable")
                except Exception:
                    logger.error("Power worker iteration failed")
                due[key] = now + (10 if key[0] == "sample" else 2)
            for node, target in representatives.items():
                key = ("sample", node)
                if key not in scheduled and due.get(key, 0) <= now:
                    scheduled[key] = sampling.submit(
                        scheduler.collect, worker.factory, worker.provider, target
                    )
            for target in targets:
                for kind, executor, tick in (
                    ("power", operations, worker.tick),
                    ("snapshot", reports, snapshots.tick),
                ):
                    if kind == "snapshot" and isinstance(target, RegisteredTarget):
                        continue
                    key = (kind, target.instance_id)
                    if key not in scheduled and due.get(key, 0) <= now:
                        scheduled[key] = executor.submit(tick, target)
            if scheduled:
                wait(scheduled.values(), timeout=0.5, return_when=FIRST_COMPLETED)
            else:
                stopping.wait(0.5)
        for future in scheduled.values():
            future.cancel()


def main() -> None:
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
    serve(worker, snapshots, stopping)


if __name__ == "__main__":
    main()
