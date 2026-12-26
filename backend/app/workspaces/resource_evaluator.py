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

from sqlalchemy import Select, or_, select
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
    RemoteEnvironmentAsset,
    RemoteEnvironmentStatus,
    RemoteSession,
    ResourceOnboardingOperation,
    VmSnapshotOperation,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
    WorkspacePool,
    WorkspaceReuseStatus,
)
from app.workspaces.vm_power import VmPowerControl, power_admission
from app.workspaces.network import AssetNetwork, blocked as network_blocked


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
    observation_state: str = "PENDING_UPDATE"
    last_success_at: datetime | None = None
    last_attempt_at: datetime | None = None
    wakeable: bool = False


@dataclass(frozen=True)
class AvailabilitySummary:
    """Additive, observation-aware capacity summary for UI consumers."""

    schema_version: int
    state: str
    observation_state: str
    reason_codes: tuple[str, ...]
    capacity_confirmed_available: int
    capacity_unknown: int
    capacity_unavailable: int
    capacity_total: int
    capacity_state: str
    last_success_at: datetime | None
    last_attempt_at: datetime | None
    capacity_wakeable: int = 0


@dataclass(frozen=True)
class RemoteEnvironmentEvaluation:
    environment_id: UUID
    computed_state: ResourceComputedState
    requestable: bool
    reason_codes: tuple[str, ...]
    checks: tuple[ResourceCheck, ...]
    members: tuple[ResourceMemberEvaluation, ...]
    safe_instance_ids: tuple[UUID, ...]
    availability_summary: AvailabilitySummary | None = None

    @property
    def primary_reason_code(self) -> str | None:
        return self.reason_codes[0] if self.reason_codes else None

    @property
    def member_instance_ids(self) -> tuple[UUID, ...]:
        return tuple(item.instance_id for item in self.members)

    @property
    def wakeable_instance_ids(self) -> tuple[UUID, ...]:
        return tuple(item.instance_id for item in self.members if item.wakeable)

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
            "INSTANCE_SNAPSHOT_OPERATION",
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
        if any("CATALOG_OPTION_SOURCE_UNAVAILABLE" in item.reason_codes for item in self.members):
            return "CATALOG_OPTION_SOURCE_UNAVAILABLE"

        hard_error = self.hard_error_code
        if hard_error is not None:
            return hard_error
        if self.members and all(
            "INSTANCE_POWER_OPERATION" in item.reason_codes for item in self.members
        ):
            return "WORKSPACE_BUSY"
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
        "CATALOG_OPTION_SOURCE_UNAVAILABLE",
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

SUMMARY_CONFIGURATION_REASONS: Final[frozenset[str]] = frozenset(
    {
        "HOSPITAL_NOT_AVAILABLE",
        "ENVIRONMENT_NOT_ENABLED",
        "WORKSPACE_ASSIGNMENT_INVALID",
        "WORKSPACE_POOL_INVALID",
        "WORKSPACE_POOL_DISABLED",
        "WORKSPACE_POOL_COMPATIBILITY_UNAVAILABLE",
        "WORKSPACE_INCOMPATIBLE",
        *(CONFIGURATION_MEMBER_REASONS - {"INSTANCE_REUSE_NOT_READY"}),
    }
)

SUMMARY_ENVIRONMENT_GATE_REASONS: Final[frozenset[str]] = frozenset(
    {
        "HOSPITAL_NOT_AVAILABLE",
        "ENVIRONMENT_NOT_ENABLED",
        "WORKSPACE_ASSIGNMENT_INVALID",
        "WORKSPACE_POOL_INVALID",
        "WORKSPACE_POOL_DISABLED",
        "WORKSPACE_POOL_COMPATIBILITY_UNAVAILABLE",
        "WORKSPACE_INCOMPATIBLE",
    }
)

