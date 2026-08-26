"""Single server-side source of truth for workspace resource readiness.

The evaluator deliberately returns data instead of changing resource state.  It
is used by the administrator API, the environment enable gate, and lease
acquisition so those entry points cannot silently grow different readiness
rules.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Final
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.errors import AppError
from app.core.config import get_settings
from app.db.models import (
    GuacamoleLaunchClaim,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    Hospital,
    ProxmoxStatus,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    RemoteSession,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseSlot,
    WorkspacePolicy,
    WorkspacePool,
    WorkspaceReuseStatus,
)


class ResourceComputedState(str, Enum):
    READY = "READY"
    UNAVAILABLE = "UNAVAILABLE"
    CONFIGURATION_ERROR = "CONFIGURATION_ERROR"
    DISABLED = "DISABLED"


@dataclass(frozen=True)
class ResourceCheck:
    key: str
    passed: bool
    reason_code: str | None = None


@dataclass(frozen=True)
class ResourceMemberEvaluation:
    instance_id: UUID
    safe: bool
    reason_codes: tuple[str, ...]


@dataclass(frozen=True)
class RemoteEnvironmentEvaluation:
    environment_id: UUID
    computed_state: ResourceComputedState
    requestable: bool
    reason_codes: tuple[str, ...]
    checks: tuple[ResourceCheck, ...]
    members: tuple[ResourceMemberEvaluation, ...]
    safe_instance_ids: tuple[UUID, ...]

    @property
    def primary_reason_code(self) -> str | None:
        return self.reason_codes[0] if self.reason_codes else None

    @property
    def member_instance_ids(self) -> tuple[UUID, ...]:
        return tuple(item.instance_id for item in self.members)

    @property
    def refreshable_instance_ids(self) -> tuple[UUID, ...]:
        """Return members whose only blockers are external Proxmox observations."""

        refresh_reasons = {
            "INSTANCE_PROXMOX_NOT_RUNNING",
            "INSTANCE_PROXMOX_STALE",
            "INSTANCE_PROXMOX_ERROR",
        }
        return tuple(
            item.instance_id
            for item in self.members
            if item.reason_codes and set(item.reason_codes).issubset(refresh_reasons)
        )

    @property
    def candidate_instance_ids(self) -> tuple[UUID, ...]:
        """Return members eligible for lease-side orphan/session inspection."""

        excluded = CONFIGURATION_MEMBER_REASONS | {
            "INSTANCE_NOT_AVAILABLE",
            "INSTANCE_OFFLINE",
        }
        return tuple(
            item.instance_id
            for item in self.members
            if not set(item.reason_codes).intersection(excluded)
        )

    @property
    def hard_error_code(self) -> str | None:
        """Return an acquisition error for environment-level blockers only."""

        if (
            "HOSPITAL_NOT_AVAILABLE" in self.reason_codes
            or "ENVIRONMENT_NOT_ENABLED" in self.reason_codes
        ):
            return "REMOTE_ENVIRONMENT_NOT_FOUND"
        if "WORKSPACE_ASSIGNMENT_INVALID" in self.reason_codes:
            return "WORKSPACE_POOL_INVALID"
        if "WORKSPACE_POOL_DISABLED" in self.reason_codes:
            return "WORKSPACE_POOL_INVALID"
        if "WORKSPACE_POOL_COMPATIBILITY_UNAVAILABLE" in self.reason_codes:
            return "WORKSPACE_COMPATIBILITY_UNAVAILABLE"
        return None

    @property
    def acquisition_error_code(self) -> str:
        """Return the stable fail-closed error for a non-requestable environment."""

        hard_error = self.hard_error_code
        if hard_error is not None:
            return hard_error
        if any(
            reason in self.reason_codes
            for reason in (
                "INSTANCE_PROXMOX_NOT_RUNNING",
                "INSTANCE_PROXMOX_STALE",
                "INSTANCE_PROXMOX_ERROR",
            )
        ):
            return "VM_EXTERNAL_STATUS_UNSAFE"
        if not self.members or all(
            any(reason in CONFIGURATION_MEMBER_REASONS for reason in item.reason_codes)
            for item in self.members
        ):
            return "WORKSPACE_INCOMPATIBLE"
        if self.members and all(
            "INSTANCE_OFFLINE" in item.reason_codes for item in self.members
        ):
            return "VM_OFFLINE"
        if self.members and all(
            "INSTANCE_NOT_AVAILABLE" in item.reason_codes for item in self.members
        ):
            return "WORKSPACE_BUSY"
        return "WORKSPACE_BUSY"


CONFIGURATION_MEMBER_REASONS: Final[frozenset[str]] = frozenset(
    {
        "INSTANCE_ASSIGNMENT_INVALID",
        "INSTANCE_PROXMOX_CONFIGURATION_INCOMPLETE",
        "INSTANCE_GUACAMOLE_MAPPING_INCOMPLETE",
        "INSTANCE_COMPATIBILITY_MISMATCH",
        "INSTANCE_REUSE_NOT_READY",
    }
)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _append_reason(reasons: list[str], reason_code: str) -> None:
    if reason_code not in reasons:
        reasons.append(reason_code)


def instance_has_active_facts(session: Session, instance_id: UUID) -> bool:
    """Return whether a member has a lease/session/launch fact that blocks rebinding."""

    if session.scalar(
        select(WorkspaceLeaseSlot.workspace_instance_id).where(
            WorkspaceLeaseSlot.workspace_instance_id == instance_id
        )
    ) is not None:
        return True
    if session.scalar(
        select(RemoteSession.id)
        .join(WorkspaceLease, WorkspaceLease.id == RemoteSession.lease_id)
        .where(
            WorkspaceLease.workspace_instance_id == instance_id,
            RemoteSession.disconnected_at.is_(None),
        )
    ) is not None:
        return True
    if session.scalar(
        select(GuacamoleLaunchIntent.id)
        .join(WorkspaceLease, WorkspaceLease.id == GuacamoleLaunchIntent.lease_id)
        .where(
            WorkspaceLease.workspace_instance_id == instance_id,
            GuacamoleLaunchIntent.status.in_(
                (GuacamoleLaunchIntentStatus.PENDING, GuacamoleLaunchIntentStatus.CONNECTED)
            ),
        )
    ) is not None:
        return True
    return session.scalar(
        select(GuacamoleLaunchClaim.id)
        .join(WorkspaceLease, WorkspaceLease.id == GuacamoleLaunchClaim.lease_id)
        .where(
            WorkspaceLease.workspace_instance_id == instance_id,
            GuacamoleLaunchClaim.state.in_(("COMMITTED", "CONSUMED")),
        )
    ) is not None


def _member_evaluation(
    session: Session,
    *,
    environment: RemoteEnvironment,
    pool: WorkspacePool | None,
    instance: WorkspaceInstance,
    now: datetime,
    max_age_seconds: int,
) -> ResourceMemberEvaluation:
    reasons: list[str] = []

    assignment_valid = (
        (
            environment.workspace_policy == WorkspacePolicy.DEDICATED
            and instance.dedicated_environment_id == environment.id
            and instance.pool_id is None
        )
        or (
            environment.workspace_policy == WorkspacePolicy.POOL
            and instance.pool_id == environment.workspace_pool_id
            and instance.dedicated_environment_id is None
        )
    )
    if not assignment_valid:
        _append_reason(reasons, "INSTANCE_ASSIGNMENT_INVALID")

    if not instance.proxmox_node or instance.proxmox_vm_id is None:
        _append_reason(reasons, "INSTANCE_PROXMOX_CONFIGURATION_INCOMPLETE")
    if not instance.guacamole_connection_id:
        _append_reason(reasons, "INSTANCE_GUACAMOLE_MAPPING_INCOMPLETE")
    if (
        environment.workspace_policy == WorkspacePolicy.POOL
        and (
            pool is None
            or not pool.compatibility_key
            or instance.compatibility_key != pool.compatibility_key
        )
    ):
        _append_reason(reasons, "INSTANCE_COMPATIBILITY_MISMATCH")
    if instance.status != WorkspaceInstanceStatus.AVAILABLE:
        _append_reason(
            reasons,
            "INSTANCE_OFFLINE"
            if instance.status == WorkspaceInstanceStatus.OFFLINE
            else "INSTANCE_NOT_AVAILABLE",
        )
    if instance.reuse_status != WorkspaceReuseStatus.READY:
        _append_reason(reasons, "INSTANCE_REUSE_NOT_READY")
    if instance.proxmox_status != ProxmoxStatus.RUNNING:
        _append_reason(reasons, "INSTANCE_PROXMOX_NOT_RUNNING")
    synced_at = instance.proxmox_last_synced_at
    if synced_at is None or synced_at < now - timedelta(seconds=max_age_seconds):
        _append_reason(reasons, "INSTANCE_PROXMOX_STALE")
    if instance.proxmox_last_error_at is not None and (
        synced_at is None or instance.proxmox_last_error_at > synced_at
    ):
        _append_reason(reasons, "INSTANCE_PROXMOX_ERROR")
    if instance_has_active_facts(session, instance.id):
        _append_reason(reasons, "INSTANCE_ACTIVE_FACTS")

    return ResourceMemberEvaluation(
        instance_id=instance.id,
        safe=not reasons,
        reason_codes=tuple(reasons),
    )


def evaluate_remote_environment(
    session: Session,
    environment_id: UUID,
    *,
    now: datetime | None = None,
    max_age_seconds: int | None = None,
    for_update: bool = False,
) -> RemoteEnvironmentEvaluation:
    """Evaluate one environment and its members using the frozen FE-012 rules."""

    statement = select(RemoteEnvironment).where(RemoteEnvironment.id == environment_id)
    if for_update:
        statement = statement.with_for_update()
    environment = session.scalar(statement)
    if environment is None:
        raise AppError("REMOTE_ENVIRONMENT_NOT_FOUND", "Remote environment is not available", 404)

    hospital = session.get(Hospital, environment.hospital_id)
    pool = (
        session.get(WorkspacePool, environment.workspace_pool_id)
        if environment.workspace_pool_id is not None
        else None
    )
    instance_query = select(WorkspaceInstance).order_by(WorkspaceInstance.id)
    if environment.workspace_policy == WorkspacePolicy.DEDICATED:
        instance_query = instance_query.where(
            WorkspaceInstance.dedicated_environment_id == environment.id
        )
    else:
        instance_query = instance_query.where(
            WorkspaceInstance.pool_id == environment.workspace_pool_id
        )
    if for_update:
        instance_query = instance_query.with_for_update()
    instances = list(session.scalars(instance_query).all())

    current = now or _now()
    freshness = (
        get_settings().proxmox_snapshot_max_age_seconds
        if max_age_seconds is None
        else max_age_seconds
    )
    checks: list[ResourceCheck] = []
    reasons: list[str] = []

    hospital_ready = (
        hospital is not None
        and hospital.enabled
        and hospital.feishu_record_id is not None
    )
    checks.append(
        ResourceCheck(
            key="HOSPITAL_SOURCE",
            passed=hospital_ready,
            reason_code=None if hospital_ready else "HOSPITAL_NOT_AVAILABLE",
        )
    )
    if not hospital_ready:
        _append_reason(reasons, "HOSPITAL_NOT_AVAILABLE")

    environment_enabled = environment.status == RemoteEnvironmentStatus.ENABLED
    checks.append(
        ResourceCheck(
            key="ENVIRONMENT_ENABLED",
            passed=environment_enabled,
            reason_code=None if environment_enabled else "ENVIRONMENT_NOT_ENABLED",
        )
    )
    if not environment_enabled:
        _append_reason(reasons, "ENVIRONMENT_NOT_ENABLED")

    assignment_valid = (
        environment.workspace_policy == WorkspacePolicy.DEDICATED
        and environment.workspace_pool_id is None
    ) or (
        environment.workspace_policy == WorkspacePolicy.POOL
        and environment.workspace_pool_id is not None
        and pool is not None
    )
    checks.append(
        ResourceCheck(
            key="WORKSPACE_POLICY_BINDING",
            passed=assignment_valid,
            reason_code=None if assignment_valid else "WORKSPACE_ASSIGNMENT_INVALID",
        )
    )
    if not assignment_valid:
        _append_reason(reasons, "WORKSPACE_ASSIGNMENT_INVALID")

    if environment.workspace_policy == WorkspacePolicy.POOL:
        pool_enabled = pool is not None and pool.enabled
        checks.append(
            ResourceCheck(
                key="POOL_ENABLED",
                passed=pool_enabled,
                reason_code=None if pool_enabled else "WORKSPACE_POOL_DISABLED",
            )
        )
        if not pool_enabled:
            _append_reason(reasons, "WORKSPACE_POOL_DISABLED")
        pool_compatible = pool is not None and bool(pool.compatibility_key)
        checks.append(
            ResourceCheck(
                key="POOL_COMPATIBILITY",
                passed=pool_compatible,
                reason_code=(
                    None if pool_compatible else "WORKSPACE_POOL_COMPATIBILITY_UNAVAILABLE"
                ),
            )
        )
        if not pool_compatible:
            _append_reason(reasons, "WORKSPACE_POOL_COMPATIBILITY_UNAVAILABLE")

    members = tuple(
        _member_evaluation(
            session,
            environment=environment,
            pool=pool,
            instance=instance,
            now=current,
            max_age_seconds=freshness,
        )
        for instance in instances
    )
    safe_instance_ids = tuple(item.instance_id for item in members if item.safe)
    for member in members:
        for reason in member.reason_codes:
            _append_reason(reasons, reason)
    if not safe_instance_ids:
        _append_reason(reasons, "ENVIRONMENT_NO_SAFE_MEMBER")

    base_checks_pass = all(check.passed for check in checks)
    if environment.status != RemoteEnvironmentStatus.ENABLED:
        computed_state = ResourceComputedState.DISABLED
    elif not base_checks_pass or not instances:
        computed_state = ResourceComputedState.CONFIGURATION_ERROR
    elif safe_instance_ids:
        computed_state = ResourceComputedState.READY
    elif all(
        any(reason in CONFIGURATION_MEMBER_REASONS for reason in member.reason_codes)
        for member in members
    ):
        computed_state = ResourceComputedState.CONFIGURATION_ERROR
    else:
        computed_state = ResourceComputedState.UNAVAILABLE

    requestable = computed_state == ResourceComputedState.READY
    return RemoteEnvironmentEvaluation(
        environment_id=environment.id,
        computed_state=computed_state,
        requestable=requestable,
        reason_codes=tuple(reasons),
        checks=tuple(checks),
        members=members,
        safe_instance_ids=safe_instance_ids,
    )


__all__ = [
    "RemoteEnvironmentEvaluation",
    "ResourceCheck",
    "ResourceComputedState",
    "ResourceMemberEvaluation",
    "evaluate_remote_environment",
    "instance_has_active_facts",
]
