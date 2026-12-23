"""Shared asset monitoring rules for inventory and dashboard."""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.schema import ApiModel
from app.db.models import (
    RemoteEnvironment,
    RemoteEnvironmentAsset,
    ResourceOnboardingMode,
    ResourceOnboardingOperation,
    User,
    WorkspaceInstance,
    WorkspaceLease,
    WorkspaceLeaseStatus,
    utcnow,
)
from app.onboarding_contract import REASON_CODES, OnboardingStatus
from app.workspaces.onboarding import ACTIVE_LEASE_STATUSES
from app.workspaces.resource_evaluator import evaluate_remote_environments
from app.workspaces.vm_power import VmPowerControl, matches, worker_online


def operation_issue_filter():
    task = ResourceOnboardingOperation
    return or_(
        task.status == OnboardingStatus.NEEDS_ATTENTION,
        (task.status == OnboardingStatus.FAILED)
        & (task.updated_at >= utcnow() - timedelta(hours=24)),
    )


class AssetActivity(ApiModel):
    observed_at: datetime
    hospital_count: int
    occupied: bool
    occupant_name: str | None
    expected_release_at: datetime | None
    last_used_at: datetime | None
    idle_since: datetime | None
    idle_due_at: datetime | None
    wakeable: bool
    unavailable: bool
    unavailable_reason: str | None
    power_issue: str | None
    power_phase: str | None
    connection_update_status: str | None = None
    connection_update_reason: str | None = None


def linked_environments(session: Session, instance_ids: list[UUID]) -> dict[UUID, list[UUID]]:
    if not instance_ids:
        return {}
    modern = select(
        RemoteEnvironmentAsset.workspace_instance_id, RemoteEnvironmentAsset.remote_environment_id
    ).where(RemoteEnvironmentAsset.workspace_instance_id.in_(instance_ids))
    legacy = (
        select(WorkspaceInstance.id, RemoteEnvironment.id)
        .join(
            RemoteEnvironment,
            or_(
                WorkspaceInstance.dedicated_environment_id == RemoteEnvironment.id,
                WorkspaceInstance.pool_id == RemoteEnvironment.workspace_pool_id,
            ),
        )
        .where(
            WorkspaceInstance.id.in_(instance_ids), RemoteEnvironment.asset_list_enabled.is_(False)
        )
    )
    result: dict[UUID, list[UUID]] = {}
    for asset_id, environment_id in session.execute(modern.union(legacy)):
        result.setdefault(asset_id, []).append(environment_id)
    return {asset_id: sorted(envs) for asset_id, envs in result.items()}


def _power_issue(
    instance: WorkspaceInstance, control: VmPowerControl | None, now: datetime
) -> str | None:
    if not instance.vm_power_enabled or control is None:
        return None
    if not matches(control, instance) or control.last_error == "POWER_SCOPE_CHANGED":
        return "BINDING_CHANGED"
    if control.phase == "REVIEW" or control.last_error:
        return "REVIEW"
    if control.enabled and not worker_online(control, now):
        return "WORKER_UNAVAILABLE"
    return None


