"""Bounded, opt-in cache observation worker (FE-012-20).

This process owns no lease transition or cleanup capability. All network I/O
follows a committed claim; recovery settles durable pending work before retry.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import logging
import multiprocessing
import os
import signal
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from sqlalchemy import DateTime, and_, bindparam, case, exists, func, or_, select, text
from sqlalchemy.orm import Session

from app.db.models import (
    AuditLog,
    FileTransferRecord,
    GuacamoleLaunchClaim,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    GuacamoleRevokeOutbox,
    Hospital,
    RemoteEnvironment,
    RemoteEnvironmentAsset,
    RemoteEnvironmentStatus,
    RemoteSession,
    TransferStatus,
    User,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
    WorkspacePool,
    WorkspaceReuseStatus,
    utcnow,
)
from app.proxmox.runtime_status import (
    RuntimeObservation,
    build_report,
    observe_transactions,
    write_report,
)
from app.workspaces.asset_membership import modern_environment_ids

if TYPE_CHECKING:
    from app.db.models import ProxmoxRefreshControl


SETTLE_ONLY_CLAIM_LEASE_SECONDS = 30


def _fraction(instance_id: UUID, salt: str) -> float:
    digest = hashlib.sha256(f"{instance_id}:{salt}".encode()).digest()
    return int.from_bytes(digest[:8], "big") / (2**64 - 1)


def success_due(
    instance_id: UUID,
    started_at: datetime,
    *,
    target: int = 300,
    ttl: int = 900,
    lead: int = 120,
    jitter: int = 30,
) -> datetime:
    return started_at + timedelta(
        seconds=min(target - jitter * _fraction(instance_id, "success"), ttl - lead)
    )


def initial_due(instance_id: UUID, now: datetime, *, jitter: int = 30) -> datetime:
    return now + timedelta(seconds=jitter * _fraction(instance_id, "initial"))


def failure_delay(
    instance_id: UUID,
    failure_count: int,
    reason: str,
    *,
    base: int = 30,
    maximum: int = 300,
    jitter_ratio: float = 0.2,
) -> float:
    if reason.lower() not in {"timeout", "abandoned", "provider_unavailable"}:
        return float(maximum)
    backoff = base * 2 ** min(max(failure_count - 1, 0), 4)
    return float(
        min(
            maximum,
            backoff * (1 + jitter_ratio * _fraction(instance_id, f"failure:{failure_count}")),
        )
    )


def database_now(session: Session) -> datetime:
    if session.get_bind().dialect.name == "mysql":
        value = session.execute(text("SELECT UTC_TIMESTAMP(6)")).scalar_one()
        if not isinstance(value, datetime):
            raise RuntimeError("DATABASE_CLOCK_INVALID")
        return value
    # Only deterministic/unit fixtures use this fallback. The runtime refuses
    # non-MySQL engines, and live tests independently require MySQL 8.4.
    return utcnow()


def lock_resource(session: Session, instance_id: UUID) -> WorkspaceInstance | None:
    """Control (caller) -> environment -> pool -> instance, never network."""
    hint = session.get(WorkspaceInstance, instance_id)
    if hint is None:
        return None
    assignment = (hint.pool_id, hint.dedicated_environment_id)
    linked_ids = modern_environment_ids(session, instance_id)
    environment_filters = [RemoteEnvironment.id.in_(linked_ids)]
    if hint.pool_id is not None:
        environment_filters.append(RemoteEnvironment.workspace_pool_id == hint.pool_id)
    elif hint.dedicated_environment_id is not None:
        environment_filters.append(RemoteEnvironment.id == hint.dedicated_environment_id)
    list(
        session.scalars(
            select(RemoteEnvironment)
            .where(or_(*environment_filters))
            .order_by(RemoteEnvironment.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    if hint.pool_id is not None:
        session.scalar(
            select(WorkspacePool).where(WorkspacePool.id == hint.pool_id).with_for_update()
        )
    instance = session.scalar(
        select(WorkspaceInstance)
        .where(WorkspaceInstance.id == instance_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        instance is None
        or assignment != (instance.pool_id, instance.dedicated_environment_id)
        or linked_ids != modern_environment_ids(session, instance_id, for_update=True)
    ):
        return None
    return instance


def _activity_integrity_reason(
    session: Session, instance: WorkspaceInstance, lease_ids: Any
) -> str | None:
    """Reject unknown states and broken lease references before any PVE call."""

    known_lease_states = tuple(status.value for status in WorkspaceLeaseStatus)
    if (
        session.scalar(
            select(WorkspaceLease.id)
            .where(
                WorkspaceLease.workspace_instance_id == instance.id,
                or_(
                    WorkspaceLease.status.is_(None),
                    WorkspaceLease.status.not_in(known_lease_states),
                ),
            )
            .limit(1)
        )
        is not None
    ):
        return "UNKNOWN_ACTIVITY_STATE"

    known_intent_states = tuple(status.value for status in GuacamoleLaunchIntentStatus)
    if (
        session.scalar(
            select(GuacamoleLaunchIntent.id)
            .where(
                GuacamoleLaunchIntent.lease_id.in_(lease_ids),
                or_(
                    GuacamoleLaunchIntent.status.is_(None),
                    GuacamoleLaunchIntent.status.not_in(known_intent_states),
                ),
            )
            .limit(1)
        )
        is not None
    ):
        return "UNKNOWN_ACTIVITY_STATE"

    known_transfer_states = tuple(status.value for status in TransferStatus)
    if (
        session.scalar(
            select(FileTransferRecord.id)
            .where(
                FileTransferRecord.lease_id.in_(lease_ids),
                or_(
                    FileTransferRecord.status.is_(None),
                    FileTransferRecord.status.not_in(known_transfer_states),
                ),
            )
            .limit(1)
        )
        is not None
    ):
        return "UNKNOWN_ACTIVITY_STATE"

    lease_environment = RemoteEnvironment
    lease_user = User
    if instance.pool_id is None:
        invalid_legacy_assignment = or_(
            lease_environment.id != instance.dedicated_environment_id,
            lease_environment.workspace_pool_id.is_not(None),
            lease_environment.workspace_policy != WorkspacePolicy.DEDICATED,
        )
    else:
        invalid_legacy_assignment = or_(
            lease_environment.workspace_pool_id != instance.pool_id,
            lease_environment.workspace_policy != WorkspacePolicy.POOL,
        )
    current_membership = exists().where(
        RemoteEnvironmentAsset.remote_environment_id == lease_environment.id,
        RemoteEnvironmentAsset.workspace_instance_id == instance.id,
    )
    invalid_environment = or_(
        lease_environment.id.is_(None),
        and_(lease_environment.asset_list_enabled.is_(False), invalid_legacy_assignment),
        # Retired leases retain their origin even after an asset-list edit.
        and_(
            lease_environment.asset_list_enabled.is_(True),
            WorkspaceLease.status.not_in(("RELEASED", "EXPIRED", "FORCE_RELEASED")),
            ~current_membership,
        ),
    )
    if (
        session.scalar(
            select(WorkspaceLease.id)
            .select_from(WorkspaceLease)
            .outerjoin(
                lease_environment,
                lease_environment.id == WorkspaceLease.remote_environment_id,
            )
            .outerjoin(lease_user, lease_user.id == WorkspaceLease.user_id)
            .where(
                WorkspaceLease.workspace_instance_id == instance.id,
                or_(invalid_environment, lease_user.id.is_(None)),
            )
            .limit(1)
        )
        is not None
    ):
        return "BROKEN_ACTIVITY_REFERENCE"

    return None


def _legacy_refresh_environments(
    session: Session, instance: WorkspaceInstance
) -> tuple[list[RemoteEnvironment], str | None]:
    if (instance.pool_id is None) == (instance.dedicated_environment_id is None):
        return [], "ASSIGNMENT_INVALID"
    if instance.pool_id is not None:
        pool = session.get(WorkspacePool, instance.pool_id)
        if pool is None or not pool.enabled:
            return [], "POOL_DISABLED"
        if not pool.compatibility_key or pool.compatibility_key != instance.compatibility_key:
            return [], "COMPATIBILITY_MISMATCH"
        environments = list(
            session.scalars(
                select(RemoteEnvironment).where(
                    RemoteEnvironment.workspace_pool_id == pool.id,
                    RemoteEnvironment.asset_list_enabled.is_(False),
                    RemoteEnvironment.workspace_policy == WorkspacePolicy.POOL,
                    RemoteEnvironment.status == RemoteEnvironmentStatus.ENABLED,
                )
            )
        )
    else:
        environment = session.get(RemoteEnvironment, instance.dedicated_environment_id)
        if (
            environment is None
            or environment.asset_list_enabled
            or environment.workspace_policy != WorkspacePolicy.DEDICATED
            or environment.workspace_pool_id is not None
            or environment.status != RemoteEnvironmentStatus.ENABLED
        ):
            return [], "ENVIRONMENT_DISABLED"
        peers = list(
            session.scalars(
                select(WorkspaceInstance.id)
                .where(WorkspaceInstance.dedicated_environment_id == environment.id)
                .limit(2)
            )
        )
        if peers != [instance.id]:
            return [], "DEDICATED_NOT_UNIQUE"
        environments = [environment]
    return environments, None


def _modern_refresh_environments(
    session: Session, instance: WorkspaceInstance
) -> list[RemoteEnvironment]:
    candidates = session.scalars(
        select(RemoteEnvironment)
        .join(
            RemoteEnvironmentAsset,
            RemoteEnvironmentAsset.remote_environment_id == RemoteEnvironment.id,
        )
        .where(
            RemoteEnvironmentAsset.workspace_instance_id == instance.id,
            RemoteEnvironment.asset_list_enabled.is_(True),
            RemoteEnvironment.status == RemoteEnvironmentStatus.ENABLED,
        )
    )
    environments = []
    for environment in candidates:
        if environment.workspace_policy == WorkspacePolicy.DEDICATED:
            if environment.workspace_pool_id is None:
                environments.append(environment)
        elif environment.workspace_pool_id is not None:
            pool = session.get(WorkspacePool, environment.workspace_pool_id)
            if (
                pool and pool.enabled and pool.compatibility_key
                and pool.compatibility_key == instance.compatibility_key
            ):
                environments.append(environment)
    return environments


def eligibility_reason(session: Session, instance: WorkspaceInstance, now: datetime) -> str | None:
    """Background-only conservative eligibility; never alters allocator rules."""
    if instance.status != WorkspaceInstanceStatus.AVAILABLE:
        return "BUSINESS_STATE"
    if instance.reuse_status != WorkspaceReuseStatus.READY:
        return "CLEANUP_REQUIRED"
    if not instance.proxmox_node or instance.proxmox_vm_id < 0:
        return "PVE_BINDING_INCOMPLETE"
    if not instance.guacamole_connection_id:
        return "GUACAMOLE_BINDING_INCOMPLETE"

    legacy, legacy_error = _legacy_refresh_environments(session, instance)
    modern = _modern_refresh_environments(session, instance)
    if not (legacy or modern):
        return legacy_error or "HOSPITAL_UNAVAILABLE"
    if not any(
        hospital is not None and hospital.enabled and hospital.feishu_record_id
        for hospital in (session.get(Hospital, item.hospital_id) for item in (*legacy, *modern))
    ):
        return "HOSPITAL_UNAVAILABLE"

    lease_ids = select(WorkspaceLease.id).where(WorkspaceLease.workspace_instance_id == instance.id)
    active = (
        WorkspaceLeaseStatus.ACTIVE,
        WorkspaceLeaseStatus.IN_USE,
        WorkspaceLeaseStatus.DISCONNECTED,
        WorkspaceLeaseStatus.RELEASING,
    )
    predicates = (
        (
            select(WorkspaceLease.id).where(
                WorkspaceLease.workspace_instance_id == instance.id,
                WorkspaceLease.status.in_(active),
            ),
            "ACTIVE_LEASE",
        ),
        (
            select(WorkspaceLeaseSlot.workspace_instance_id).where(
                WorkspaceLeaseSlot.workspace_instance_id == instance.id
            ),
            "LEASE_SLOT",
        ),
        (
            select(RemoteSession.id).where(
                RemoteSession.lease_id.in_(lease_ids), RemoteSession.disconnected_at.is_(None)
            ),
            "REMOTE_SESSION",
        ),
        (
            select(GuacamoleLaunchIntent.id).where(
                GuacamoleLaunchIntent.lease_id.in_(lease_ids),
                GuacamoleLaunchIntent.status.in_(
                    (GuacamoleLaunchIntentStatus.PENDING, GuacamoleLaunchIntentStatus.CONNECTED)
                ),
            ),
            "LAUNCH_INTENT",
        ),
        (
            select(GuacamoleLaunchClaim.id).where(
                GuacamoleLaunchClaim.lease_id.in_(lease_ids),
                or_(
                    GuacamoleLaunchClaim.state.in_(("COMMITTED", "CONSUMED")),
                    (GuacamoleLaunchClaim.state == "AUTHORIZED")
                    & (GuacamoleLaunchClaim.claim_expires_at > now),
                ),
            ),
            "LAUNCH_CLAIM",
        ),
        (
            select(GuacamoleRevokeOutbox.id)
            .join(WorkspaceLease, WorkspaceLease.id == GuacamoleRevokeOutbox.lease_id)
            .where(
                WorkspaceLease.workspace_instance_id == instance.id,
                GuacamoleRevokeOutbox.required_for_release.is_(True),
                GuacamoleRevokeOutbox.release_generation == WorkspaceLease.release_generation,
                or_(
                    GuacamoleRevokeOutbox.status.is_(None),
                    # HEX compares the writer's exact bytes under both MySQL
                    # case-insensitive collations and local SQLite fixtures.
                    func.hex(GuacamoleRevokeOutbox.status) != func.hex("SUCCEEDED"),
                ),
            ),
            "REVOKE_PENDING",
        ),
        (
            select(FileTransferRecord.id).where(
                FileTransferRecord.lease_id.in_(lease_ids),
                FileTransferRecord.status == TransferStatus.STARTED,
            ),
            "TRANSFER_STARTED",
        ),
    )
    for query, reason in predicates:
        if session.scalar(query.limit(1)) is not None:
            return reason
    integrity_reason = _activity_integrity_reason(session, instance, lease_ids)
    if integrity_reason is not None:
        return integrity_reason
    # Recognized terminal/historical states do not imply ongoing activity.
    # Unknown persisted strings and broken assignment references fail closed.
    if (
        session.scalar(
            select(GuacamoleLaunchClaim.id)
            .where(
                GuacamoleLaunchClaim.lease_id.in_(lease_ids),
                or_(
                    GuacamoleLaunchClaim.state.is_(None),
                    GuacamoleLaunchClaim.state.not_in(
                        (
                            "AUTHORIZED",
                            "COMMITTED",
                            "CONSUMED",
                            "CANCELLED",
                            "CANCELED",
                            "EXPIRED",
                            "REVOKED",
                            "FAILED",
                        )
                    ),
                ),
            )
            .limit(1)
        )
        is not None
    ):
        return "UNKNOWN_ACTIVITY_STATE"
    return None


def locked_control(session: Session) -> ProxmoxRefreshControl:
    from app.db.models import ProxmoxRefreshControl

    control = session.scalar(
        select(ProxmoxRefreshControl)
        .where(ProxmoxRefreshControl.id == 1)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if control is None:
        raise RuntimeError("REFRESH_CONTROL_MIGRATION_REQUIRED")
    return control


@dataclass
class ClockGuard:
    """Retain last trusted sample across ticks; a DB block needs operator clearance."""

    last_db: datetime | None = None
    last_monotonic: float | None = None
    stable_ticks: int = 3

    def check(self, now: datetime, monotonic_now: float, control: ProxmoxRefreshControl) -> bool:
        anomaly = (
            control.heartbeat_at is not None and (control.heartbeat_at - now).total_seconds() > 2
        )
        if self.last_db is not None and self.last_monotonic is not None:
            anomaly |= (
                abs((now - self.last_db).total_seconds() - (monotonic_now - self.last_monotonic))
                > 2
            )
        self.last_db, self.last_monotonic = now, monotonic_now
        if anomaly:
            control.time_block = True
            self.stable_ticks = 0
        elif control.time_block:
            self.stable_ticks = 0
        else:
            self.stable_ticks = min(3, self.stable_ticks + 1)
        return not control.time_block and self.stable_ticks >= 3


@dataclass
class TickResult:
    mode: str = "IDLE"
    scanned: int = 0
    attempted: int = 0
    succeeded: int = 0
    failed: int = 0
    discarded: int = 0
    reclaimed: int = 0
    duplicate_call: int = 0
    budget_exhausted: bool = False
    skipped: dict[str, int] = field(default_factory=dict)

    def skip(self, reason: str) -> None:
        self.skipped[reason] = self.skipped.get(reason, 0) + 1


def coverage_metrics(session: Session, now: datetime) -> dict[str, Any]:
    """Aggregate cache-only coverage without loading historical activity rows.

    Correlated EXISTS use the existing lease/slot/session/launch/transfer keys;
    real MySQL EXPLAIN and production scale are separately required gates.
    """
    wi = WorkspaceInstance
    eligible = text("""
        guacamole_connection_id IS NOT NULL AND guacamole_connection_id <> ''
        AND proxmox_node <> '' AND proxmox_vm_id >= 0
        AND (
          (pool_id IS NULL AND dedicated_environment_id IS NOT NULL
           AND (SELECT COUNT(*) FROM workspace_instances peers
                WHERE peers.dedicated_environment_id=workspace_instances.dedicated_environment_id)=1
           AND EXISTS (SELECT 1 FROM remote_environments e JOIN hospitals h ON h.id=e.hospital_id
             WHERE e.id=dedicated_environment_id AND e.workspace_policy='DEDICATED'
               AND e.asset_list_enabled=0 AND e.workspace_pool_id IS NULL AND e.status='ENABLED'
               AND h.enabled=1 AND h.feishu_record_id IS NOT NULL AND h.feishu_record_id<>''))
          OR (dedicated_environment_id IS NULL AND pool_id IS NOT NULL
           AND EXISTS (SELECT 1 FROM workspace_pools p
             WHERE p.id=pool_id AND p.enabled=1 AND p.compatibility_key<>''
               AND p.compatibility_key=workspace_instances.compatibility_key)
           AND EXISTS (SELECT 1 FROM remote_environments e JOIN hospitals h ON h.id=e.hospital_id
             WHERE e.workspace_pool_id=pool_id AND e.workspace_policy='POOL'
               AND e.asset_list_enabled=0 AND e.status='ENABLED'
               AND h.enabled=1 AND h.feishu_record_id IS NOT NULL AND h.feishu_record_id<>''))
          OR EXISTS (SELECT 1 FROM remote_environment_assets a
             JOIN remote_environments e ON e.id=a.remote_environment_id
             JOIN hospitals h ON h.id=e.hospital_id
             WHERE a.workspace_instance_id=workspace_instances.id
               AND e.asset_list_enabled=1 AND e.status='ENABLED'
               AND h.enabled=1 AND h.feishu_record_id IS NOT NULL AND h.feishu_record_id<>''
               AND ((e.workspace_policy='DEDICATED' AND e.workspace_pool_id IS NULL)
                    OR (e.workspace_policy='POOL' AND EXISTS (SELECT 1 FROM workspace_pools p
                      WHERE p.id=e.workspace_pool_id AND p.enabled=1 AND p.compatibility_key<>''
                        AND p.compatibility_key=workspace_instances.compatibility_key))))
        )
        AND NOT EXISTS (SELECT 1 FROM workspace_lease_slots s
                        WHERE s.workspace_instance_id=workspace_instances.id)
        AND NOT EXISTS (SELECT 1 FROM workspace_leases l
          WHERE l.workspace_instance_id=workspace_instances.id AND (
            l.status IS NULL OR l.status NOT IN ('RELEASED','EXPIRED','FORCE_RELEASED')
            OR NOT EXISTS (SELECT 1 FROM users lu WHERE lu.id=l.user_id)
            OR NOT EXISTS (SELECT 1 FROM remote_environments le
              WHERE le.id=l.remote_environment_id AND (
                le.asset_list_enabled=1
                OR (workspace_instances.pool_id IS NULL
                 AND le.id=workspace_instances.dedicated_environment_id
                 AND le.workspace_pool_id IS NULL AND le.workspace_policy='DEDICATED')
                OR (workspace_instances.pool_id IS NOT NULL
                    AND le.workspace_pool_id=workspace_instances.pool_id
                    AND le.workspace_policy='POOL')))
            OR EXISTS (SELECT 1 FROM remote_sessions r
                       WHERE r.lease_id=l.id AND r.disconnected_at IS NULL)
            OR EXISTS (SELECT 1 FROM guacamole_launch_intents i WHERE i.lease_id=l.id
                       AND (i.status IS NULL OR i.status NOT IN ('FAILED','EXPIRED')))
            OR EXISTS (SELECT 1 FROM guacamole_launch_claims c WHERE c.lease_id=l.id
              AND (c.state IS NULL OR c.state IN ('COMMITTED','CONSUMED') OR
                   (c.state='AUTHORIZED' AND c.claim_expires_at>:coverage_now)
                   OR c.state NOT IN ('AUTHORIZED','COMMITTED','CONSUMED','CANCELLED',
                                      'CANCELED','EXPIRED','REVOKED','FAILED')))
            OR EXISTS (SELECT 1 FROM guacamole_revoke_outbox o WHERE o.lease_id=l.id
                       AND o.required_for_release=1 AND o.release_generation=l.release_generation
                       AND (o.status IS NULL OR HEX(o.status)<>HEX('SUCCEEDED')))
            OR EXISTS (SELECT 1 FROM file_transfer_records f
                       WHERE f.lease_id=l.id AND (f.status IS NULL
                         OR f.status NOT IN ('COMPLETED','FAILED','CANCELLED')))
          ))
    """).bindparams(bindparam("coverage_now", type_=DateTime()))
    failure = or_(
        wi.observation_result == "FAILURE", wi.proxmox_last_error_at > wi.proxmox_last_synced_at
    )
    success = (
        (wi.proxmox_last_synced_at.is_not(None))
        & (wi.proxmox_last_synced_at <= now)
        & (func.coalesce(wi.proxmox_status_reason, "") != "binding_changed")
        & ~func.coalesce(failure, False)
    )
    group_columns: list[Any] = []
    for group, predicate in (
        ("all", wi.id.is_not(None)),
        ("success", success),
        ("failure", failure),
    ):
        group_columns.extend(
            (
                func.count(case((predicate, 1))).label(f"{group}_count"),
                func.min(case((predicate, wi.proxmox_last_synced_at))).label(f"{group}_oldest"),
                func.min(case((predicate, wi.proxmox_refresh_next_attempt_at))).label(
                    f"{group}_due"
                ),
            )
        )
    row = (
        session.execute(
            select(
                *group_columns,
                func.count().label("eligible"),
                func.sum(case((failure, 1), else_=0)).label("failure_group"),
                func.sum(case((success, 1), else_=0)).label("success_group"),
                func.sum(
                    case(
                        (success & (wi.proxmox_last_synced_at >= now - timedelta(seconds=330)), 1),
                        else_=0,
                    )
                ).label("within_330"),
                func.sum(
                    case(
                        (success & (wi.proxmox_last_synced_at >= now - timedelta(seconds=900)), 1),
                        else_=0,
                    )
                ).label("within_900"),
                func.min(wi.proxmox_last_synced_at).label("oldest_success"),
                func.min(wi.proxmox_refresh_next_attempt_at).label("oldest_due"),
                func.sum(
                    case(
                        (
                            or_(
                                wi.proxmox_last_synced_at.is_(None),
                                wi.proxmox_last_synced_at < now - timedelta(seconds=900),
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ).label("stale_count"),
            ).where(
                wi.status == WorkspaceInstanceStatus.AVAILABLE,
                wi.reuse_status == WorkspaceReuseStatus.READY,
                eligible,
            ),
            {"coverage_now": now},
        )
        .mappings()
        .one()
    )
    result: dict[str, Any] = {
        name: int(row[name] or 0)
        for name in (
            "eligible",
            "failure_group",
            "success_group",
            "within_330",
            "within_900",
            "stale_count",
        )
    }
    denominator = result["success_group"]
    result["coverage_330"] = result["within_330"] / denominator if denominator else None
    result["coverage_900"] = result["within_900"] / denominator if denominator else None
    result["due_lag"] = (
        max(0, (now - row["oldest_due"]).total_seconds()) if row["oldest_due"] else None
    )
    result["oldest_age"] = (
        max(0, (now - row["oldest_success"]).total_seconds()) if row["oldest_success"] else None
    )
    result["groups"] = {
        group: {
            "denominator": int(row[f"{group}_count"]),
            "oldest_age": max(0, (now - row[f"{group}_oldest"]).total_seconds())
            if row[f"{group}_oldest"]
            else None,
            "oldest_due": row[f"{group}_due"].isoformat() if row[f"{group}_due"] else None,
        }
        for group in ("all", "success", "failure")
    }
    from app.db.models import ProxmoxRefreshControl

    control = session.get(ProxmoxRefreshControl, 1, populate_existing=True)
    if control is None:
        raise RuntimeError("REFRESH_CONTROL_MIGRATION_REQUIRED")
    result.update(
        {
            "heartbeat_age": (now - control.heartbeat_at).total_seconds()
            if control.heartbeat_at
            else None,
            "enabled": control.enabled,
            "time_block": control.time_block,
            "circuit": bool(control.circuit_until and control.circuit_until > now),
            "circuit_until": control.circuit_until.isoformat() if control.circuit_until else None,
        }
    )
    trigger = AuditLog.change_summary["trigger"].as_string()
    result["observations_last_60s"] = {
        str(kind): int(count)
        for kind, count in session.execute(
            select(trigger, func.count())
            .where(
                AuditLog.action.in_(("PROXMOX_STATUS_REFRESHED", "PROXMOX_STATUS_REFRESH_FAILED")),
                AuditLog.occurred_at >= now - timedelta(seconds=60),
            )
            .group_by(trigger)
        )
    }
    return result


@dataclass
class CoverageAlarm:
    lag_ticks: int = 0
    stale_ticks: int = 0

    def update(self, metrics: dict[str, Any]) -> list[str]:
        self.lag_ticks = self.lag_ticks + 1 if (metrics.get("due_lag") or 0) > 60 else 0
        self.stale_ticks = self.stale_ticks + 1 if metrics.get("stale_count", 0) > 0 else 0
        alerts = []
        if self.lag_ticks >= 3:
            alerts.append("DUE_LAG")
        if self.stale_ticks >= 2:
            alerts.append("STALE_COVERAGE")
        if metrics.get("coverage_330") is not None and metrics["coverage_330"] < 0.95:
            alerts.append("SUCCESS_330_COVERAGE")
        if metrics.get("coverage_900") is not None and metrics["coverage_900"] < 1:
            alerts.append("SUCCESS_900_COVERAGE")
        return alerts


_PENDING_FIELDS = (
    "pending_instance_id",
    "pending_generation",
    "pending_owner_hash",
    "pending_binding_revision",
    "pending_binding_hash",
    "pending_deadline",
)


def _clear_pending(control: ProxmoxRefreshControl, instance: WorkspaceInstance | None) -> None:
    if instance is not None and instance.proxmox_refresh_claim_hash == control.pending_owner_hash:
        instance.proxmox_refresh_claim_hash = None
        instance.proxmox_refresh_claim_until = None
    for name in _PENDING_FIELDS:
        setattr(control, name, None)


def _discard_pending_audit(session: Session, control: ProxmoxRefreshControl, reason: str) -> None:
    session.add(
        AuditLog(
            actor_user_id=None,
            source_ip=None,
            action="PROXMOX_STATUS_REFRESH_FAILED",
            object_type="WORKSPACE_INSTANCE",
            object_id=control.pending_instance_id,
            result="DISCARDED",
            change_summary={
                "trigger": "BACKGROUND",
                "service_actor": "PROXMOX_REFRESH_WORKER",
                "generation": control.pending_generation,
                "result": "DISCARDED",
                "reason": reason,
            },
        )
    )


def _transport_result(control: ProxmoxRefreshControl, reason: str | None, now: datetime) -> None:
    if reason is None:
        control.consecutive_failures = 0
        control.circuit_until = None
    elif reason in {"timeout", "abandoned", "provider_unavailable"}:
        control.consecutive_failures = min(control.consecutive_failures + 1, 2**31 - 1)
        if control.consecutive_failures >= 5 or control.circuit_until is not None:
            control.circuit_until = now + timedelta(seconds=60)
    else:
        control.consecutive_failures = 0


def settle_pending(
    session: Session,
    *,
    expected_owner: str | None,
    now: datetime | None = None,
    recovery: bool = False,
    exit_confirmed: bool = False,
    reason: str = "timeout",
    settings: Any = None,
    current_provider_identity: str | None = None,
) -> str:
    """Lock-local durable timeout settlement. Caller commits or rolls back.

    The complete pending tuple is read under its single-row lock. No second
    background owner may be installed until this transaction has settled or
    superseded that tuple. Recovery requires a real process-lifetime guarantee.
    """
    from app.proxmox.service import binding_hash

    control = locked_control(session)
    current = now or database_now(session)
    if control.owner_hash != expected_owner:
        return "OWNER_CHANGED"
    if control.time_block:
        return "TIME_BLOCKED"
    if control.pending_instance_id is None:
        return "NO_PENDING"
    if control.owner_hash is None:
        return "PENDING_CORRUPT"
    if any(getattr(control, name) is None for name in _PENDING_FIELDS):
        return "PENDING_CORRUPT"
    assert control.pending_deadline is not None
    instance = lock_resource(session, control.pending_instance_id)
    if recovery:
        if not exit_confirmed:
            return "EXIT_UNCONFIRMED"
        if control.claim_until is not None and current < control.claim_until:
            return "CLAIM_ACTIVE"
        if (
            instance is not None
            and instance.proxmox_refresh_claim_hash == control.pending_owner_hash
            and instance.proxmox_refresh_claim_until is not None
            and current < instance.proxmox_refresh_claim_until
        ):
            return "CLAIM_ACTIVE"
    else:
        if control.claim_until is None or current >= control.claim_until:
            return "CLAIM_EXPIRED"
        if current < control.pending_deadline:
            return "DEADLINE_ACTIVE"
    generation = control.pending_generation
    if (
        instance is None
        or instance.observation_generation != generation
        or instance.observation_binding_revision != control.pending_binding_revision
        or not current_provider_identity
        or binding_hash(instance, provider_identity=current_provider_identity)
        != control.pending_binding_hash
        or instance.proxmox_refresh_claim_hash != control.pending_owner_hash
        or instance.observation_settled_generation >= generation
    ):
        _discard_pending_audit(session, control, "SUPERSEDED")
        _clear_pending(control, instance)
        return "SUPERSEDED"
    if not recovery and (
        instance.proxmox_refresh_claim_until is None
        or current >= instance.proxmox_refresh_claim_until
    ):
        return "CLAIM_EXPIRED"
    if (
        instance.proxmox_last_synced_at is not None
        and (instance.proxmox_last_synced_at - current).total_seconds() > 2
    ):
        control.time_block = True
        return "TIME_BLOCKED"
    failure = "abandoned" if recovery else reason
    instance.observation_result = "FAILURE"
    instance.observation_applied_generation = generation
    instance.observation_settled_generation = generation
    instance.observation_received_at = current
    instance.observation_deadline_at = None
    instance.proxmox_last_error_code = failure
    instance.proxmox_last_error_at = max(
        current,
        (instance.proxmox_last_synced_at + timedelta(microseconds=1))
        if instance.proxmox_last_synced_at is not None
        else current,
    )
    instance.proxmox_refresh_failure_count = min(
        instance.proxmox_refresh_failure_count + 1, 2**31 - 1
    )
    due = current + timedelta(
        seconds=failure_delay(
            instance.id,
            instance.proxmox_refresh_failure_count,
            failure,
            base=30 if settings is None else _setting(settings, "backoff_base_seconds"),
            maximum=300 if settings is None else _setting(settings, "backoff_max_seconds"),
            jitter_ratio=0.2 if settings is None else _setting(settings, "failure_jitter_ratio"),
        )
    )
    instance.proxmox_refresh_next_attempt_at = max(
        instance.proxmox_refresh_next_attempt_at or due,
        due,
    )
    _transport_result(control, failure, current)
    session.add(
        AuditLog(
            actor_user_id=None,
            source_ip=None,
            action="PROXMOX_STATUS_REFRESH_FAILED",
            object_type="WORKSPACE_INSTANCE",
            object_id=instance.id,
            result="FAILURE",
            change_summary={
                "trigger": "BACKGROUND",
                "service_actor": "PROXMOX_REFRESH_WORKER",
                "generation": generation,
                "result": "FAILURE",
                "reason": failure,
            },
        )
    )
    _clear_pending(control, instance)
    return "SETTLED"


def _setting(settings: Any, name: str) -> Any:
    return getattr(settings, f"proxmox_background_refresh_{name}")


def _provider_time_is_future(snapshot: Any, received: datetime) -> bool:
    sampled = getattr(snapshot, "collected_at", None)
    if not isinstance(sampled, datetime):
        return False  # The shared complete seam classifies malformed data.
    if sampled.tzinfo is not None:
        sampled = sampled.astimezone(timezone.utc).replace(tzinfo=None)
    return (sampled - received).total_seconds() > 2


def run_refresh_tick(
    session: Session,
    provider: Any,
    *,
    settings: Any,
    owner: str | None = None,
    guard: ClockGuard | None = None,
    clock: Any = database_now,
    monotonic: Any = time.monotonic,
    sleep: Any = time.sleep,
    exit_confirmed: bool = False,
    settle_only: bool = False,
    stopping: Any = lambda: False,
    observation: RuntimeObservation | None = None,
) -> TickResult:
    with observe_transactions(session, observation):
        return _run_refresh_tick(
            session, provider, settings=settings, owner=owner, guard=guard, clock=clock,
            monotonic=monotonic, sleep=sleep, exit_confirmed=exit_confirmed,
            settle_only=settle_only, stopping=stopping, observation=observation,
        )


def _run_refresh_tick(
    session: Session, provider: Any, *, settings: Any, owner: str | None,
    guard: ClockGuard | None, clock: Any, monotonic: Any, sleep: Any,
    exit_confirmed: bool, settle_only: bool, stopping: Any,
    observation: RuntimeObservation | None,
) -> TickResult:
    """One bounded scan; injected providers/clocks are unit-test seams only."""
    from app.proxmox.provider import ProxmoxFailureReason, ProxmoxProviderError
    from app.proxmox.service import (
        complete_locked_observation,
        provider_identity,
        reserve_locked_observation,
    )

    result = TickResult()
    clock_guard = guard or ClockGuard()
    worker_owner = owner or hashlib.sha256(uuid4().bytes).hexdigest()
    started = monotonic()
    round_deadline = started + _setting(settings, "round_budget_seconds")
    session.rollback()
    with session.begin():
        control = locked_control(session)
        now = clock(session)
        if observation is not None:
            observation.freeze(now)
        if not clock_guard.check(now, monotonic(), control):
            result.mode = "TIME_BLOCKED"
            return result
        if control.pending_instance_id is not None:
            recovery = (
                control.owner_hash != worker_owner
                or control.claim_until is None
                or now >= control.claim_until
            )
            settled = settle_pending(
                session,
                expected_owner=control.owner_hash,
                now=now,
                recovery=recovery,
                exit_confirmed=exit_confirmed,
                settings=settings,
                current_provider_identity=provider_identity(provider),
            )
            if settled not in {"SETTLED", "SUPERSEDED", "NO_PENDING"}:
                result.mode = settled
                return result
            result.reclaimed += 1
        if settle_only or not _setting(settings, "enabled") or not control.enabled:
            result.mode = "SETTLED_ONLY" if settle_only else "DISABLED"
            if control.owner_hash in (None, worker_owner) or (
                control.claim_until is not None and now >= control.claim_until
            ):
                control.heartbeat_at = now
            return result
        if control.owner_hash not in (None, worker_owner) and (
            control.claim_until is not None and now < control.claim_until
        ):
            result.mode = "SLOT_BUSY"
            return result
        if control.heartbeat_at is not None and (now - control.heartbeat_at).total_seconds() < max(
            15, _setting(settings, "interval_seconds")
        ):
            result.mode = "INTERVAL_WAIT"
            return result
        control.heartbeat_at = now
        if control.circuit_until is not None and now < control.circuit_until:
            result.mode = "DEGRADED"
            return result
        half_open = control.circuit_until is not None
        control.owner_hash = worker_owner
        control.claim_until = now + timedelta(seconds=_setting(settings, "claim_lease_seconds"))
        cursor = control.cursor_instance_id

    visited: set[UUID] = set()
    last_start: float | None = None
    wrapped = False
    batch = min(_setting(settings, "batch_size"), 1 if half_open else 10)
    for _page in range(2):
        with session.begin():
            query = (
                select(WorkspaceInstance.id)
                .where(
                    WorkspaceInstance.status == WorkspaceInstanceStatus.AVAILABLE,
                    WorkspaceInstance.reuse_status == WorkspaceReuseStatus.READY,
                )
                .order_by(WorkspaceInstance.id)
                .limit(50)
            )
            if cursor is not None:
                query = query.where(WorkspaceInstance.id > cursor)
            ids = list(session.scalars(query))
        if not ids:
            if wrapped or cursor is None:
                break
            cursor, wrapped = None, True
            continue
        for instance_id in ids:
            if instance_id in visited:
                continue
            if stopping() or result.attempted >= batch or round_deadline - monotonic() < 3:
                result.budget_exhausted = round_deadline - monotonic() < 3
                break
            if last_start is not None:
                gap = _setting(settings, "min_start_gap_seconds") - (monotonic() - last_start)
                if gap > 0:
                    sleep(gap)
            if round_deadline - monotonic() < 3:
                result.budget_exhausted = True
                break
            ticket = None
            with session.begin():
                control = locked_control(session)
                current = clock(session)
                if (
                    control.owner_hash != worker_owner
                    or control.claim_until is None
                    or current >= control.claim_until
                    or control.pending_instance_id is not None
                    or control.time_block
                    or not control.enabled
                    or stopping()
                ):
                    result.mode = "STOPPED"
                    return result
                instance = lock_resource(session, instance_id)
                reason = (
                    "BINDING_CHANGED"
                    if instance is None
                    else eligibility_reason(
                        session,
                        instance,
                        current,
                    )
                )
                if instance is not None and reason is None:
                    if (
                        instance.observation_generation > instance.observation_settled_generation
                        and instance.observation_deadline_at is not None
                        and current < instance.observation_deadline_at
                    ):
                        reason = "OBSERVATION_ACTIVE"
                    if instance.proxmox_refresh_next_attempt_at is None:
                        instance.proxmox_refresh_next_attempt_at = (
                            success_due(
                                instance.id,
                                instance.proxmox_last_synced_at,
                                target=_setting(settings, "target_seconds"),
                                ttl=settings.proxmox_snapshot_max_age_seconds,
                                lead=_setting(settings, "lead_seconds"),
                                jitter=_setting(settings, "success_jitter_seconds"),
                            )
                            if instance.proxmox_last_synced_at is not None
                            else initial_due(instance.id, current)
                        )
                    if current < instance.proxmox_refresh_next_attempt_at:
                        reason = reason or "NOT_DUE"
                if reason is None and instance is not None:
                    timeout = min(
                        _setting(settings, "request_timeout_seconds"),
                        round_deadline - monotonic() - 2,
                        10,
                    )
                    if timeout < 1:
                        result.budget_exhausted = True
                        break
                    ticket = reserve_locked_observation(
                        instance,
                        now=current,
                        timeout_seconds=timeout,
                        trigger="BACKGROUND",
                        monotonic_start=monotonic(),
                        provider_identity=provider_identity(provider),
                    )
                    instance.proxmox_refresh_claim_until = current + timedelta(
                        seconds=_setting(settings, "claim_lease_seconds")
                    )
                    control.pending_instance_id = instance.id
                    control.pending_generation = ticket.generation
                    control.pending_owner_hash = ticket.claim_hash
                    control.pending_binding_revision = ticket.binding_revision
                    control.pending_binding_hash = ticket.binding_hash
                    control.pending_deadline = ticket.deadline_at
                else:
                    result.skip(reason or "INELIGIBLE")
                control.cursor_instance_id = instance_id
                cursor = instance_id
                visited.add(instance_id)
                result.scanned += 1
            if ticket is None:
                continue
            # The claim transaction is committed. No ORM access is allowed in
            # provider code: the immutable ticket carries the binding values.
            last_start = monotonic()
            result.attempted += 1
            snapshot, failure = None, None
            try:
                snapshot = provider.get_vm_status(
                    node=ticket.node,
                    vm_id=ticket.vm_id,
                    timeout_seconds=max(
                        0.001,
                        (ticket.deadline_at - ticket.started_at).total_seconds()
                        - (monotonic() - ticket.monotonic_start),
                    ),
                )
            except DuplicateBackgroundCall:
                result.duplicate_call += 1
                failure = ProxmoxFailureReason.PROVIDER_UNAVAILABLE
            except ProxmoxProviderError as error:
                failure = error.reason
            except Exception:
                failure = ProxmoxFailureReason.PROVIDER_UNAVAILABLE
            with session.begin():
                control = locked_control(session)
                received = clock(session)
                mono = monotonic()
                if result.duplicate_call:
                    control.enabled = False
                    result.mode = "DUPLICATE_CALL_BLOCKED"
                    return result
                if control.owner_hash != worker_owner:
                    result.mode = "OWNER_CHANGED"
                    return result
                if (
                    _provider_time_is_future(snapshot, received)
                    or abs(
                        (received - ticket.started_at).total_seconds()
                        - (mono - ticket.monotonic_start)
                    )
                    > 2
                ):
                    control.time_block = True
                    result.mode = "TIME_BLOCKED"
                    return result
                expired = (
                    received >= ticket.deadline_at
                    or mono - ticket.monotonic_start
                    >= (ticket.deadline_at - ticket.started_at).total_seconds()
                )
                if expired:
                    settled = settle_pending(
                        session,
                        expected_owner=worker_owner,
                        now=received,
                        settings=settings,
                        current_provider_identity=provider_identity(provider),
                    )
                    if settled == "SETTLED":
                        result.failed += 1
                    elif settled == "SUPERSEDED":
                        result.discarded += 1
                    else:
                        result.mode = settled
                        return result
                else:
                    instance = lock_resource(session, instance_id)
                    if (
                        instance is None
                        or eligibility_reason(session, instance, received) is not None
                    ):
                        _discard_pending_audit(session, control, "ELIGIBILITY_CHANGED")
                        _clear_pending(control, instance)
                        result.discarded += 1
                    else:
                        completed = complete_locked_observation(
                            session,
                            instance,
                            ticket,
                            snapshot=snapshot if failure is None else None,
                            failure_reason=failure,
                            received_at=received,
                            monotonic_now=mono,
                            service_actor="PROXMOX_REFRESH_WORKER",
                            current_provider_identity=provider_identity(provider),
                        )
                        if completed.accepted:
                            if instance.observation_result == "SUCCESS":
                                result.succeeded += 1
                                instance.proxmox_refresh_next_attempt_at = success_due(
                                    instance.id,
                                    ticket.started_at,
                                    target=_setting(settings, "target_seconds"),
                                    ttl=settings.proxmox_snapshot_max_age_seconds,
                                    lead=_setting(settings, "lead_seconds"),
                                    jitter=_setting(settings, "success_jitter_seconds"),
                                )
                            else:
                                result.failed += 1
                                instance.proxmox_refresh_next_attempt_at = received + timedelta(
                                    seconds=failure_delay(
                                        instance.id,
                                        instance.proxmox_refresh_failure_count,
                                        instance.proxmox_last_error_code or "provider_unavailable",
                                        base=_setting(settings, "backoff_base_seconds"),
                                        maximum=_setting(settings, "backoff_max_seconds"),
                                        jitter_ratio=_setting(settings, "failure_jitter_ratio"),
                                    )
                                )
                            _transport_result(
                                control,
                                None
                                if instance.observation_result == "SUCCESS"
                                else instance.proxmox_last_error_code,
                                received,
                            )
                        else:
                            result.discarded += 1
                        _clear_pending(control, instance)
                if control.circuit_until is not None and received < control.circuit_until:
                    result.mode = "DEGRADED"
                    break
        if (
            stopping()
            or result.attempted >= batch
            or result.budget_exhausted
            or result.mode == "DEGRADED"
        ):
            break
        if len(ids) < 50:
            if wrapped:
                break
            cursor, wrapped = None, True
    with session.begin():
        control = locked_control(session)
        if control.owner_hash == worker_owner and control.pending_instance_id is None:
            control.owner_hash = None
            control.claim_until = None
    if result.mode == "IDLE" and result.attempted:
        result.mode = "ACTIVE"
    return result


def _provider_process(
    connection: Any,
    settings: Any,
    node: str,
    vm_id: int,
    timeout: float,
    parent_pid: int,
    provider_factory: Any,
) -> None:
    """A Linux child cannot outlive its claim-owning supervisor."""
    try:
        if sys.platform == "linux":
            libc = ctypes.CDLL(None, use_errno=True)
            if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != parent_pid:
                return
        provider = provider_factory(settings)
        snapshot = provider.get_vm_status(node=node, vm_id=vm_id, timeout_seconds=timeout)
        connection.send(("SUCCESS", snapshot))
    except Exception as error:
        from app.proxmox.provider import ProxmoxProviderError

        reason = (
            error.reason.value
            if isinstance(error, ProxmoxProviderError)
            else "provider_unavailable"
        )
        connection.send(("FAILURE", reason))
    finally:
        connection.close()


class DuplicateBackgroundCall(RuntimeError):
    """A repeated concurrent dispatch is a stop condition, never another HTTP call."""


class IsolatedProxmoxProvider:
    """Kill and join each bounded call; parent death is fenced with PR_SET_PDEATHSIG.

    Windows unit tests may exercise timeout termination. Background activation
    is restricted to the Linux runtime where parent-death fencing is available.
    """

    def __init__(
        self,
        settings: Any,
        *,
        stopping: Callable[[], bool] = lambda: False,
        provider_factory: Any = None,
    ) -> None:
        from app.proxmox.provider import HttpProxmoxProvider

        self.settings = settings
        self._settings = settings  # Same trusted source identity as HttpProxmoxProvider.
        self._duplicate_seen = threading.Event()
        self._dispatch_lock = threading.Lock()
        self.stopping: Callable[[], bool] = lambda: stopping() or self._duplicate_seen.is_set()
        self.provider_factory = provider_factory or HttpProxmoxProvider

    def hard_exit_guaranteed(self) -> bool:
        """The production child verifies PDEATHSIG before any network request.

        The owner's round watchdog exits at budget+1, well before its 30-second
        DB claim. Windows/testing factories never establish this guarantee.
        Kernel/container enforcement must still pass the Linux runtime gate.
        """
        from app.proxmox.provider import HttpProxmoxProvider

        return bool(
            sys.platform == "linux"
            and self.provider_factory is HttpProxmoxProvider
            and _setting(self.settings, "claim_lease_seconds")
            >= _setting(self.settings, "round_budget_seconds") + 7
        )

    def get_vm_status(self, node: str, vm_id: int, *, timeout_seconds: float | None = None) -> Any:
        if not self._dispatch_lock.acquire(blocking=False):
            self._duplicate_seen.set()
            raise DuplicateBackgroundCall("DUPLICATE_CALL_BLOCKED")
        try:
            return self._get_vm_status(node, vm_id, timeout_seconds=timeout_seconds)
        finally:
            self._dispatch_lock.release()

    def _get_vm_status(self, node: str, vm_id: int, *, timeout_seconds: float | None = None) -> Any:
        from app.proxmox.provider import ProxmoxFailureReason, ProxmoxProviderError

        timeout = min(timeout_seconds or 8, 10)
        context = multiprocessing.get_context("spawn")
        parent, child = context.Pipe(duplex=False)
        process = context.Process(
            target=_provider_process,
            args=(child, self.settings, node, vm_id, timeout, os.getpid(), self.provider_factory),
        )
        deadline = time.monotonic() + timeout
        process.start()
        child.close()
        response = None
        try:
            while time.monotonic() < deadline and not self.stopping():
                if parent.poll(min(0.05, max(0, deadline - time.monotonic()))):
                    try:
                        response = parent.recv()
                    except EOFError:
                        break
                    break
                if not process.is_alive():
                    break
        finally:
            if process.is_alive():
                process.kill()
            process.join(timeout=0.5)
            parent.close()
            if process.is_alive():
                # A survivor would invalidate automatic recovery. Kill the
                # supervisor instead of releasing a slot for another caller.
                os._exit(124)
        if response is None:
            raise ProxmoxProviderError(ProxmoxFailureReason.TIMEOUT)
        if response[0] == "FAILURE":
            try:
                reason = ProxmoxFailureReason(response[1])
            except ValueError:
                reason = ProxmoxFailureReason.PROVIDER_UNAVAILABLE
            raise ProxmoxProviderError(reason)
        return response[1]


HEALTH_PATH = Path(os.getenv("TMPDIR", "/tmp")) / "proxmox-refresh-health.json"


def database_health_status(
    session: Session,
    *,
    now: datetime | None = None,
    max_age_seconds: int = 45,
) -> bool:
    """Read-only control-row liveness check used by the health command."""

    try:
        from app.db.models import ProxmoxRefreshControl

        control = session.scalar(select(ProxmoxRefreshControl).where(ProxmoxRefreshControl.id == 1))
        if control is None or control.heartbeat_at is None:
            return False
        current = database_now(session) if now is None else now
        age = (current - control.heartbeat_at).total_seconds()
        return 0 <= age <= max_age_seconds
    except Exception:
        # A health probe must fail closed when the database cannot be read.
        return False


def health_status(
    path: Path = HEALTH_PATH,
    *,
    wall_time: float | None = None,
    session: Session | None = None,
    db_now: datetime | None = None,
) -> bool:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        age = (time.time() if wall_time is None else wall_time) - float(value["heartbeat"])
        local_healthy = 0 <= age <= 45 and value["mode"] in {
            "ACTIVE",
            "IDLE",
            "DISABLED",
            "DEGRADED",
            "SLOT_BUSY",
            "INTERVAL_WAIT",
            "TIME_BLOCKED",
            "CLAIM_ACTIVE",
            "EXIT_UNCONFIRMED",
            "DEADLINE_ACTIVE",
        }
        if not local_healthy:
            return False
        return session is None or database_health_status(session, now=db_now)
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _settle_only_settings() -> Any:
    """Load only DB and non-secret provider identity for controlled settlement."""

    from pydantic import SecretStr

    database_url = os.environ.get("APP_DATABASE_URL", "")
    if not database_url:
        raise ValueError("DATABASE_URL_REQUIRED")
    return SimpleNamespace(
        database_url=SecretStr(database_url),
        proxmox_api_base_url=os.environ.get("APP_PROXMOX_API_BASE_URL") or None,
        proxmox_background_refresh_enabled=False,
        proxmox_background_refresh_concurrency=1,
        proxmox_background_refresh_round_budget_seconds=12,
        proxmox_background_refresh_interval_seconds=15,
        proxmox_background_refresh_claim_lease_seconds=SETTLE_ONLY_CLAIM_LEASE_SECONDS,
        proxmox_background_refresh_backoff_base_seconds=30,
        proxmox_background_refresh_backoff_max_seconds=300,
        proxmox_background_refresh_failure_jitter_ratio=0.2,
    )


def main() -> int:
    from sqlalchemy import create_engine, event
    from sqlalchemy.orm import sessionmaker

    from app.core.config import get_proxmox_refresh_settings

    parser = argparse.ArgumentParser(description="Bounded PVE cache worker")
    parser.add_argument("--health", action="store_true")
    parser.add_argument("--settle-only", action="store_true")
    parser.add_argument(
        "--confirm-stopped-owner", help="Exact old owner hash, after process exit verification"
    )
    args = parser.parse_args()
    if args.confirm_stopped_owner and not args.settle_only:
        parser.error("--confirm-stopped-owner requires --settle-only")
    stopping = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda _signum, _frame: stopping.set())
    # Compose restart policies do not guarantee a minimum restart interval.
    # Delay every service start, including configuration-failure restarts.
    if not args.health and not args.settle_only and stopping.wait(30):
        return 0
    try:
        settings = (
            _settle_only_settings()
            if args.settle_only
            else get_proxmox_refresh_settings()
        )
        if _setting(settings, "concurrency") != 1:
            raise ValueError("BACKGROUND_CONCURRENCY_MUST_BE_ONE")
        if _setting(settings, "enabled") and sys.platform != "linux" and not args.settle_only:
            raise ValueError("PARENT_DEATH_FENCE_UNAVAILABLE")
        engine = create_engine(
            settings.database_url.get_secret_value(),
            pool_pre_ping=True,
            isolation_level="READ COMMITTED",
            connect_args={
                "connect_timeout": 1,
                "read_timeout": 1,
                "write_timeout": 1,
            },
        )
        if engine.dialect.name != "mysql":
            raise ValueError("MYSQL_REQUIRED")
    except Exception:
        print(json.dumps({"mode": "CONFIGURATION_INVALID"}), flush=True)
        return 2

    @event.listens_for(engine, "connect")
    def configure_connection(connection: Any, _record: Any) -> None:
        with connection.cursor() as cursor:
            cursor.execute("SET time_zone = '+00:00'")
            cursor.execute("SET SESSION innodb_lock_wait_timeout=1")
            cursor.execute("SET SESSION lock_wait_timeout=1")
            cursor.execute("SET SESSION max_execution_time=1000")

    sessions = sessionmaker(engine, expire_on_commit=False)
    if args.health:
        try:
            with sessions() as session:
                return 0 if health_status(session=session) else 1
        finally:
            engine.dispose()
    provider = IsolatedProxmoxProvider(settings, stopping=stopping.is_set)
    guard = ClockGuard()
    coverage_alarm = CoverageAlarm()
    owner = hashlib.sha256(uuid4().bytes).hexdigest()
    try:
        while not stopping.is_set():
            tick_start = time.monotonic()
            observation = None if args.settle_only else RuntimeObservation()
            result = None
            metrics = None
            report_failed = False
            # The same immutable process lifetime fences all subsequent ticks.
            watchdog = threading.Timer(
                _setting(settings, "round_budget_seconds") + 1, lambda: os._exit(124)
            )
            watchdog.daemon = True
            watchdog.start()
            try:
                with sessions() as session:
                    if args.settle_only:
                        control = locked_control(session)
                        actual_owner = control.owner_hash
                        has_pending = control.pending_instance_id is not None
                        session.rollback()
                        if has_pending and args.confirm_stopped_owner != actual_owner:
                            print(
                                json.dumps(
                                    {
                                        "mode": "EXIT_CONFIRMATION_REQUIRED",
                                        "claim_lease_seconds": SETTLE_ONLY_CLAIM_LEASE_SECONDS,
                                    }
                                ),
                                flush=True,
                            )
                            return 3
                    result = run_refresh_tick(
                        session,
                        provider,
                        settings=settings,
                        owner=owner,
                        guard=guard,
                        exit_confirmed=provider.hard_exit_guaranteed()
                        or (args.settle_only and bool(args.confirm_stopped_owner)),
                        settle_only=args.settle_only,
                        stopping=stopping.is_set,
                        observation=observation,
                    )
                    metrics = coverage_metrics(session, database_now(session))
                    session.rollback()
                payload = {
                    **result.__dict__,
                    "heartbeat": time.time(),
                    "round_duration": time.monotonic() - tick_start,
                    "coverage": metrics,
                    "alerts": coverage_alarm.update(metrics),
                }
                if args.settle_only:
                    payload["claim_lease_seconds"] = SETTLE_ONLY_CLAIM_LEASE_SECONDS
                HEALTH_PATH.parent.mkdir(parents=True, exist_ok=True)
                HEALTH_PATH.write_text(json.dumps(payload), encoding="utf-8")
                print(json.dumps(payload), flush=True)
                if args.settle_only:
                    return 0 if result.mode == "SETTLED_ONLY" else 3
            except Exception:
                report_failed = True
                # Preserve the pending tuple: the next tick retries durable
                # settlement, never an immediate second provider call.
                failure_payload = {"mode": "DATABASE_OR_WORKER_FAILURE", "heartbeat": time.time()}
                if args.settle_only:
                    failure_payload["claim_lease_seconds"] = SETTLE_ONLY_CLAIM_LEASE_SECONDS
                try:
                    HEALTH_PATH.parent.mkdir(parents=True, exist_ok=True)
                    HEALTH_PATH.write_text(json.dumps(failure_payload), encoding="utf-8")
                except OSError:
                    pass
                print(json.dumps(failure_payload), flush=True)
                if args.settle_only:
                    return 4
            finally:
                watchdog.cancel()
            if (
                observation is not None
                and observation.sample_at is not None
                and observation.outcome_known
            ):
                try:
                    report = build_report(
                        None if report_failed else result, None if report_failed else metrics,
                        max(0, int((time.monotonic() - tick_start) * 1000)),
                    )
                    with sessions() as report_session:
                        write_report(
                            report_session, observation, _setting(settings, "enabled"), report
                        )
                except Exception:
                    logging.getLogger(__name__).warning("RUNTIME_REPORT_WRITE_FAILED")
            remaining = _setting(settings, "interval_seconds") - (time.monotonic() - tick_start)
            stopping.wait(max(0, remaining))
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
