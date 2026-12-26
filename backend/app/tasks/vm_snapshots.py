"""Durable one-shot snapshot execution in the private PVE worker."""

import re
import time
from datetime import timedelta
from typing import Literal, cast
from uuid import UUID

from sqlalchemy.orm import Session, sessionmaker

from app.api.errors import AppError
from app.db.models import ProxmoxStatus, VmSnapshotCapability, VmSnapshotOperation, utcnow
from app.proxmox.power import PowerError, PowerProvider, PowerRejected, Target
from app.proxmox.service import complete_locked_observation, reserve_locked_observation
from app.proxmox.snapshots import SnapshotProvider
from app.workspaces.network import observe_power_address
from app.workspaces.onboarding import assert_new_activity_allowed
from app.workspaces.snapshot_scope import scope_matches, snapshot_scope
from app.workspaces.vm_power import matches, power_control
from app.workspaces.vm_snapshots import (
    actor_allowed,
    asset_block_reason,
    change_snapshot,
    parked_origin,
    snapshot_asset,
    snapshot_operation,
    verified_parked_tasks,
)


def reason(exc: Exception) -> str:
    code = exc.code if isinstance(exc, AppError) else str(exc)
    return code if re.fullmatch(r"[A-Z][A-Z0-9_]{1,63}", code) else "SNAPSHOT_PROVIDER_UNAVAILABLE"


