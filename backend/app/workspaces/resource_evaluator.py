"""Single server-side source of truth for workspace resource readiness.

The evaluator deliberately returns data instead of changing resource state.  It
is used by the administrator API, the environment enable gate, and lease
acquisition so those entry points cannot silently grow different readiness
rules.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Final
from uuid import UUID

from sqlalchemy import or_, select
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

        return tuple(
            item.instance_id
            for item in self.members
            if item.reason_codes and set(item.reason_codes).issubset(PROXMOX_EXTERNAL_REASONS)
        )

    @property
    def candidate_instance_ids(self) -> tuple[UUID, ...]:
        """Return members eligible for lease-side orphan/session inspection."""

        excluded = CONFIGURATION_MEMBER_REASONS | {
            "INSTANCE_NOT_AVAILABLE",
            "INSTANCE_OFFLINE",
            "INSTANCE_ACTIVE_FACTS",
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
        if self.members and all("INSTANCE_OFFLINE" in item.reason_codes for item in self.members):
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

PROXMOX_EXTERNAL_REASONS: Final[frozenset[str]] = frozenset(
    {
        "INSTANCE_PROXMOX_NOT_RUNNING",
        "INSTANCE_PROXMOX_STALE",
        "INSTANCE_PROXMOX_ERROR",
    }
)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _append_reason(reasons: list[str], reason_code: str) -> None:
    if reason_code not in reasons:
        reasons.append(reason_code)


def proxmox_snapshot_reason_codes(
    instance: WorkspaceInstance,
    *,
    now: datetime,
    max_age_seconds: int,
) -> tuple[str, ...]:
    """Return all external-observation reasons that make an instance unsafe."""

    reasons: list[str] = []
    if instance.proxmox_status != ProxmoxStatus.RUNNING:
        _append_reason(reasons, "INSTANCE_PROXMOX_NOT_RUNNING")
    synced_at = instance.proxmox_last_synced_at
    if synced_at is None or synced_at < now - timedelta(seconds=max_age_seconds):
        _append_reason(reasons, "INSTANCE_PROXMOX_STALE")
    if instance.proxmox_last_error_at is not None and (
        synced_at is None or instance.proxmox_last_error_at > synced_at
    ):
        _append_reason(reasons, "INSTANCE_PROXMOX_ERROR")
    return tuple(reasons)


def proxmox_snapshot_is_safe(
    instance: WorkspaceInstance,
    *,
    now: datetime,
    max_age_seconds: int,
) -> bool:
    """Shared fail-closed Proxmox observation predicate."""

    return not proxmox_snapshot_reason_codes(
        instance,
        now=now,
        max_age_seconds=max_age_seconds,
    )


def _active_instance_ids(session: Session, instance_ids: Collection[UUID]) -> set[UUID]:
    """Read all active binding facts in four set-based queries at most."""

    ids = tuple(instance_ids)
    if not ids:
        return set()
    active_ids = set(
        session.scalars(
            select(WorkspaceLeaseSlot.workspace_instance_id).where(
                WorkspaceLeaseSlot.workspace_instance_id.in_(ids)
            )
        ).all()
    )
    active_ids.update(
        session.scalars(
            select(WorkspaceLease.workspace_instance_id)
            .join(RemoteSession, RemoteSession.lease_id == WorkspaceLease.id)
            .where(
                WorkspaceLease.workspace_instance_id.in_(ids),
                RemoteSession.disconnected_at.is_(None),
            )
        ).all()
    )
    active_ids.update(
        session.scalars(
            select(WorkspaceLease.workspace_instance_id)
            .join(GuacamoleLaunchIntent, GuacamoleLaunchIntent.lease_id == WorkspaceLease.id)
            .where(
                WorkspaceLease.workspace_instance_id.in_(ids),
                GuacamoleLaunchIntent.status.in_(
                    (GuacamoleLaunchIntentStatus.PENDING, GuacamoleLaunchIntentStatus.CONNECTED)
                ),
            )
        ).all()
    )
    active_ids.update(
        session.scalars(
            select(WorkspaceLease.workspace_instance_id)
            .join(GuacamoleLaunchClaim, GuacamoleLaunchClaim.lease_id == WorkspaceLease.id)
            .where(
                WorkspaceLease.workspace_instance_id.in_(ids),
                GuacamoleLaunchClaim.state.in_(("COMMITTED", "CONSUMED")),
            )
        ).all()
    )
    return active_ids


def instance_has_active_facts(session: Session, instance_id: UUID) -> bool:
    """Return whether a member has a lease/session/launch fact that blocks rebinding."""

    return instance_id in _active_instance_ids(session, (instance_id,))


def _member_evaluation(
    *,
    environment: RemoteEnvironment,
    pool: WorkspacePool | None,
    instance: WorkspaceInstance,
    now: datetime,
    max_age_seconds: int,
    active_instance_ids: Collection[UUID],
) -> ResourceMemberEvaluation:
    reasons: list[str] = []

    assignment_valid = (
        environment.workspace_policy == WorkspacePolicy.DEDICATED
        and instance.dedicated_environment_id == environment.id
        and instance.pool_id is None
    ) or (
        environment.workspace_policy == WorkspacePolicy.POOL
        and instance.pool_id == environment.workspace_pool_id
        and instance.dedicated_environment_id is None
    )
    if not assignment_valid:
        _append_reason(reasons, "INSTANCE_ASSIGNMENT_INVALID")

    if not instance.proxmox_node or instance.proxmox_vm_id is None:
        _append_reason(reasons, "INSTANCE_PROXMOX_CONFIGURATION_INCOMPLETE")
    if not instance.guacamole_connection_id:
        _append_reason(reasons, "INSTANCE_GUACAMOLE_MAPPING_INCOMPLETE")
    if environment.workspace_policy == WorkspacePolicy.POOL and (
        pool is None
        or not pool.compatibility_key
        or instance.compatibility_key != pool.compatibility_key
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
    reasons.extend(
        proxmox_snapshot_reason_codes(
            instance,
            now=now,
            max_age_seconds=max_age_seconds,
        )
    )
    if instance.id in active_instance_ids:
        _append_reason(reasons, "INSTANCE_ACTIVE_FACTS")

    return ResourceMemberEvaluation(
        instance_id=instance.id,
        safe=not reasons,
        reason_codes=tuple(reasons),
    )


def _evaluate_environment(
    *,
    environment: RemoteEnvironment,
    hospital: Hospital | None,
    pool: WorkspacePool | None,
    instances: Iterable[WorkspaceInstance],
    active_instance_ids: Collection[UUID],
    now: datetime,
    max_age_seconds: int,
) -> RemoteEnvironmentEvaluation:
    checks: list[ResourceCheck] = []
    reasons: list[str] = []

    hospital_ready = (
        hospital is not None and hospital.enabled and hospital.feishu_record_id is not None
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
            environment=environment,
            pool=pool,
            instance=instance,
            now=now,
            max_age_seconds=max_age_seconds,
            active_instance_ids=active_instance_ids,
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
    elif not base_checks_pass or not members:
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

    return RemoteEnvironmentEvaluation(
        environment_id=environment.id,
        computed_state=computed_state,
        requestable=computed_state == ResourceComputedState.READY,
        reason_codes=tuple(reasons),
        checks=tuple(checks),
        members=members,
        safe_instance_ids=safe_instance_ids,
    )


def evaluate_remote_environments(
    session: Session,
    environment_ids: Iterable[UUID],
    *,
    now: datetime | None = None,
    max_age_seconds: int | None = None,
    for_update: bool = False,
) -> dict[UUID, RemoteEnvironmentEvaluation]:
    """Evaluate environments in one bounded set-based read, sharing all rules."""

    ids = tuple(dict.fromkeys(environment_ids))
    if not ids:
        return {}
    statement = select(RemoteEnvironment).where(RemoteEnvironment.id.in_(ids))
    if for_update:
        statement = statement.with_for_update()
    environments = list(session.scalars(statement).all())
    environments_by_id = {environment.id: environment for environment in environments}
    if len(environments_by_id) != len(ids):
        raise AppError("REMOTE_ENVIRONMENT_NOT_FOUND", "Remote environment is not available", 404)

    hospital_ids = tuple({environment.hospital_id for environment in environments})
    hospitals = {
        hospital.id: hospital
        for hospital in session.scalars(select(Hospital).where(Hospital.id.in_(hospital_ids))).all()
    }
    pool_ids = tuple(
        {
            environment.workspace_pool_id
            for environment in environments
            if environment.workspace_pool_id is not None
        }
    )
    pools = (
        {
            pool.id: pool
            for pool in session.scalars(
                select(WorkspacePool).where(WorkspacePool.id.in_(pool_ids))
            ).all()
        }
        if pool_ids
        else {}
    )
    member_filters = [WorkspaceInstance.dedicated_environment_id.in_(ids)]
    if pool_ids:
        member_filters.append(WorkspaceInstance.pool_id.in_(pool_ids))
    instance_query = (
        select(WorkspaceInstance).where(or_(*member_filters)).order_by(WorkspaceInstance.id)
    )
    if for_update:
        instance_query = instance_query.with_for_update()
    instances = list(session.scalars(instance_query).all())
    active_instance_ids = _active_instance_ids(session, [instance.id for instance in instances])
    instances_by_dedicated: dict[UUID, list[WorkspaceInstance]] = {}
    instances_by_pool: dict[UUID, list[WorkspaceInstance]] = {}
    for instance in instances:
        if instance.dedicated_environment_id is not None:
            instances_by_dedicated.setdefault(instance.dedicated_environment_id, []).append(
                instance
            )
        if instance.pool_id is not None:
            instances_by_pool.setdefault(instance.pool_id, []).append(instance)

    current = now or _now()
    freshness = (
        get_settings().proxmox_snapshot_max_age_seconds
        if max_age_seconds is None
        else max_age_seconds
    )

    def environment_members(environment: RemoteEnvironment) -> list[WorkspaceInstance]:
        if environment.workspace_policy == WorkspacePolicy.DEDICATED:
            return instances_by_dedicated.get(environment.id, [])
        if environment.workspace_pool_id is None:
            return []
        return instances_by_pool.get(environment.workspace_pool_id, [])

    return {
        environment.id: _evaluate_environment(
            environment=environment,
            hospital=hospitals.get(environment.hospital_id),
            pool=(
                pools.get(environment.workspace_pool_id)
                if environment.workspace_pool_id is not None
                else None
            ),
            instances=environment_members(environment),
            active_instance_ids=active_instance_ids,
            now=current,
            max_age_seconds=freshness,
        )
        for environment in environments
    }


def evaluate_remote_environment(
    session: Session,
    environment_id: UUID,
    *,
    now: datetime | None = None,
    max_age_seconds: int | None = None,
    for_update: bool = False,
) -> RemoteEnvironmentEvaluation:
    """Evaluate one environment through the same batched rule source."""

    return evaluate_remote_environments(
        session,
        (environment_id,),
        now=now,
        max_age_seconds=max_age_seconds,
        for_update=for_update,
    )[environment_id]


__all__ = [
    "RemoteEnvironmentEvaluation",
    "ResourceCheck",
    "ResourceComputedState",
    "ResourceMemberEvaluation",
    "evaluate_remote_environments",
    "evaluate_remote_environment",
    "instance_has_active_facts",
    "proxmox_snapshot_is_safe",
    "proxmox_snapshot_reason_codes",
]