def asset_activity(
    session: Session, instances: list[WorkspaceInstance], linked: dict[UUID, list[UUID]]
) -> dict[UUID, AssetActivity]:
    if not instances:
        return {}
    now = utcnow()
    ids = [item.id for item in instances]
    pending = {
        task.instance_id: task for task in session.scalars(
            select(ResourceOnboardingOperation).where(
                ResourceOnboardingOperation.instance_id.in_(ids),
                ResourceOnboardingOperation.mode == ResourceOnboardingMode.CREDENTIAL_UPDATE,
                ResourceOnboardingOperation.active_reservation.is_(True),
            )
        )
    }
    environment_ids = {env for links in linked.values() for env in links}
    hospitals = dict(session.execute(
        select(RemoteEnvironment.id, RemoteEnvironment.hospital_id)
        .where(RemoteEnvironment.id.in_(environment_ids))
    ).all())
    evaluations = evaluate_remote_environments(session, environment_ids, now=now)
    available: set[UUID] = set()
    cold: set[UUID] = set()
    reasons: dict[UUID, str] = {}
    for env_id in sorted(evaluations):
        evaluation = evaluations[env_id]
        if evaluation.requestable:
            available.update(evaluation.safe_instance_ids)
            cold.update(evaluation.wakeable_instance_ids)
        failed = next((check.reason_code for check in evaluation.checks if not check.passed), None)
        for member in evaluation.members:
            reason = failed
            if not reason and member.reason_codes:
                reason = member.reason_codes[0]
            if reason:
                reasons.setdefault(member.instance_id, reason)
    controls = {
        control.instance_id: control
        for control in session.scalars(
            select(VmPowerControl).where(VmPowerControl.instance_id.in_(ids))
        )
    }
    active = {}
    for lease, name in session.execute(
        select(WorkspaceLease, User.name)
        .outerjoin(User, User.id == WorkspaceLease.user_id)
        .where(
            WorkspaceLease.workspace_instance_id.in_(ids),
            WorkspaceLease.status.in_(ACTIVE_LEASE_STATUSES),
        )
        .order_by(WorkspaceLease.started_at.desc(), WorkspaceLease.id.desc())
    ):
        active.setdefault(lease.workspace_instance_id, (lease, name))
    last = {
        instance_id: (started, released)
        for instance_id, started, released in session.execute(
            select(
                WorkspaceLease.workspace_instance_id,
                func.max(WorkspaceLease.started_at),
                func.max(WorkspaceLease.released_at),
            )
            .join(WorkspaceInstance, WorkspaceInstance.id == WorkspaceLease.workspace_instance_id)
            .where(
                WorkspaceLease.workspace_instance_id.in_(ids),
                WorkspaceLease.allocated_proxmox_vm_id == WorkspaceInstance.proxmox_vm_id,
            )
            .group_by(WorkspaceLease.workspace_instance_id)
        )
    }
    result = {}
    for instance in instances:
        key = instance.id
        links = linked.get(key, [])
        lease, name = active.get(key, (None, None))
        started, released = last.get(key, (None, None))
        control = controls.get(key)
        issue = _power_issue(instance, control, now)
        managed = bool(control and control.enabled and instance.vm_power_enabled and not issue)
        due = (
            control.idle_due_at
            if managed and control and control.phase == "IDLE" and not lease
            and links == [control.scope_environment_id]
            else None
        )
        editing = pending.get(key)
        unavailable = bool(editing or (links and not lease and key not in available and key not in cold))
        result[key] = AssetActivity(
            observed_at=now,
            hospital_count=len({hospitals[env] for env in links}),
            occupied=lease is not None,
            occupant_name=name,
            expected_release_at=(
                lease.expected_end_at
                if lease and lease.status != WorkspaceLeaseStatus.RELEASING else None
            ),
            last_used_at=lease.started_at if lease else started,
            idle_since=None if lease else released,
            idle_due_at=due,
            wakeable=key in cold and not lease and editing is None,
            unavailable=unavailable,
            unavailable_reason=(
                "RESOURCE_ONBOARDING_IN_PROGRESS" if editing else reasons.get(key) if unavailable else None
            ),
            connection_update_status=editing.status.value if editing else None,
            connection_update_reason=(
                editing.reason_code if editing and editing.reason_code in REASON_CODES else None
            ),
            power_issue=issue,
            power_phase=control.phase if managed and control else None,
        )
    return result


def asset_issue_counts(session: Session) -> dict[str, int]:
    instances = list(session.scalars(select(WorkspaceInstance)))
    linked = linked_environments(session, [instance.id for instance in instances])
    rows = asset_activity(session, instances, linked).values()
    return {
        "unavailable": sum(row.unavailable for row in rows),
        "power": sum(row.power_issue is not None for row in rows),
        "operations": int(session.scalar(
            select(func.count(ResourceOnboardingOperation.id))
            .where(operation_issue_filter())
        ) or 0),
    }