class SnapshotWorker:
    def __init__(
        self, factory: sessionmaker[Session], power: PowerProvider, provider: SnapshotProvider
    ):
        self.factory = factory
        self.power = power
        self.provider = provider
        self.next_reports: dict[UUID, float] = {}

    def _report(self, target: Target, digest: str) -> None:
        error: str | None
        try:
            self.provider.preflight(target)
        except PowerError as exc:
            error = reason(exc)
        else:
            error = None
        with self.factory.begin() as db:
            asset = snapshot_asset(db, target.instance_id, lock=True)
            if (asset.proxmox_node, asset.proxmox_vm_id, asset.guacamole_connection_id) != (
                target.node,
                target.vm_id,
                target.connection_id,
            ):
                error = "SNAPSHOT_BINDING_CHANGED"
            cap = db.get(VmSnapshotCapability, asset.id, with_for_update=True)
            if cap is None:
                cap = VmSnapshotCapability(instance_id=asset.id)
                db.add(cap)
            cap.target_digest, cap.observed_at, cap.error_code = digest, utcnow(), error
        self.next_reports[target.instance_id] = time.monotonic() + 35

    def _live_operation(
        self, db: Session, target: Target, op_id: UUID
    ) -> VmSnapshotOperation | None:
        # The same order used by issue and all assignment changes.
        snapshot_asset(db, target.instance_id, lock=True)
        current = snapshot_operation(db, target.instance_id, lock=True)
        return current if current and current.id == op_id else None

    def _error(self, target: Target, op_id: UUID, code: str, *, uncertain: bool) -> None:
        with self.factory.begin() as db:
            current = self._live_operation(db, target, op_id)
            if current:
                change_snapshot(db, current, "UNKNOWN" if uncertain else "FAILED", code)

    def tick(self, target: Target) -> None:
        digest = self.power.config.target_digest(target)
        with self.factory() as db:
            op = snapshot_operation(db, target.instance_id)
            if op:
                db.expunge(op)
        enabled = target.vm_id in self.power.config.snapshot_vm_ids
        if op is None:
            if enabled and time.monotonic() >= self.next_reports.get(target.instance_id, 0):
                self._report(target, digest)
            return
        if not enabled or op.target_digest != digest:
            if op.state == "QUEUED":
                self._reject_queued(target, op.id, "SNAPSHOT_BINDING_CHANGED")
            else:
                self._error(target, op.id, "SNAPSHOT_BINDING_CHANGED", uncertain=True)
            return
        if op.state == "QUEUED":
            self._dispatch(target, op)
        elif op.task_upid:
            self._observe(target, op)
        elif op.state == "ISSUING" and utcnow() - op.updated_at > timedelta(seconds=30):
            self._error(target, op.id, "SNAPSHOT_SUBMISSION_UNKNOWN", uncertain=True)

    def _business_ready(self, db: Session, target: Target, op: VmSnapshotOperation) -> None:
        asset = snapshot_asset(db, target.instance_id, lock=True)
        ctl = power_control(db, asset.id, lock=True)
        scope = snapshot_scope(db, asset)
        if scope.maintenance_hold:
            raise PowerError("SNAPSHOT_MAINTENANCE")
        if (
            not asset.registration_source_marker
            or not ctl
            or not matches(ctl, asset)
            or ctl.target_digest != op.target_digest
            or (asset.proxmox_node, asset.proxmox_vm_id, asset.guacamole_connection_id)
            != (target.node, target.vm_id, target.connection_id)
            or not scope_matches(db, asset, op, scope)
        ):
            raise PowerError("SNAPSHOT_BINDING_CHANGED")
        assert_new_activity_allowed(
            db,
            target_instance_id=asset.id,
            proxmox_node=asset.proxmox_node,
            proxmox_vm_id=asset.proxmox_vm_id,
            connection_id=asset.guacamole_connection_id,
            snapshot_operation_id=op.id,
        )
        if blocker := asset_block_reason(db, asset, ctl, scope):
            raise PowerError(blocker)

    def _dispatch(self, target: Target, op: VmSnapshotOperation) -> None:
        action = cast(Literal["CREATE", "RESTORE"], op.action)
        name = "ro-" + op.snapshot_id.hex
        description = f"RemoteOps snapshot {op.snapshot_id} {op.target_digest}"
        try:
            self.provider.check_admission(target)
            # Preflight reads run outside the SQL transaction. After taking the writer fence,
            # recheck both admission and request identity before claiming the single POST.
            self.provider.preflight(target)
            with self.factory() as db:
                ctl = power_control(db, target.instance_id)
                parked = ctl is not None and ctl.phase == "PARKED"
                origin = parked_origin(db, ctl) if ctl and parked else None
                anchor = origin.task_upid if origin else None
                extra = verified_parked_tasks(db, origin) if origin else frozenset()
            if parked and not anchor:
                raise PowerError("POWER_PARK_PROVENANCE_LOST")
            if extra:
                self.power.verify_task_history(target, anchor, verified_snapshot_tasks=extra)
            else:
                self.power.verify_task_history(target, anchor)
            if action == "RESTORE":
                if not op.pve_snapshot_time:
                    raise PowerError("SNAPSHOT_IDENTITY_INVALID")
                self.provider.verify(target, name, description, op.pve_snapshot_time)
            current_status = self.power.state(target).status
            if current_status not in (ProxmoxStatus.RUNNING, ProxmoxStatus.STOPPED):
                raise PowerError("SNAPSHOT_VM_STATE_UNKNOWN")
            running = current_status == ProxmoxStatus.RUNNING
            if parked and running:
                raise PowerError("SNAPSHOT_VM_STATE_UNKNOWN")
            checked = time.monotonic()
        except PowerError as exc:
            self._reject_queued(target, op.id, reason(exc))
            return
        with self.factory.begin() as db:
            current = self._live_operation(db, target, op.id)
            if current is None or current.state != "QUEUED":
                return
            if action == "RESTORE":
                from app.tasks.vm_capacity import record_change, start_busy

                if start_busy(db, target.node):
                    return
                record_change(db, target.node)
            try:
                self._business_ready(db, target, current)
                if not actor_allowed(db, current.actor_id):
                    raise PowerError("SNAPSHOT_NOT_AUTHORIZED")
                if utcnow() - current.created_at > timedelta(minutes=3):
                    raise PowerError("SNAPSHOT_QUEUE_EXPIRED")
            except (AppError, PowerError) as exc:
                change_snapshot(db, current, "FAILED", reason(exc))
                return
            if time.monotonic() - checked > 2:
                return
            current.original_running = running
            change_snapshot(db, current, "ISSUING")
        try:
            upid = self.provider.submit(
                target, action, name, description, running, op.pve_snapshot_time
            )
        except PowerRejected as exc:
            self._error(target, op.id, reason(exc), uncertain=False)
            return
        except PowerError as exc:
            self._error(target, op.id, reason(exc), uncertain=True)
            return
        with self.factory.begin() as db:
            current = self._live_operation(db, target, op.id)
            if current and current.state in {"ISSUING", "UNKNOWN"} and not current.task_upid:
                current.task_upid = upid
                change_snapshot(db, current, "TRACKING")

    def _reject_queued(self, target: Target, op_id: UUID, code: str) -> None:
        # Another process may already have issued while this one's GET failed.
        with self.factory.begin() as db:
            current = self._live_operation(db, target, op_id)
            if current and current.state == "QUEUED":
                change_snapshot(db, current, "FAILED", code)

    def _observe(self, target: Target, op: VmSnapshotOperation) -> None:
        action = cast(Literal["CREATE", "RESTORE"], op.action)
        assert op.task_upid is not None
        name = "ro-" + op.snapshot_id.hex
        description = f"RemoteOps snapshot {op.snapshot_id} {op.target_digest}"
        try:
            task = self.provider.task_state(target, action, op.task_upid)
            if task == "failed":
                # Rollback can fail after disk/power effects. Retain the reservation.
                self._error(target, op.id, "SNAPSHOT_PVE_TASK_FAILED", uncertain=True)
                return
            if task != "ok":
                if utcnow() - op.created_at > timedelta(minutes=30):
                    self._error(target, op.id, "SNAPSHOT_TASK_TIMEOUT", uncertain=True)
                return
            with self.factory.begin() as db:
                current = self._live_operation(db, target, op.id)
                if current is None or current.task_upid != op.task_upid:
                    return
                if current.state not in {"VERIFYING", "UNKNOWN"}:
                    change_snapshot(db, current, "VERIFYING")
                asset = snapshot_asset(db, target.instance_id, lock=True)
                ticket = reserve_locked_observation(
                    asset,
                    now=utcnow(),
                    timeout_seconds=25,
                    trigger="ADMIN",
                    provider_identity=op.target_digest,
                )
            if action == "RESTORE":
                if not op.pve_snapshot_time:
                    raise PowerError("SNAPSHOT_IDENTITY_INVALID")
                snapshot_time = self.provider.verify_restored(
                    target, name, description, op.pve_snapshot_time
                )
            else:
                snapshot_time = self.provider.verify(
                    target, name, description, op.pve_snapshot_time
                )
            if type(snapshot_time) is not int or not 0 < snapshot_time < 253402300800:
                raise PowerError("SNAPSHOT_IDENTITY_INVALID")
            observation = self.power.state(target)
            expected = ProxmoxStatus.RUNNING if op.original_running else ProxmoxStatus.STOPPED
            if observation.status != expected:
                raise PowerError("SNAPSHOT_VM_NOT_READY")
            if op.original_running:
                host = observe_power_address(self.factory, self.power, target)
                ready = (
                    self.power.rdp_ready(target) if host is None
                    else self.power.rdp_ready(target, host_override=host)
                )
                if not ready:
                    raise PowerError("SNAPSHOT_VM_NOT_READY")
            with self.factory.begin() as db:
                current = self._live_operation(db, target, op.id)
                if current is None or current.task_upid != op.task_upid:
                    return
                self._business_ready(db, target, current)
                asset = snapshot_asset(db, target.instance_id, lock=True)
                observed = complete_locked_observation(
                    db,
                    asset,
                    ticket,
                    snapshot=observation,
                    current_provider_identity=op.target_digest,
                    service_actor="vm-snapshot-worker",
                )
                if observed.accepted:
                    current.pve_snapshot_time = snapshot_time
                    change_snapshot(db, current, "SUCCEEDED")
        except (PowerError, AppError) as exc:
            if utcnow() - op.created_at > timedelta(minutes=5):
                self._error(target, op.id, reason(exc), uncertain=True)