SUMMARY_BUSY_REASONS: Final[frozenset[str]] = frozenset(
    {
        "INSTANCE_NOT_AVAILABLE",
        "INSTANCE_OFFLINE",
        "INSTANCE_ACTIVE_FACTS",
        "INSTANCE_REUSE_NOT_READY",
        "INSTANCE_POWER_OPERATION",
        "INSTANCE_SNAPSHOT_OPERATION",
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
    if synced_at is None or synced_at > now or synced_at < now - timedelta(seconds=max_age_seconds):
        _append_reason(reasons, "INSTANCE_PROXMOX_STALE")
    if instance.proxmox_last_error_at is not None and (
        synced_at is None or instance.proxmox_last_error_at > synced_at
    ):
        _append_reason(reasons, "INSTANCE_PROXMOX_ERROR")
    if instance.proxmox_status_reason == "binding_changed":
        _append_reason(reasons, "INSTANCE_PROXMOX_STALE")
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


def _model_has_observation_contract(instance: WorkspaceInstance) -> bool:
    return any(
        hasattr(type(instance), field_name)
        for field_name in (
            "observation_started_at",
            "observation_received_at",
            "observation_result",
        )
    )


def _timestamp_max(*values: datetime | None) -> datetime | None:
    present = [value for value in values if value is not None]
    return max(present) if present else None


def _member_observation_times(
    instance: WorkspaceInstance,
) -> tuple[datetime | None, datetime | None]:
    has_contract = _model_has_observation_contract(instance)
    synced_at = instance.proxmox_last_synced_at
    error_at = instance.proxmox_last_error_at
    last_success_at = synced_at
    last_attempt_at = _timestamp_max(synced_at, error_at)
    if has_contract:
        result = getattr(instance, "observation_result", None)
        received_at = getattr(instance, "observation_received_at", None)
        started_at = getattr(instance, "observation_started_at", None)
        if str(getattr(result, "value", result) or "").upper() == "SUCCESS":
            last_success_at = _timestamp_max(synced_at, received_at)
        else:
            last_success_at = synced_at
        last_attempt_at = _timestamp_max(started_at, received_at, synced_at, error_at)
    return last_success_at, last_attempt_at


def _member_observation_state(
    instance: WorkspaceInstance,
    reasons: Collection[str],
) -> str:
    result = getattr(instance, "observation_result", None)
    result_value = str(getattr(result, "value", result) or "").upper()
    if result_value == "FAILURE":
        return "CHECK_FAILED"
    if instance.proxmox_status_reason == "binding_changed":
        return "PENDING_UPDATE"
    error_at = instance.proxmox_last_error_at
    synced_at = instance.proxmox_last_synced_at
    # A provider/transport failure leaves the previous status in place; an
    # effective PVE ERROR status is a valid observation and belongs in
    # NOT_RUNNING instead.
    if (
        error_at is not None
        and (synced_at is None or error_at > synced_at)
        and instance.proxmox_status != ProxmoxStatus.ERROR
    ):
        return "CHECK_FAILED"
    if instance.proxmox_last_synced_at is None or "INSTANCE_PROXMOX_STALE" in reasons:
        return "PENDING_UPDATE"
    if instance.proxmox_status == ProxmoxStatus.RUNNING:
        return "FRESH_RUNNING"
    return "NOT_RUNNING"


def _summary_member_box(member: ResourceMemberEvaluation) -> str:
    if member.wakeable:
        return "wakeable"
    if set(member.reason_codes).intersection(SUMMARY_CONFIGURATION_REASONS | SUMMARY_BUSY_REASONS):
        return "unavailable"
    if member.observation_state in {"CHECK_FAILED", "PENDING_UPDATE"}:
        return "unknown"
    if member.observation_state == "FRESH_RUNNING":
        return "confirmed"
    return "unavailable"


def _capacity_state(*, total: int, unknown: int) -> str:
    if unknown == 0 or total == 0:
        return "EXACT"
    if unknown == total:
        return "UNKNOWN"
    return "PARTIAL"


def _availability_summary(
    *,
    environment: RemoteEnvironment,
    reasons: Collection[str],
    members: tuple[ResourceMemberEvaluation, ...],
) -> AvailabilitySummary:
    reason_tuple = tuple(reasons)
    environment_gate_failed = environment.status in {
        RemoteEnvironmentStatus.DISABLED,
        RemoteEnvironmentStatus.MAINTENANCE,
    } or bool(set(reason_tuple).intersection(SUMMARY_ENVIRONMENT_GATE_REASONS)) or (
        environment.asset_list_enabled and environment.status != RemoteEnvironmentStatus.ENABLED
    )
    boxes = (
        ["unavailable"] * len(members)
        if environment_gate_failed
        else [_summary_member_box(member) for member in members]
    )
    confirmed = boxes.count("confirmed")
    wakeable = boxes.count("wakeable")
    unknown = boxes.count("unknown")
    unavailable = boxes.count("unavailable")
    total = len(boxes)
    observation_states = {member.observation_state for member in members}
    observation_state = (
        "PENDING_UPDATE"
        if not observation_states
        else (next(iter(observation_states)) if len(observation_states) == 1 else "MIXED")
    )
    if environment.status == RemoteEnvironmentStatus.DISABLED or (
        "HOSPITAL_NOT_AVAILABLE" in reason_tuple
    ):
        state = "DISABLED"
    elif environment.status == RemoteEnvironmentStatus.MAINTENANCE:
        state = "BUSY_OR_BLOCKED"
    elif not members or environment_gate_failed:
        state = "CONFIGURATION_ERROR"
    elif confirmed:
        state = "AVAILABLE"
    elif wakeable:
        state = "WAKEABLE"
    elif unknown:
        state = (
            "CHECK_FAILED"
            if any(
                box == "unknown" and member.observation_state == "CHECK_FAILED"
                for member, box in zip(members, boxes, strict=True)
            )
            else "PENDING_UPDATE"
        )
    # Only when no confirmed or unknown member remains may a member-level
    # blocker determine the pool's state. Reasons remain available separately.
    elif set(reason_tuple).intersection(SUMMARY_CONFIGURATION_REASONS):
        state = "CONFIGURATION_ERROR"
    elif set(reason_tuple).intersection(SUMMARY_BUSY_REASONS):
        state = "BUSY_OR_BLOCKED"
    else:
        state = "NOT_RUNNING"
    return AvailabilitySummary(
        schema_version=1,
        state=state,
        observation_state=observation_state,
        reason_codes=reason_tuple,
        capacity_confirmed_available=confirmed,
        capacity_wakeable=wakeable,
        capacity_unknown=unknown,
        capacity_unavailable=unavailable,
        capacity_total=total,
        capacity_state=_capacity_state(total=total, unknown=unknown),
        last_success_at=_timestamp_max(*(member.last_success_at for member in members)),
        last_attempt_at=_timestamp_max(*(member.last_attempt_at for member in members)),
    )


def _active_instance_ids(
    session: Session,
    instance_ids: Collection[UUID],
    *,
    for_update: bool = False,
    environment_id: UUID | None = None,
) -> set[UUID]:
    """Read binding facts in batches and include unlinked active leases on locked reads."""

    ids = tuple(instance_ids)
    if not ids:
        return set()

    def read(query: Select[tuple[UUID]]) -> set[UUID]:
        if environment_id is not None:
            query = query.where(WorkspaceLease.remote_environment_id == environment_id)
        if for_update:
            # Configuration changes take the common maintenance fence before
            # assignment locks. A current read here avoids an older snapshot
            # created by the request's initial authentication queries.
            query = query.with_for_update(read=True)
        return set(session.scalars(query).all())

    slots = select(WorkspaceLeaseSlot.workspace_instance_id).where(
        WorkspaceLeaseSlot.workspace_instance_id.in_(ids)
    )
    if environment_id is not None:
        slots = slots.join(WorkspaceLease, WorkspaceLease.id == WorkspaceLeaseSlot.lease_id)
    active_ids = read(slots)
    active_ids.update(
        read(
            select(WorkspaceLease.workspace_instance_id)
            .join(RemoteSession, RemoteSession.lease_id == WorkspaceLease.id)
            .where(
                WorkspaceLease.workspace_instance_id.in_(ids),
                RemoteSession.disconnected_at.is_(None),
            )
        )
    )
    active_ids.update(
        read(
            select(WorkspaceLease.workspace_instance_id)
            .join(GuacamoleLaunchIntent, GuacamoleLaunchIntent.lease_id == WorkspaceLease.id)
            .where(
                WorkspaceLease.workspace_instance_id.in_(ids),
                GuacamoleLaunchIntent.status.in_(
                    (GuacamoleLaunchIntentStatus.PENDING, GuacamoleLaunchIntentStatus.CONNECTED)
                ),
            )
        )
    )
    active_ids.update(
        read(
            select(WorkspaceLease.workspace_instance_id)
            .join(GuacamoleLaunchClaim, GuacamoleLaunchClaim.lease_id == WorkspaceLease.id)
            .where(
                WorkspaceLease.workspace_instance_id.in_(ids),
                GuacamoleLaunchClaim.state.in_(("COMMITTED", "CONSUMED")),
            )
        )
    )
    if for_update:
        active_ids.update(
            read(
                select(WorkspaceLease.workspace_instance_id).where(
                    WorkspaceLease.workspace_instance_id.in_(ids),
                    WorkspaceLease.status.not_in(
                        (
                            WorkspaceLeaseStatus.RELEASED,
                            WorkspaceLeaseStatus.EXPIRED,
                            WorkspaceLeaseStatus.FORCE_RELEASED,
                        )
                    ),
                )
            )
        )
    return active_ids


def instance_has_active_facts(
    session: Session,
    instance_id: UUID,
    *,
    for_update: bool = False,
    environment_id: UUID | None = None,
) -> bool:
    """Return whether a member has a lease/session/launch fact that blocks rebinding."""

    return instance_id in _active_instance_ids(
        session, (instance_id,), for_update=for_update, environment_id=environment_id
    )


def _member_evaluation(
    *,
    environment: RemoteEnvironment,
    pool: WorkspacePool | None,
    instance: WorkspaceInstance,
    now: datetime,
    max_age_seconds: int,
    active_instance_ids: Collection[UUID],
    power: str = "WARM",
    snapshot_reserved: bool = False,
) -> ResourceMemberEvaluation:
    reasons: list[str] = []

    # The caller builds this member list from the authoritative association
    # for modern environments. Physical ownership remains a legacy fact.
    assignment_valid = environment.asset_list_enabled or (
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
    from app.workspaces.registration import admission_reason

    if source_reason := admission_reason(instance, environment=environment):
        _append_reason(reasons, source_reason)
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
    external_reasons = proxmox_snapshot_reason_codes(
        instance,
        now=now,
        max_age_seconds=max_age_seconds,
    )
    if instance.id in active_instance_ids:
        _append_reason(reasons, "INSTANCE_ACTIVE_FACTS")
    if snapshot_reserved:
        _append_reason(reasons, "INSTANCE_SNAPSHOT_OPERATION")
    wakeable = (
        power == "COLD" and not reasons and ("INSTANCE_PROXMOX_ERROR" not in external_reasons)
    )
    reasons.extend(external_reasons)
    if power != "WARM":
        _append_reason(reasons, "INSTANCE_POWER_OPERATION")

    observation_state = _member_observation_state(instance, reasons)
    last_success_at, last_attempt_at = _member_observation_times(instance)
    return ResourceMemberEvaluation(
        instance_id=instance.id,
        safe=not reasons,
        reason_codes=tuple(reasons),
        observation_state=observation_state,
        last_success_at=last_success_at,
        last_attempt_at=last_attempt_at,
        wakeable=wakeable,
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
    controls: dict[UUID, VmPowerControl],
    snapshot_assets: set[UUID],
    wake_request_id: UUID | None,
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
            snapshot_reserved=instance.id in snapshot_assets,
            power=(
                "BLOCKED"
                if instance.id in controls
                and controls[instance.id].enabled
                and controls[instance.id].phase not in {"ONLINE", "IDLE"}
                and controls[instance.id].scope_environment_id != environment.id
                else power_admission(controls.get(instance.id), instance, wake_request_id)
            ),
        )
        for instance in instances
    )
    safe_instance_ids = tuple(item.instance_id for item in members if item.safe)
    for member in members:
        for reason in member.reason_codes:
            _append_reason(reasons, reason)
    has_capacity = bool(safe_instance_ids) or any(member.wakeable for member in members)
    if not has_capacity:
        _append_reason(reasons, "ENVIRONMENT_NO_SAFE_MEMBER")

    base_checks_pass = all(check.passed for check in checks)
    if environment.status != RemoteEnvironmentStatus.ENABLED:
        computed_state = ResourceComputedState.DISABLED
    elif not base_checks_pass or not members:
        computed_state = ResourceComputedState.CONFIGURATION_ERROR
    elif has_capacity:
        computed_state = ResourceComputedState.READY
    elif all(
        any(reason in CONFIGURATION_MEMBER_REASONS for reason in member.reason_codes)
        for member in members
    ):
        computed_state = ResourceComputedState.CONFIGURATION_ERROR
    else:
        computed_state = ResourceComputedState.UNAVAILABLE

    member_tuple = tuple(members)
    return RemoteEnvironmentEvaluation(
        environment_id=environment.id,
        computed_state=computed_state,
        requestable=computed_state == ResourceComputedState.READY,
        reason_codes=tuple(reasons),
        checks=tuple(checks),
        members=member_tuple,
        safe_instance_ids=safe_instance_ids,
        availability_summary=_availability_summary(
            environment=environment,
            reasons=reasons,
            members=member_tuple,
        ),
    )


def evaluate_remote_environments(
    session: Session,
    environment_ids: Iterable[UUID],
    *,
    now: datetime | None = None,
    max_age_seconds: int | None = None,
    for_update: bool = False,
    wake_request_id: UUID | None = None,
) -> dict[UUID, RemoteEnvironmentEvaluation]:
    """Evaluate environments in one bounded set-based read, sharing all rules."""

    ids = tuple(dict.fromkeys(environment_ids))
    if not ids:
        return {}
    statement = select(RemoteEnvironment).where(RemoteEnvironment.id.in_(ids))
    if for_update:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    environments = list(session.scalars(statement).all())
    environments_by_id = {environment.id: environment for environment in environments}
    if len(environments_by_id) != len(ids):
        raise AppError("REMOTE_ENVIRONMENT_NOT_FOUND", "Remote environment is not available", 404)

    hospital_ids = tuple({environment.hospital_id for environment in environments})
    hospital_query = select(Hospital).where(Hospital.id.in_(hospital_ids))
    if for_update:
        hospital_query = hospital_query.with_for_update(read=True).execution_options(
            populate_existing=True
        )
    hospitals = {hospital.id: hospital for hospital in session.scalars(hospital_query)}
    pool_ids = tuple(
        {
            environment.workspace_pool_id
            for environment in environments
            if environment.workspace_pool_id is not None
        }
    )
    pools = {}
    if pool_ids:
        pool_query = select(WorkspacePool).where(WorkspacePool.id.in_(pool_ids))
        if for_update:
            pool_query = pool_query.with_for_update(read=True).execution_options(
                populate_existing=True
            )
        pools = {pool.id: pool for pool in session.scalars(pool_query)}
    modern_ids = tuple(item.id for item in environments if item.asset_list_enabled)
    legacy_ids = tuple(item.id for item in environments if not item.asset_list_enabled)
    membership_rows = []
    if modern_ids:
        membership_query = (
            select(
                RemoteEnvironmentAsset.remote_environment_id,
                RemoteEnvironmentAsset.workspace_instance_id,
            )
            .where(RemoteEnvironmentAsset.remote_environment_id.in_(modern_ids))
            .order_by(
                RemoteEnvironmentAsset.remote_environment_id,
                RemoteEnvironmentAsset.workspace_instance_id,
            )
        )
        if for_update:
            membership_query = membership_query.with_for_update(read=True)
        membership_rows = list(session.execute(membership_query))

    member_filters = [WorkspaceInstance.dedicated_environment_id.in_(legacy_ids)]
    if pool_ids:
        member_filters.append(WorkspaceInstance.pool_id.in_(pool_ids))
    if membership_rows:
        member_filters.append(
            WorkspaceInstance.id.in_(tuple({instance_id for _, instance_id in membership_rows}))
        )
    instance_query = (
        select(
            WorkspaceInstance,
            VmPowerControl,
            VmSnapshotOperation.id,
            ResourceOnboardingOperation.instance_id,
            AssetNetwork,
        )
        .outerjoin(AssetNetwork, AssetNetwork.instance_id == WorkspaceInstance.id)
        .outerjoin(
            VmSnapshotOperation, VmSnapshotOperation.active_instance_id == WorkspaceInstance.id
        )
        .outerjoin(VmPowerControl, VmPowerControl.instance_id == WorkspaceInstance.id)
        .outerjoin(
            ResourceOnboardingOperation,
            (ResourceOnboardingOperation.instance_id == WorkspaceInstance.id)
            & ResourceOnboardingOperation.active_reservation.is_(True),
        )
        .where(or_(*member_filters))
        .order_by(WorkspaceInstance.id)
    )
    if for_update:
        instance_query = instance_query.with_for_update().execution_options(populate_existing=True)
    rows = session.execute(instance_query).all()
    instances = [instance for instance, _, _, _, _ in rows]
    instances_by_id = {instance.id: instance for instance in instances}
    controls = {instance.id: control for instance, control, _, _, _ in rows if control is not None}
    active_instance_ids = _active_instance_ids(session, instances_by_id, for_update=for_update)
    active_instance_ids.update(reserved for _, _, _, reserved, _ in rows if reserved is not None)
    active_instance_ids.update(
        asset.id for asset, _, _, _, net in rows
        if network_blocked(net, asset, wake_request_id, now or _now())
    )
    snapshot_assets = {instance.id for instance, _, op_id, _, _ in rows if op_id is not None}
    modern_members: dict[UUID, list[WorkspaceInstance]] = {}
    for environment_id, instance_id in membership_rows:
        if instance := instances_by_id.get(instance_id):
            modern_members.setdefault(environment_id, []).append(instance)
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
        if environment.asset_list_enabled:
            return modern_members.get(environment.id, [])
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
            controls=controls,
            snapshot_assets=snapshot_assets,
            wake_request_id=wake_request_id,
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
    wake_request_id: UUID | None = None,
) -> RemoteEnvironmentEvaluation:
    """Evaluate one environment through the same batched rule source."""

    return evaluate_remote_environments(
        session,
        (environment_id,),
        now=now,
        max_age_seconds=max_age_seconds,
        for_update=for_update,
        wake_request_id=wake_request_id,
    )[environment_id]


__all__ = [
    "RemoteEnvironmentEvaluation",
    "AvailabilitySummary",
    "ResourceCheck",
    "ResourceComputedState",
    "ResourceMemberEvaluation",
    "evaluate_remote_environments",
    "evaluate_remote_environment",
    "instance_has_active_facts",
    "proxmox_snapshot_is_safe",
    "proxmox_snapshot_reason_codes",
]
