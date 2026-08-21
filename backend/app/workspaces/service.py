"""Transactional workspace selection and lease lifecycle operations.

This module owns the database side of scheduling.  The public acquisition
orchestration may perform a bounded, read-only Proxmox refresh before entering
the existing lease transaction; Guacamole remains outside this boundary.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, NoReturn
from uuid import UUID, uuid4

from sqlalchemy import delete, insert, select
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.errors import AppError
from app.core.config import get_settings
from app.db.models import (
    AuditLog,
    GuacamoleLaunchClaim,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    GuacamoleRevokeOutbox,
    Hospital,
    ProxmoxStatus,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    RemoteSession,
    User,
    UserRole,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseAcquisition,
    WorkspaceLeaseReleaseRetry,
    WorkspaceLeaseRenewal,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
    WorkspacePool,
    WorkspaceReuseStatus,
)
from app.proxmox.provider import PROXMOX_CALL_TIMEOUT_MAX_SECONDS, ProxmoxProvider
from app.proxmox.service import refresh_workspace_instance

logger = logging.getLogger(__name__)

TERMINAL_LEASE_STATUSES = {
    WorkspaceLeaseStatus.RELEASED,
    WorkspaceLeaseStatus.FORCE_RELEASED,
    WorkspaceLeaseStatus.EXPIRED,
}
ALLOCATABLE_INSTANCE_STATUSES = {WorkspaceInstanceStatus.AVAILABLE}
PROTECTED_INSTANCE_STATUSES = {
    WorkspaceInstanceStatus.MAINTENANCE,
    WorkspaceInstanceStatus.OFFLINE,
    WorkspaceInstanceStatus.ERROR,
}
RENEWABLE_LEASE_STATUSES = {
    WorkspaceLeaseStatus.LEASED,
    WorkspaceLeaseStatus.IN_USE,
    WorkspaceLeaseStatus.DISCONNECTED,
}
ACQUISITION_ERROR_MESSAGES = {
    "REMOTE_ENVIRONMENT_NOT_FOUND": "Remote environment is not available",
    "WORKSPACE_POOL_INVALID": "Workspace pool is unavailable",
    "WORKSPACE_COMPATIBILITY_UNAVAILABLE": "Workspace pool compatibility is not configured",
    "WORKSPACE_INCOMPATIBLE": "No compatible workspace instance is configured",
    "WORKSPACE_BUSY": "No workspace instance is currently available",
    "VM_OFFLINE": "No workspace instance is currently available",
    "VM_EXTERNAL_STATUS_UNSAFE": "Workspace external status is not currently safe",
    "WORKSPACE_SESSION_INCONSISTENT": "Workspace session state requires administrator review",
    "LEASE_STORAGE_ERROR": "Lease storage is temporarily unavailable",
    "LEASE_ACQUISITION_IN_PROGRESS": "Lease acquisition is already being retried",
}
RETRYABLE_ACQUISITION_ERRORS = frozenset({"VM_EXTERNAL_STATUS_UNSAFE"})
ACQUISITION_RETRY_IN_PROGRESS = "LEASE_ACQUISITION_IN_PROGRESS"


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _audit(
    session: Session,
    *,
    actor_user_id: UUID | None,
    action: str,
    object_type: str,
    object_id: UUID | None,
    result: str = "SUCCESS",
    source_ip: str | None = None,
    summary: dict[str, Any] | None = None,
) -> None:
    session.add(
        AuditLog(
            actor_user_id=actor_user_id,
            action=action,
            object_type=object_type,
            object_id=object_id,
            result=result,
            source_ip=source_ip,
            change_summary=summary,
        )
    )


def _fail_with_audit(
    session: Session,
    *,
    actor_user_id: UUID,
    action: str,
    object_type: str,
    object_id: UUID | None,
    source_ip: str | None,
    error: AppError,
) -> NoReturn:
    session.rollback()
    _audit(
        session,
        actor_user_id=actor_user_id,
        action=action,
        object_type=object_type,
        object_id=object_id,
        result="FAILURE",
        source_ip=source_ip,
        summary={"error_code": error.code},
    )
    session.commit()
    raise error


def _hash_idempotency_key(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _acquisition_fingerprint(
    *, environment_id: UUID, duration_minutes: int, reason: str, ticket_no: str | None
) -> str:
    payload = {
        "duration_minutes": duration_minutes,
        "environment_id": str(environment_id),
        "reason": reason,
        "ticket_no": ticket_no,
    }
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return _hash_idempotency_key(canonical)


def _acquisition_error(record: WorkspaceLeaseAcquisition) -> AppError:
    code = record.result_error_code or "LEASE_ACQUISITION_IN_PROGRESS"
    status_code = record.result_status_code or 409
    message = ACQUISITION_ERROR_MESSAGES.get(code, "Lease acquisition did not complete")
    return AppError(code, message, status_code)


def _restore_retryable_acquisition(session: Session, acquisition_id: UUID) -> None:
    """Release a retry reservation if preflight failed unexpectedly."""

    session.rollback()
    record = session.scalar(
        select(WorkspaceLeaseAcquisition)
        .where(WorkspaceLeaseAcquisition.id == acquisition_id)
        .with_for_update()
    )
    if (
        record is None
        or record.lease_id is not None
        or record.result_error_code != ACQUISITION_RETRY_IN_PROGRESS
    ):
        session.rollback()
        return
    record.result_error_code = next(iter(RETRYABLE_ACQUISITION_ERRORS))
    record.result_status_code = 409
    session.commit()


def _is_acquisition_idempotency_conflict(error: IntegrityError) -> bool:
    message = f"{error.orig} {error.statement or ''}".lower()
    return "workspace_lease_acquisitions" in message and (
        "duplicate" in message or "unique" in message or "primary" in message
    )


def _active_sessions_on_instances(
    session: Session, instances: list[WorkspaceInstance]
) -> list[tuple[RemoteSession, WorkspaceLease]]:
    instance_ids = [instance.id for instance in instances]
    if not instance_ids:
        return []
    rows = session.execute(
        select(RemoteSession, WorkspaceLease)
        .join(WorkspaceLease, WorkspaceLease.id == RemoteSession.lease_id)
        .where(
            WorkspaceLease.workspace_instance_id.in_(instance_ids),
            RemoteSession.disconnected_at.is_(None),
        )
    )
    return [(row[0], row[1]) for row in rows]


def _reason_summary(reason: str | None) -> dict[str, Any]:
    normalized = (reason or "").strip()
    return {
        "reason_present": bool(normalized),
        "reason_length": len(normalized),
        "reason_sha256": hashlib.sha256(normalized.encode("utf-8")).hexdigest(),
    }


def _active_session_exists(session: Session, lease_id: UUID) -> bool:
    return (
        session.scalar(
            select(RemoteSession.id).where(
                RemoteSession.lease_id == lease_id,
                RemoteSession.disconnected_at.is_(None),
            )
        )
        is not None
    )


def _external_session_may_exist(session: Session, lease_id: UUID) -> bool:
    """Detect accepted handoffs whose connect event may still be in transit."""

    return _has_committed_handoff_claim(session, lease_id) or _has_connected_intent(
        session, lease_id
    )


def _has_committed_handoff_claim(session: Session, lease_id: UUID) -> bool:
    return (
        session.scalar(
            select(GuacamoleLaunchClaim.id)
            .where(
                GuacamoleLaunchClaim.lease_id == lease_id,
                GuacamoleLaunchClaim.state.in_(("COMMITTED", "CONSUMED")),
            )
            .limit(1)
        )
        is not None
    )


def _has_connected_intent(session: Session, lease_id: UUID) -> bool:
    return (
        session.scalar(
            select(GuacamoleLaunchIntent.id)
            .where(
                GuacamoleLaunchIntent.lease_id == lease_id,
                GuacamoleLaunchIntent.status == GuacamoleLaunchIntentStatus.CONNECTED,
            )
            .limit(1)
        )
        is not None
    )


def safe_no_session_release_eligible(
    session: Session,
    lease: WorkspaceLease,
    *,
    now: datetime | None = None,
    requested_at: datetime | None = None,
) -> bool:
    """Return whether a failed handoff may finish without a disconnect witness.

    This is intentionally narrower than ordinary release: the user must have
    requested disconnect, the bounded timeout must have elapsed, no backend
    session may be active, and no CONNECTED intent may exist.  It represents
    ``NO_SESSION_ESTABLISHED`` rather than pretending that a disconnect event
    was received.
    """

    requested_at = requested_at or lease.disconnect_requested_at
    if requested_at is None or _active_session_exists(session, lease.id):
        return False
    if _has_connected_intent(session, lease.id):
        return False
    current = now or _now()
    timeout = get_settings().guacamole_disconnect_alert_seconds
    return requested_at + timedelta(seconds=timeout) <= current


def _is_lease_slot_conflict(error: IntegrityError) -> bool:
    message = f"{error.orig} {error.statement or ''}".lower()
    return "workspace_lease_slots" in message and (
        "duplicate" in message or "unique" in message or "primary" in message
    )


def _replay_acquisition(
    session: Session,
    record: WorkspaceLeaseAcquisition,
    request_fingerprint: str,
) -> WorkspaceLease:
    if record.request_fingerprint != request_fingerprint:
        raise AppError(
            "LEASE_ACQUISITION_IDEMPOTENCY_KEY_REUSED",
            "Acquisition idempotency key was used with different parameters",
            status_code=409,
        )
    if record.lease_id is not None:
        lease = session.get(WorkspaceLease, record.lease_id)
        if lease is None:
            raise AppError("LEASE_STORAGE_ERROR", "Lease storage is temporarily unavailable", 503)
        session.commit()
        return lease
    raise _acquisition_error(record)


def _normalize_end(value: datetime) -> datetime:
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _environment_for_acquisition(session: Session, environment_id: UUID) -> RemoteEnvironment:
    environment = session.scalar(
        select(RemoteEnvironment)
        .join(Hospital, Hospital.id == RemoteEnvironment.hospital_id)
        .where(
            RemoteEnvironment.id == environment_id,
            RemoteEnvironment.status == RemoteEnvironmentStatus.ENABLED,
            Hospital.enabled.is_(True),
            Hospital.feishu_record_id.is_not(None),
        )
    )
    if environment is None:
        raise AppError(
            "REMOTE_ENVIRONMENT_NOT_FOUND", "Remote environment is not available", status_code=404
        )
    if environment.workspace_policy == WorkspacePolicy.POOL:
        pool = session.scalar(
            select(WorkspacePool).where(
                WorkspacePool.id == environment.workspace_pool_id, WorkspacePool.enabled.is_(True)
            )
        )
        if pool is None:
            raise AppError(
                "WORKSPACE_POOL_INVALID", "Workspace pool is unavailable", status_code=422
            )
        if not pool.compatibility_key:
            raise AppError(
                "WORKSPACE_COMPATIBILITY_UNAVAILABLE",
                "Workspace pool compatibility is not configured",
                status_code=422,
            )
    return environment


def _proxmox_status_is_allocatable(
    instance: WorkspaceInstance, *, now: datetime, max_age_seconds: int
) -> bool:
    """Fail closed unless a recent, successful RUNNING snapshot is present.

    This gate deliberately does not change the business state or release an
    existing lease.  A failed/unknown refresh remains visible as external
    evidence and only prevents a new acquisition from selecting the instance.
    """

    synced_at = instance.proxmox_last_synced_at
    if instance.proxmox_status != ProxmoxStatus.RUNNING or synced_at is None:
        return False
    if instance.proxmox_last_error_at is not None and instance.proxmox_last_error_at > synced_at:
        return False
    return synced_at >= now - timedelta(seconds=max_age_seconds)


def _candidate_instances(
    session: Session, environment: RemoteEnvironment, *, for_update: bool = True
) -> list[WorkspaceInstance]:
    query = select(WorkspaceInstance).where(
        WorkspaceInstance.status.in_(ALLOCATABLE_INSTANCE_STATUSES)
    )
    if environment.workspace_policy == WorkspacePolicy.DEDICATED:
        query = query.where(WorkspaceInstance.dedicated_environment_id == environment.id)
    else:
        query = (
            query.where(WorkspaceInstance.pool_id == environment.workspace_pool_id)
            .join(WorkspacePool, WorkspacePool.id == WorkspaceInstance.pool_id)
            .where(
                WorkspacePool.enabled.is_(True),
                WorkspacePool.compatibility_key.is_not(None),
                WorkspaceInstance.compatibility_key == WorkspacePool.compatibility_key,
                WorkspaceInstance.reuse_status == WorkspaceReuseStatus.READY,
            )
        )
    statement = query.order_by(WorkspaceInstance.id)
    # The row lock is part of the same transaction as lease and slot writes.
    if for_update:
        statement = statement.with_for_update()
    return list(session.scalars(statement).all())


def _snapshot_is_fresh(instance: WorkspaceInstance, *, now: datetime, max_age_seconds: int) -> bool:
    synced_at = instance.proxmox_last_synced_at
    return synced_at is not None and synced_at >= now - timedelta(seconds=max_age_seconds)


def _has_safe_candidate(
    session: Session,
    environment_id: UUID,
    *,
    now: datetime,
    max_age_seconds: int,
) -> bool:
    environment = _environment_for_acquisition(session, environment_id)
    return any(
        _proxmox_status_is_allocatable(
            instance,
            now=now,
            max_age_seconds=max_age_seconds,
        )
        for instance in _candidate_instances(session, environment, for_update=False)
    )


def acquire_lease_with_on_demand_refresh(
    session: Session,
    *,
    environment_id: UUID,
    user_id: UUID,
    duration_minutes: int | None = None,
    reason: str | None,
    idempotency_key: str,
    ticket_no: str | None = None,
    source_ip: str | None = None,
    provider: ProxmoxProvider,
) -> WorkspaceLease:
    """Refresh only missing/stale candidates before the normal lease transaction.

    Candidate discovery and all provider calls happen without a lease or
    instance lock.  The existing acquisition function remains the only code
    that creates the lease slot and re-checks every invariant transactionally.
    """

    settings = get_settings()
    refresh_deadline = time.monotonic() + settings.proxmox_refresh_budget_seconds
    normalized_key = idempotency_key.strip()
    retry_acquisition_id: UUID | None = None

    def persist_preflight_error(error: AppError) -> WorkspaceLease:
        return acquire_lease(
            session,
            environment_id=environment_id,
            user_id=user_id,
            duration_minutes=duration_minutes,
            reason=reason,
            idempotency_key=idempotency_key,
            ticket_no=ticket_no,
            source_ip=source_ip,
            _retry_acquisition_id=retry_acquisition_id,
            _preflight_error=error,
        )

    if normalized_key:
        existing = session.scalar(
            select(WorkspaceLeaseAcquisition)
            .where(
                WorkspaceLeaseAcquisition.user_id == user_id,
                WorkspaceLeaseAcquisition.idempotency_key_hash
                == _hash_idempotency_key(normalized_key),
            )
            .with_for_update()
        )
        if existing is not None:
            settings = get_settings()
            minutes = (
                settings.workspace_lease_ttl_seconds // 60
                if duration_minutes is None
                else duration_minutes
            )
            request_fingerprint = _acquisition_fingerprint(
                environment_id=environment_id,
                duration_minutes=minutes,
                reason=(reason or "").strip(),
                ticket_no=ticket_no,
            )
            if (
                existing.request_fingerprint == request_fingerprint
                and existing.lease_id is None
                and existing.result_error_code in RETRYABLE_ACQUISITION_ERRORS
            ):
                # Reserve the durable outcome before releasing the row lock.
                # A concurrent request will replay this fixed 409 instead of
                # starting a second provider refresh.  The original failure
                # remains represented by the audit log and is replaced only
                # by the next durable outcome of this same idempotent request.
                existing.result_error_code = ACQUISITION_RETRY_IN_PROGRESS
                existing.result_status_code = 409
                session.commit()
                retry_acquisition_id = existing.id
            else:
                session.rollback()
                return acquire_lease(
                    session,
                    environment_id=environment_id,
                    user_id=user_id,
                    duration_minutes=duration_minutes,
                    reason=reason,
                    idempotency_key=idempotency_key,
                    ticket_no=ticket_no,
                    source_ip=source_ip,
                )

    try:
        environment = _environment_for_acquisition(session, environment_id)
        now = _now()
        candidates = _candidate_instances(session, environment, for_update=False)
    except AppError as error:
        return persist_preflight_error(error)
    except Exception:
        if retry_acquisition_id is not None:
            _restore_retryable_acquisition(session, retry_acquisition_id)
        raise
    if any(
        _proxmox_status_is_allocatable(
            candidate,
            now=now,
            max_age_seconds=settings.proxmox_snapshot_max_age_seconds,
        )
        for candidate in candidates
    ):
        session.rollback()
        return acquire_lease(
            session,
            environment_id=environment_id,
            user_id=user_id,
            duration_minutes=duration_minutes,
            reason=reason,
            idempotency_key=idempotency_key,
            ticket_no=ticket_no,
            source_ip=source_ip,
            _retry_acquisition_id=retry_acquisition_id,
        )

    refresh_limit = 1 if environment.workspace_policy == WorkspacePolicy.DEDICATED else 2
    refresh_targets = [
        (candidate.id, candidate.proxmox_node, candidate.proxmox_vm_id)
        for candidate in candidates
        if not _snapshot_is_fresh(
            candidate,
            now=now,
            max_age_seconds=settings.proxmox_snapshot_max_age_seconds,
        )
    ][:refresh_limit]
    # End the read-only discovery transaction before any external I/O.
    session.rollback()
    try:
        for instance_id, _node, _vm_id in refresh_targets:
            if _has_safe_candidate(
                session,
                environment_id,
                now=_now(),
                max_age_seconds=settings.proxmox_snapshot_max_age_seconds,
            ):
                session.rollback()
                break
            if time.monotonic() >= refresh_deadline:
                break
            # The discovery query above starts a read-only transaction; close it
            # before waiting on the external provider as well.
            session.rollback()
            remaining_seconds = refresh_deadline - time.monotonic()
            if remaining_seconds <= 0:
                break
            try:
                refresh_workspace_instance(
                    session,
                    instance_id=instance_id,
                    actor_user_id=user_id,
                    provider=provider,
                    timeout_seconds=min(
                        remaining_seconds,
                        settings.proxmox_timeout_seconds,
                        PROXMOX_CALL_TIMEOUT_MAX_SECONDS,
                    ),
                    source_ip=source_ip,
                )
            except AppError:
                # Provider details are recorded by the refresh service.  Continue
                # to the next bounded pool candidate; acquisition remains
                # fail-closed if no safe candidate is observed.
                continue
    except AppError as error:
        return persist_preflight_error(error)
    except Exception:
        if retry_acquisition_id is not None:
            _restore_retryable_acquisition(session, retry_acquisition_id)
        raise

    return acquire_lease(
        session,
        environment_id=environment_id,
        user_id=user_id,
        duration_minutes=duration_minutes,
        reason=reason,
        idempotency_key=idempotency_key,
        ticket_no=ticket_no,
        source_ip=source_ip,
        _retry_acquisition_id=retry_acquisition_id,
    )


def _matching_instances(
    session: Session, environment: RemoteEnvironment
) -> list[WorkspaceInstance]:
    query = select(WorkspaceInstance)
    if environment.workspace_policy == WorkspacePolicy.DEDICATED:
        query = query.where(WorkspaceInstance.dedicated_environment_id == environment.id)
    else:
        query = (
            query.where(WorkspaceInstance.pool_id == environment.workspace_pool_id)
            .join(WorkspacePool, WorkspacePool.id == WorkspaceInstance.pool_id)
            .where(
                WorkspacePool.compatibility_key.is_not(None),
                WorkspaceInstance.compatibility_key == WorkspacePool.compatibility_key,
            )
        )
    return list(session.scalars(query).all())


def _free_instance(session: Session, instance: WorkspaceInstance) -> None:
    session.execute(
        delete(WorkspaceLeaseSlot).where(WorkspaceLeaseSlot.workspace_instance_id == instance.id)
    )
    if instance.pool_id is not None:
        # A pooled VM is never immediately reallocated after a lease ends.
        # Human-approved cleanup is represented separately from the runtime
        # status so the scheduler remains fail-closed.
        instance.reuse_status = WorkspaceReuseStatus.CLEANUP_REQUIRED
        if instance.status not in PROTECTED_INSTANCE_STATUSES:
            instance.status = WorkspaceInstanceStatus.MAINTENANCE
    elif instance.status not in PROTECTED_INSTANCE_STATUSES:
        instance.status = WorkspaceInstanceStatus.AVAILABLE


def instance_has_active_facts(session: Session, instance_id: UUID) -> bool:
    """Return whether a member has any fact that makes rebinding unsafe."""

    if (
        session.scalar(
            select(WorkspaceLeaseSlot.workspace_instance_id).where(
                WorkspaceLeaseSlot.workspace_instance_id == instance_id
            )
        )
        is not None
    ):
        return True
    if (
        session.scalar(
            select(RemoteSession.id)
            .join(WorkspaceLease, WorkspaceLease.id == RemoteSession.lease_id)
            .where(
                WorkspaceLease.workspace_instance_id == instance_id,
                RemoteSession.disconnected_at.is_(None),
            )
        )
        is not None
    ):
        return True
    if (
        session.scalar(
            select(GuacamoleLaunchIntent.id)
            .join(WorkspaceLease, WorkspaceLease.id == GuacamoleLaunchIntent.lease_id)
            .where(
                WorkspaceLease.workspace_instance_id == instance_id,
                GuacamoleLaunchIntent.status.in_(
                    (GuacamoleLaunchIntentStatus.PENDING, GuacamoleLaunchIntentStatus.CONNECTED)
                ),
            )
        )
        is not None
    ):
        return True
    return (
        session.scalar(
            select(GuacamoleLaunchClaim.id)
            .join(WorkspaceLease, WorkspaceLease.id == GuacamoleLaunchClaim.lease_id)
            .where(
                WorkspaceLease.workspace_instance_id == instance_id,
                GuacamoleLaunchClaim.state.in_(("COMMITTED", "CONSUMED")),
            )
        )
        is not None
    )


def verify_workspace_reuse(
    session: Session,
    *,
    instance_id: UUID,
    actor_user_id: UUID,
    idempotency_key: str,
    source_ip: str | None = None,
) -> WorkspaceInstance:
    """Record a human cleanup confirmation and make a member allocatable.

    This operation only records an approval; it deliberately never invokes
    Proxmox, Guest Agent, VPN, browser, or hospital-system cleanup.
    """

    key_hash = _hash_idempotency_key(idempotency_key.strip())
    instance = session.scalar(
        select(WorkspaceInstance).where(WorkspaceInstance.id == instance_id).with_for_update()
    )
    if instance is None:
        raise AppError("WORKSPACE_NOT_FOUND", "Workspace instance not found", status_code=404)
    if instance.reuse_verification_key_hash == key_hash and instance.reuse_verified_at is not None:
        return instance
    if instance_has_active_facts(session, instance.id):
        raise AppError(
            "WORKSPACE_IN_USE",
            "Workspace instance has active lease or remote-session facts",
            status_code=409,
        )
    if not instance.proxmox_node or instance.proxmox_vm_id is None:
        raise AppError(
            "WORKSPACE_CONFIGURATION_INCOMPLETE",
            "Workspace instance Proxmox configuration is incomplete",
            status_code=422,
        )
    if instance.pool_id is not None:
        pool = session.get(WorkspacePool, instance.pool_id)
        if (
            pool is None
            or not pool.compatibility_key
            or instance.compatibility_key != pool.compatibility_key
        ):
            raise AppError(
                "WORKSPACE_COMPATIBILITY_INVALID",
                "Workspace instance compatibility does not match its pool",
                status_code=422,
            )
    if not _proxmox_status_is_allocatable(
        instance,
        now=_now(),
        max_age_seconds=get_settings().proxmox_snapshot_max_age_seconds,
    ):
        raise AppError(
            "VM_EXTERNAL_STATUS_UNSAFE",
            "Workspace external status is not currently safe",
            status_code=409,
        )
    now = _now()
    instance.reuse_status = WorkspaceReuseStatus.READY
    instance.status = WorkspaceInstanceStatus.AVAILABLE
    instance.reuse_verified_at = now
    instance.reuse_verified_by = actor_user_id
    instance.reuse_verification_key_hash = key_hash
    _audit(
        session,
        actor_user_id=actor_user_id,
        action="WORKSPACE_REUSE_VERIFIED",
        object_type="WORKSPACE_INSTANCE",
        object_id=instance.id,
        source_ip=source_ip,
        summary={"reuse_status": WorkspaceReuseStatus.READY.value},
    )
    session.commit()
    return instance


def acquire_lease(
    session: Session,
    *,
    environment_id: UUID,
    user_id: UUID,
    duration_minutes: int | None = None,
    reason: str | None,
    idempotency_key: str,
    ticket_no: str | None = None,
    source_ip: str | None = None,
    _retry_acquisition_id: UUID | None = None,
    _preflight_error: AppError | None = None,
) -> WorkspaceLease:
    """Acquire one candidate in one DB transaction, including its slot."""

    now = _now()
    settings = get_settings()
    minutes = (
        settings.workspace_lease_ttl_seconds // 60 if duration_minutes is None else duration_minutes
    )
    acquisition_record: WorkspaceLeaseAcquisition | None = None
    acquisition_record_new = False
    acquisition_outcome_committed = False
    pending_inconsistency_audits: list[tuple[UUID, dict[str, Any]]] = []
    try:
        reason = (reason or "").strip()
        if not reason:
            raise AppError("LEASE_REASON_REQUIRED", "Lease reason is required", status_code=422)
        idempotency_key = idempotency_key.strip()
        if not idempotency_key:
            raise AppError(
                "LEASE_IDEMPOTENCY_KEY_REQUIRED",
                "Acquisition idempotency key is required",
                status_code=422,
            )
        if minutes < 1 or minutes * 60 > settings.workspace_renewal_max_seconds:
            raise AppError("LEASE_DURATION_INVALID", "Lease duration is invalid", status_code=422)
        key_hash = _hash_idempotency_key(idempotency_key)
        request_fingerprint = _acquisition_fingerprint(
            environment_id=environment_id,
            duration_minutes=minutes,
            reason=reason,
            ticket_no=ticket_no,
        )
        acquisition_record = session.scalar(
            select(WorkspaceLeaseAcquisition)
            .where(
                WorkspaceLeaseAcquisition.user_id == user_id,
                WorkspaceLeaseAcquisition.idempotency_key_hash == key_hash,
            )
            .with_for_update()
        )
        if acquisition_record is not None:
            if (
                _retry_acquisition_id is None
                or acquisition_record.id != _retry_acquisition_id
                or acquisition_record.result_error_code != ACQUISITION_RETRY_IN_PROGRESS
            ):
                return _replay_acquisition(session, acquisition_record, request_fingerprint)
            if acquisition_record.request_fingerprint != request_fingerprint:
                return _replay_acquisition(session, acquisition_record, request_fingerprint)
            acquisition_record_new = True
        elif _retry_acquisition_id is not None:
            raise AppError(
                "LEASE_STORAGE_ERROR", "Lease storage is temporarily unavailable", status_code=503
            )
        else:
            acquisition_record = WorkspaceLeaseAcquisition(
                user_id=user_id,
                idempotency_key_hash=key_hash,
                request_fingerprint=request_fingerprint,
            )
            session.add(acquisition_record)
            try:
                session.flush()
            except IntegrityError as exc:
                if not _is_acquisition_idempotency_conflict(exc):
                    raise
                session.rollback()
                existing = session.scalar(
                    select(WorkspaceLeaseAcquisition)
                    .where(
                        WorkspaceLeaseAcquisition.user_id == user_id,
                        WorkspaceLeaseAcquisition.idempotency_key_hash == key_hash,
                    )
                    .with_for_update()
                )
                if existing is None:
                    raise AppError(
                        "LEASE_STORAGE_ERROR", "Lease storage is temporarily unavailable", 503
                    ) from exc
                return _replay_acquisition(session, existing, request_fingerprint)
            acquisition_record_new = True
        if _preflight_error is not None:
            raise _preflight_error
        environment = _environment_for_acquisition(session, environment_id)
        candidates = _candidate_instances(session, environment)
        instances_by_id = {candidate.id: candidate for candidate in candidates}
        orphan_sessions = _active_sessions_on_instances(session, candidates)
        if orphan_sessions:
            inconsistent: dict[UUID, dict[str, Any]] = {}
            for remote_session, lease in orphan_sessions:
                summary = inconsistent.setdefault(
                    lease.workspace_instance_id,
                    {
                        "reason": "active_remote_session_on_available_instance",
                        "lease_ids": [],
                        "lease_statuses": [],
                        "remote_session_ids": [],
                    },
                )
                summary["lease_ids"].append(str(lease.id))
                summary["lease_statuses"].append(lease.status.value)
                summary["remote_session_ids"].append(str(remote_session.id))
            for instance_id, summary in inconsistent.items():
                instance = instances_by_id[instance_id]
                instance.status = WorkspaceInstanceStatus.ERROR
                pending_inconsistency_audits.append((instance_id, summary))
            raise AppError(
                "WORKSPACE_SESSION_INCONSISTENT",
                "Workspace session state requires administrator review",
                status_code=409,
            )
        safe_candidates = [
            candidate
            for candidate in candidates
            if _proxmox_status_is_allocatable(
                candidate,
                now=now,
                max_age_seconds=settings.proxmox_snapshot_max_age_seconds,
            )
        ]
        selected = None
        for candidate in safe_candidates:
            if (
                session.scalar(
                    select(WorkspaceLeaseSlot.workspace_instance_id).where(
                        WorkspaceLeaseSlot.workspace_instance_id == candidate.id
                    )
                )
                is None
            ):
                selected = candidate
                break
        if selected is None:
            if candidates and not safe_candidates:
                raise AppError(
                    "VM_EXTERNAL_STATUS_UNSAFE",
                    "Workspace external status is not currently safe",
                    status_code=409,
                )
            matching = _matching_instances(session, environment)
            if not matching:
                error = AppError(
                    "WORKSPACE_INCOMPATIBLE",
                    "No compatible workspace instance is configured",
                    status_code=409,
                )
            else:
                code = (
                    "VM_OFFLINE"
                    if all(item.status == WorkspaceInstanceStatus.OFFLINE for item in matching)
                    else "WORKSPACE_BUSY"
                )
                error = AppError(
                    code, "No workspace instance is currently available", status_code=409
                )
            raise error

        lease = WorkspaceLease(
            workspace_instance_id=selected.id,
            remote_environment_id=environment.id,
            user_id=user_id,
            status=WorkspaceLeaseStatus.LEASED,
            reason=reason,
            ticket_no=ticket_no,
            started_at=now,
            expected_end_at=now + timedelta(minutes=minutes),
            last_activity_at=now,
        )
        try:
            with session.begin_nested():
                session.add(lease)
                session.flush()
                selected.status = WorkspaceInstanceStatus.LEASED
                session.add(
                    WorkspaceLeaseSlot(workspace_instance_id=selected.id, lease_id=lease.id)
                )
                session.flush()
        except IntegrityError as exc:
            is_slot_conflict = _is_lease_slot_conflict(exc)
            error_code = "WORKSPACE_BUSY" if is_slot_conflict else "LEASE_STORAGE_ERROR"
            status_code = 409 if is_slot_conflict else 503
            error = AppError(
                error_code,
                (
                    "No workspace instance is currently available"
                    if is_slot_conflict
                    else "Lease storage is temporarily unavailable"
                ),
                status_code,
            )
            acquisition_record.result_error_code = error.code
            acquisition_record.result_status_code = error.status_code
            _audit(
                session,
                actor_user_id=user_id,
                action="LEASE_ACQUIRE_FAILED",
                object_type="REMOTE_ENVIRONMENT",
                object_id=environment_id,
                result="FAILURE",
                source_ip=source_ip,
                summary={"error_code": error.code, "slot_conflict": is_slot_conflict},
            )
            session.commit()
            acquisition_outcome_committed = True
            raise error from exc
        acquisition_record.lease_id = lease.id
        _audit(
            session,
            actor_user_id=user_id,
            action="LEASE_ACQUIRED",
            object_type="WORKSPACE_LEASE",
            object_id=lease.id,
            source_ip=source_ip,
            summary={
                "workspace_instance_id": str(selected.id),
                "remote_environment_id": str(environment.id),
            },
        )
        session.commit()
        return lease
    except AppError as error:
        if acquisition_outcome_committed:
            raise
        if acquisition_record_new and acquisition_record is not None:
            for instance_id, summary in pending_inconsistency_audits:
                _audit(
                    session,
                    actor_user_id=user_id,
                    action="WORKSPACE_SESSION_INCONSISTENT",
                    object_type="WORKSPACE_INSTANCE",
                    object_id=instance_id,
                    result="FAILURE",
                    source_ip=source_ip,
                    summary=summary,
                )
            acquisition_record.result_error_code = error.code
            acquisition_record.result_status_code = error.status_code
            _audit(
                session,
                actor_user_id=user_id,
                action="LEASE_ACQUIRE_FAILED",
                object_type="REMOTE_ENVIRONMENT",
                object_id=environment_id,
                result="FAILURE",
                source_ip=source_ip,
                summary={"error_code": error.code},
            )
            session.commit()
            raise
        _fail_with_audit(
            session,
            actor_user_id=user_id,
            action="LEASE_ACQUIRE_FAILED",
            object_type="REMOTE_ENVIRONMENT",
            object_id=environment_id,
            source_ip=source_ip,
            error=error,
        )
        raise AssertionError("unreachable") from error
    except IntegrityError as exc:
        if _retry_acquisition_id is not None:
            _restore_retryable_acquisition(session, _retry_acquisition_id)
        else:
            session.rollback()
        is_slot_conflict = _is_lease_slot_conflict(exc)
        error_code = "WORKSPACE_BUSY" if is_slot_conflict else "LEASE_STORAGE_ERROR"
        status_code = 409 if is_slot_conflict else 503
        _audit(
            session,
            actor_user_id=user_id,
            action="LEASE_ACQUIRE_FAILED",
            object_type="REMOTE_ENVIRONMENT",
            object_id=environment_id,
            result="FAILURE",
            source_ip=source_ip,
            summary={"error_code": error_code, "slot_conflict": is_slot_conflict},
        )
        session.commit()
        message = (
            "No workspace instance is currently available"
            if is_slot_conflict
            else "Lease storage is temporarily unavailable"
        )
        raise AppError(error_code, message, status_code) from exc
    except Exception:
        if _retry_acquisition_id is not None:
            _restore_retryable_acquisition(session, _retry_acquisition_id)
        raise


def _locked_lease(session: Session, lease_id: UUID) -> WorkspaceLease:
    lease = session.scalar(
        select(WorkspaceLease).where(WorkspaceLease.id == lease_id).with_for_update()
    )
    if lease is None:
        raise AppError("LEASE_NOT_FOUND", "Lease not found", status_code=404)
    # Lock the instance before changing its state or slot.
    instance = session.scalar(
        select(WorkspaceInstance)
        .where(WorkspaceInstance.id == lease.workspace_instance_id)
        .with_for_update()
    )
    if instance is None:
        raise AppError("WORKSPACE_NOT_FOUND", "Workspace instance not found", status_code=404)
    return lease


def renew_lease(
    session: Session,
    *,
    lease_id: UUID,
    user_id: UUID,
    duration_minutes: int,
    idempotency_key: str,
    expected_end_at: datetime | None = None,
    source_ip: str | None = None,
) -> WorkspaceLease:
    try:
        lease = _locked_lease(session, lease_id)
        if lease.user_id != user_id:
            raise AppError("LEASE_FORBIDDEN", "Lease belongs to another user", status_code=403)
        idempotency_key = idempotency_key.strip()
        if not idempotency_key:
            raise AppError(
                "LEASE_IDEMPOTENCY_KEY_REQUIRED",
                "Renewal idempotency key is required",
                status_code=422,
            )
        key_hash = _hash_idempotency_key(idempotency_key)
        existing = session.scalar(
            select(WorkspaceLeaseRenewal)
            .where(
                WorkspaceLeaseRenewal.lease_id == lease.id,
                WorkspaceLeaseRenewal.idempotency_key_hash == key_hash,
            )
            .with_for_update()
        )
        requested_end = _normalize_end(expected_end_at) if expected_end_at is not None else None
        if existing is not None:
            if (
                existing.requested_duration_minutes != duration_minutes
                or existing.requested_end_at != requested_end
            ):
                raise AppError(
                    "LEASE_IDEMPOTENCY_KEY_REUSED",
                    "Renewal idempotency key was used with different parameters",
                    status_code=409,
                )
            session.commit()
            return lease
        if lease.status in TERMINAL_LEASE_STATUSES:
            raise AppError("LEASE_NOT_ACTIVE", "Lease is no longer active", status_code=409)
        if lease.status not in {
            WorkspaceLeaseStatus.LEASED,
            WorkspaceLeaseStatus.IN_USE,
            WorkspaceLeaseStatus.DISCONNECTED,
        }:
            raise AppError(
                "LEASE_STATE_CONFLICT", "Lease cannot be renewed in its current state", 409
            )
        settings = get_settings()
        if duration_minutes < 1 or duration_minutes * 60 > settings.workspace_renewal_max_seconds:
            raise AppError("LEASE_DURATION_INVALID", "Lease duration is invalid", status_code=422)
        now = _now()
        if expected_end_at is not None:
            assert requested_end is not None
            if requested_end <= now or requested_end > now + timedelta(
                seconds=settings.workspace_renewal_max_seconds
            ):
                raise AppError(
                    "LEASE_DURATION_INVALID", "Lease end time is invalid", status_code=422
                )
            # An absolute end time makes safe retries idempotent.
            lease.expected_end_at = max(lease.expected_end_at, requested_end)
        else:
            lease.expected_end_at = max(lease.expected_end_at, now) + timedelta(
                minutes=duration_minutes
            )
        lease.last_activity_at = now
        lease.version += 1
        session.add(
            WorkspaceLeaseRenewal(
                lease_id=lease.id,
                idempotency_key_hash=key_hash,
                requested_duration_minutes=duration_minutes,
                requested_end_at=requested_end,
                result_expected_end_at=lease.expected_end_at,
                result_version=lease.version,
            )
        )
        _audit(
            session,
            actor_user_id=user_id,
            action="LEASE_RENEWED",
            object_type="WORKSPACE_LEASE",
            object_id=lease.id,
            source_ip=source_ip,
            summary={"status": lease.status.value, "idempotency_key_hash": key_hash},
        )
        session.commit()
        return lease
    except AppError as error:
        _fail_with_audit(
            session,
            actor_user_id=user_id,
            action="LEASE_RENEW_FAILED",
            object_type="WORKSPACE_LEASE",
            object_id=lease_id,
            source_ip=source_ip,
            error=error,
        )
        raise AssertionError("unreachable") from error


def release_lease(
    session: Session,
    *,
    lease_id: UUID,
    user_id: UUID,
    force: bool = False,
    release_reason: str | None = None,
    source_ip: str | None = None,
) -> WorkspaceLease:
    try:
        lease = _locked_lease(session, lease_id)
        if force:
            actor = session.get(User, user_id)
            if actor is None or actor.role != UserRole.ADMIN:
                raise AppError("FORBIDDEN", "Administrator permission required", status_code=403)
        if not force and lease.user_id != user_id:
            raise AppError("LEASE_FORBIDDEN", "Lease belongs to another user", status_code=403)
        if lease.status in TERMINAL_LEASE_STATUSES:
            return lease
        if lease.status == WorkspaceLeaseStatus.RELEASING:
            return lease
        failed_handoff_no_session = (
            not force
            and lease.status == WorkspaceLeaseStatus.LEASED
            and lease.disconnect_requested_at is None
            and _has_committed_handoff_claim(session, lease.id)
            and not _active_session_exists(session, lease.id)
            and not _has_connected_intent(session, lease.id)
        )
        if (
            not force
            and lease.status == WorkspaceLeaseStatus.IN_USE
            and not safe_no_session_release_eligible(session, lease)
            and not failed_handoff_no_session
        ):
            raise AppError(
                "LEASE_DISCONNECT_REQUIRED",
                "Disconnect the active remote session before releasing the lease",
                status_code=409,
            )
        if force and not (release_reason or "").strip():
            raise AppError(
                "LEASE_RELEASE_REASON_REQUIRED",
                "Force release reason is required",
                status_code=422,
            )
        if lease.status not in RENEWABLE_LEASE_STATUSES:
            raise AppError(
                "LEASE_STATE_CONFLICT", "Lease cannot be released in its current state", 409
            )
        instance = session.get(WorkspaceInstance, lease.workspace_instance_id)
        assert instance is not None
        previous_status = lease.status
        now = _now()
        if failed_handoff_no_session:
            # A consumed handoff with no CONNECTED fact never exposed a user
            # tunnel, so the ordinary release action starts the same bounded
            # no-session safety clock without inventing a disconnect witness.
            lease.disconnect_requested_at = now
        lease.release_reason = release_reason or (
            "admin_force_release" if force else "user_release"
        )
        revoke_reason = "FORCE_RELEASED" if force else "LEASE_RELEASED"
        lease.force_release_requested = force
        lease.last_activity_at = now
        lease.version += 1
        # The version increment is the release fence.  Revoke rows discovered
        # during this transition are marked with this generation so unrelated
        # historical housekeeping cannot hold the new release hostage.
        lease.release_generation = lease.version
        active_session = _active_session_exists(session, lease.id)
        external_session_may_exist = active_session or _external_session_may_exist(
            session, lease.id
        )
        if not force:
            from app.guacamole.service import has_pending_launch_claims

            if has_pending_launch_claims(session, lease.id):
                raise AppError(
                    "LEASE_STATE_CONFLICT",
                    "Lease has an unconsumed Guacamole launch claim",
                    status_code=409,
                )
        if force:
            from app.guacamole.service import cancel_guacamole_facts

            cancel_guacamole_facts(
                session,
                lease_id=lease.id,
                reason=revoke_reason,
                cancel_connected=True,
                preserve_committed_handoff=external_session_may_exist,
                required_for_release=True,
                release_generation=lease.release_generation,
            )
        elif external_session_may_exist:
            from app.guacamole.service import cancel_guacamole_facts

            cancel_guacamole_facts(
                session,
                lease_id=lease.id,
                reason=revoke_reason,
                cancel_connected=True,
                preserve_committed_handoff=True,
                required_for_release=True,
                release_generation=lease.release_generation,
            )
        if external_session_may_exist:
            lease.status = WorkspaceLeaseStatus.RELEASING
            instance.status = WorkspaceInstanceStatus.RELEASING
            action = "LEASE_FORCE_RELEASE_REQUESTED" if force else "LEASE_RELEASE_REQUESTED"
            summary = {
                "from_status": previous_status.value,
                "workspace_instance_id": str(instance.id),
                "remote_environment_id": str(lease.remote_environment_id),
                "owner_user_id": str(lease.user_id),
                "active_session": True,
                "force_requested": force,
                **_reason_summary(lease.release_reason),
            }
        else:
            lease.status = WorkspaceLeaseStatus.RELEASING
            instance.status = WorkspaceInstanceStatus.RELEASING
            lease.released_at = now
            lease.status = (
                WorkspaceLeaseStatus.FORCE_RELEASED if force else WorkspaceLeaseStatus.RELEASED
            )
            _free_instance(session, instance)
            from app.guacamole.service import cancel_guacamole_facts

            cancel_guacamole_facts(
                session,
                lease_id=lease.id,
                reason=revoke_reason,
                cancel_connected=True,
            )
            action = "LEASE_FORCE_RELEASED" if force else "LEASE_RELEASED"
            summary = {
                "from_status": previous_status.value,
                "workspace_instance_id": str(instance.id),
                "remote_environment_id": str(lease.remote_environment_id),
                "owner_user_id": str(lease.user_id),
                "active_session": False,
                "force_requested": force,
                **_reason_summary(lease.release_reason),
            }
        _audit(
            session,
            actor_user_id=user_id,
            action=action,
            object_type="WORKSPACE_LEASE",
            object_id=lease.id,
            source_ip=source_ip,
            summary=summary,
        )
        session.commit()
        return lease
    except AppError as error:
        _fail_with_audit(
            session,
            actor_user_id=user_id,
            action="LEASE_RELEASE_FAILED",
            object_type="WORKSPACE_LEASE",
            object_id=lease_id,
            source_ip=source_ip,
            error=error,
        )
        raise AssertionError("unreachable") from error


def disconnect_lease(
    session: Session,
    *,
    lease_id: UUID,
    user_id: UUID,
    idempotency_key: str,
    source_ip: str | None = None,
) -> WorkspaceLease:
    """Request a user-owned tunnel close while retaining the lease.

    The request only queues a controlled Gateway revoke.  The lease remains
    ``IN_USE`` until the authenticated Guacamole disconnect event is persisted;
    that positive witness is the sole transition to ``DISCONNECTED``.
    """

    try:
        lease = _locked_lease(session, lease_id)
        if lease.user_id != user_id:
            raise AppError("LEASE_FORBIDDEN", "Lease belongs to another user", status_code=403)
        normalized_key = idempotency_key.strip()
        if not normalized_key:
            raise AppError(
                "LEASE_IDEMPOTENCY_KEY_REQUIRED",
                "Disconnect idempotency key is required",
                status_code=422,
            )
        key_hash = _hash_idempotency_key(normalized_key)
        if lease.disconnect_requested_at is not None:
            if lease.disconnect_request_key_hash != key_hash:
                raise AppError(
                    "LEASE_DISCONNECT_IN_PROGRESS",
                    "A disconnect request is already in progress",
                    status_code=409,
                )
            session.commit()
            return lease
        if lease.status in TERMINAL_LEASE_STATUSES:
            session.commit()
            return lease
        if lease.status == WorkspaceLeaseStatus.DISCONNECTED:
            # A repeated click after a witnessed disconnect is a safe no-op.
            lease.disconnect_request_key_hash = key_hash
            session.commit()
            return lease
        if lease.status != WorkspaceLeaseStatus.IN_USE:
            raise AppError(
                "LEASE_SESSION_NOT_ACTIVE",
                "Lease does not have an active remote session",
                status_code=409,
            )
        active_session_exists = _active_session_exists(session, lease.id)
        if not active_session_exists and not (
            _has_committed_handoff_claim(session, lease.id)
            and not _has_connected_intent(session, lease.id)
        ):
            raise AppError(
                "WORKSPACE_SESSION_INCONSISTENT",
                "Workspace session state requires administrator review",
                status_code=409,
            )

        now = _now()
        lease.disconnect_requested_at = now
        lease.disconnect_request_key_hash = key_hash
        lease.last_activity_at = now
        lease.version += 1
        from app.guacamole.service import cancel_guacamole_facts

        cancel_guacamole_facts(
            session,
            lease_id=lease.id,
            reason="USER_DISCONNECT",
            cancel_connected=True,
            preserve_committed_handoff=not active_session_exists,
        )
        _audit(
            session,
            actor_user_id=user_id,
            action="LEASE_DISCONNECT_REQUESTED",
            object_type="WORKSPACE_LEASE",
            object_id=lease.id,
            source_ip=source_ip,
            summary={
                "status": lease.status.value,
                "idempotency_key_hash": key_hash,
                "workspace_instance_id": str(lease.workspace_instance_id),
            },
        )
        session.commit()
        return lease
    except AppError as error:
        _fail_with_audit(
            session,
            actor_user_id=user_id,
            action="LEASE_DISCONNECT_FAILED",
            object_type="WORKSPACE_LEASE",
            object_id=lease_id,
            source_ip=source_ip,
            error=error,
        )
        raise AssertionError("unreachable") from error


def compensate_unreturned_acceptance_lease(
    session: Session,
    *,
    lease_id: UUID,
    user_id: UUID,
    error_code: str,
    source_ip: str | None = None,
) -> WorkspaceLease:
    """Release a lease whose acceptance launch failed before handoff.

    The browser never received a lease/reference, so the normal user release
    path is unavailable.  Close any database session defensively, expire all
    Guacamole facts, queue durable revokes, free the slot, and record one
    explicit compensation audit in a single transaction.  Replays remain
    safe and cannot recreate occupancy.
    """

    try:
        lease = _locked_lease(session, lease_id)
        if lease.user_id != user_id:
            raise AppError("LEASE_FORBIDDEN", "Lease belongs to another user", 403)
        instance = session.get(WorkspaceInstance, lease.workspace_instance_id)
        if instance is None:
            raise AppError("WORKSPACE_NOT_FOUND", "Workspace instance not found", 404)

        now = _now()
        previous_status = lease.status
        active_sessions = list(
            session.scalars(
                select(RemoteSession)
                .where(
                    RemoteSession.lease_id == lease.id,
                    RemoteSession.disconnected_at.is_(None),
                )
                .with_for_update()
            ).all()
        )
        for remote_session in active_sessions:
            remote_session.disconnected_at = now
            remote_session.disconnect_reason = "P2_003E_LAUNCH_COMPENSATED"

        from app.guacamole.service import cancel_guacamole_facts

        cancel_guacamole_facts(
            session,
            lease_id=lease.id,
            reason="P2_003E_LAUNCH_COMPENSATED",
            cancel_connected=True,
        )
        lease.status = WorkspaceLeaseStatus.RELEASED
        lease.release_reason = "p2_003e_launch_failed_before_handoff"
        lease.released_at = lease.released_at or now
        lease.last_activity_at = now
        lease.version += 1
        _free_instance(session, instance)
        _audit(
            session,
            actor_user_id=user_id,
            action="P2_003E_LAUNCH_COMPENSATED",
            object_type="WORKSPACE_LEASE",
            object_id=lease.id,
            source_ip=source_ip,
            summary={
                "error_code": error_code,
                "from_status": previous_status.value,
                "workspace_instance_id": str(instance.id),
                "active_sessions_closed": len(active_sessions),
            },
        )
        session.commit()
        return lease
    except Exception as error:
        session.rollback()
        stable_error = AppError(
            "P2_003E_LAUNCH_COMPENSATION_FAILED",
            "Acceptance launch cleanup requires administrator review",
            503,
        )
        try:
            _audit(
                session,
                actor_user_id=user_id,
                action="P2_003E_LAUNCH_COMPENSATION_FAILED",
                object_type="WORKSPACE_LEASE",
                object_id=lease_id,
                source_ip=source_ip,
                result="FAILURE",
                summary={"error_code": stable_error.code},
            )
            session.commit()
        except Exception:
            session.rollback()
        raise stable_error from error


def complete_release(
    session: Session,
    lease_id: UUID,
    *,
    actor_user_id: UUID | None = None,
    source_ip: str | None = None,
    without_disconnect_witness: bool = False,
    no_session_started_at: datetime | None = None,
) -> WorkspaceLease:
    """Finish a RELEASING lease after the external session is gone.

    ``without_disconnect_witness`` is reserved for the bounded
    ``NO_SESSION_ESTABLISHED`` path and must never be used for a lease with an
    active RemoteSession or CONNECTED intent.
    """

    lease = _locked_lease(session, lease_id)
    if lease.status in TERMINAL_LEASE_STATUSES:
        return lease
    if lease.status != WorkspaceLeaseStatus.RELEASING:
        raise AppError("LEASE_STATE_CONFLICT", "Lease is not waiting for release", status_code=409)
    revoke_query = select(GuacamoleRevokeOutbox.status).where(
        GuacamoleRevokeOutbox.lease_id == lease.id
    )
    if lease.release_generation is not None:
        revoke_query = revoke_query.where(
            GuacamoleRevokeOutbox.required_for_release.is_(True),
            GuacamoleRevokeOutbox.release_generation == lease.release_generation,
        )
    revoke_statuses = list(session.scalars(revoke_query).all())
    if not revoke_statuses:
        if lease.release_generation is not None or without_disconnect_witness:
            raise AppError(
                "GUACAMOLE_REVOKE_PENDING",
                "Remote session revocation is still pending",
                status_code=409,
            )
    elif not all(status == "SUCCEEDED" for status in revoke_statuses):
        raise AppError(
            "GUACAMOLE_REVOKE_PENDING",
            "Remote session revocation is still pending",
            status_code=409,
        )
    if _active_session_exists(session, lease.id):
        raise AppError(
            "LEASE_SESSIONS_ACTIVE", "Lease still has an active remote session", status_code=409
        )
    if without_disconnect_witness and not safe_no_session_release_eligible(
        session,
        lease,
        requested_at=no_session_started_at,
    ):
        raise AppError(
            "LEASE_DISCONNECT_WITNESS_REQUIRED",
            "A disconnect witness or safe no-session timeout is required",
            status_code=409,
        )
    instance = session.get(WorkspaceInstance, lease.workspace_instance_id)
    assert instance is not None
    previous_status = lease.status
    now = _now()
    lease.status = (
        WorkspaceLeaseStatus.FORCE_RELEASED
        if lease.force_release_requested
        else WorkspaceLeaseStatus.RELEASED
    )
    lease.released_at = now
    lease.last_activity_at = now
    lease.version += 1
    _free_instance(session, instance)
    from app.guacamole.service import cancel_guacamole_facts

    cancel_guacamole_facts(
        session,
        lease_id=lease.id,
        reason=("FORCE_RELEASED" if lease.force_release_requested else "LEASE_RELEASED"),
        cancel_connected=True,
    )
    _audit(
        session,
        actor_user_id=actor_user_id,
        action=(
            "LEASE_NO_SESSION_RELEASED"
            if without_disconnect_witness
            else ("LEASE_FORCE_RELEASED" if lease.force_release_requested else "LEASE_RELEASED")
        ),
        object_type="WORKSPACE_LEASE",
        object_id=lease.id,
        source_ip=source_ip,
        summary={
            "from_status": previous_status.value,
            "workspace_instance_id": str(instance.id),
            "remote_environment_id": str(lease.remote_environment_id),
            "owner_user_id": str(lease.user_id),
            "active_session": False,
            "force_requested": lease.force_release_requested,
            "disconnect_witness": not without_disconnect_witness,
            "no_session_established": without_disconnect_witness,
            **_reason_summary(lease.release_reason),
        },
    )
    session.commit()
    return lease


def force_release_revoke_delivered(session: Session, lease_id: UUID) -> bool:
    """Require durable Gateway acknowledgement before freeing a force-released slot."""

    lease = session.get(WorkspaceLease, lease_id)
    if lease is None:
        return False
    revoke_query = select(GuacamoleRevokeOutbox.status).where(
        GuacamoleRevokeOutbox.lease_id == lease_id
    )
    if lease.release_generation is not None:
        revoke_query = revoke_query.where(
            GuacamoleRevokeOutbox.required_for_release.is_(True),
            GuacamoleRevokeOutbox.release_generation == lease.release_generation,
        )
    statuses = list(session.scalars(revoke_query).all())
    return bool(statuses) and all(status == "SUCCEEDED" for status in statuses)


def release_recovery_diagnostics(session: Session, lease_id: UUID) -> dict[str, object]:
    """Return fixed, de-identified release-fence diagnostics for administrators."""

    lease = session.get(WorkspaceLease, lease_id)
    if lease is None:
        raise AppError("LEASE_NOT_FOUND", "Workspace lease not found", status_code=404)
    query = select(GuacamoleRevokeOutbox).where(GuacamoleRevokeOutbox.lease_id == lease.id)
    if lease.release_generation is not None:
        query = query.where(
            GuacamoleRevokeOutbox.required_for_release.is_(True),
            GuacamoleRevokeOutbox.release_generation == lease.release_generation,
        )
    rows = list(session.scalars(query).all())
    required_count = len(rows)
    succeeded_count = sum(row.status == "SUCCEEDED" for row in rows)
    failed_count = sum(row.status == "DEAD_LETTER" for row in rows)
    pending_count = required_count - succeeded_count - failed_count

    release_delivery_status: str | None = None
    blocker_reason: str | None = None
    if lease.status == WorkspaceLeaseStatus.RELEASING:
        if failed_count:
            release_delivery_status = "FAILED"
            blocker_reason = "REVOKE_DEAD_LETTER"
        elif pending_count or not required_count:
            release_delivery_status = "REVOKE_PENDING"
            blocker_reason = "REVOKE_PENDING" if pending_count else "REVOKE_NOT_QUEUED"
        elif _active_session_exists(session, lease.id):
            release_delivery_status = "WAITING_FOR_DISCONNECT"
            blocker_reason = "ACTIVE_SESSION"
        elif _external_session_may_exist(session, lease.id):
            release_delivery_status = "WAITING_FOR_DISCONNECT"
            blocker_reason = "EXTERNAL_SESSION_FACT"
        else:
            release_delivery_status = "READY_TO_COMPLETE"

    return {
        "lease_status": lease.status.value,
        "release_delivery_status": release_delivery_status,
        "blocker_reason": blocker_reason,
        "required_count": required_count,
        "succeeded_count": succeeded_count,
        "pending_count": pending_count,
        "failed_count": failed_count,
        "rearmed_count": 0,
        "idempotent_replay": False,
    }


def retry_release_revokes(
    session: Session,
    *,
    lease_id: UUID,
    admin_user_id: UUID,
    idempotency_key: str,
    source_ip: str | None = None,
) -> dict[str, object]:
    """Re-arm only current-fence dead/retryable rows for worker delivery.

    This operation never marks a command delivered and never mutates session
    facts or the lease terminal state.  A worker must still obtain the Gateway
    acknowledgement before release can complete.
    """

    lease = _locked_lease(session, lease_id)
    if lease.status != WorkspaceLeaseStatus.RELEASING:
        raise AppError(
            "LEASE_RELEASE_RECOVERY_NOT_APPLICABLE",
            "Lease is not waiting for release recovery",
            status_code=409,
        )
    normalized_key = idempotency_key.strip()
    if not normalized_key:
        raise AppError(
            "LEASE_RELEASE_RETRY_KEY_REQUIRED",
            "Release retry idempotency key is required",
            status_code=422,
        )
    key_hash = _hash_idempotency_key(normalized_key)
    retry_record = session.scalar(
        select(WorkspaceLeaseReleaseRetry)
        .where(
            WorkspaceLeaseReleaseRetry.lease_id == lease.id,
            WorkspaceLeaseReleaseRetry.idempotency_key_hash == key_hash,
        )
        .with_for_update()
    )
    if retry_record is not None:
        summary = release_recovery_diagnostics(session, lease_id)
        summary["idempotent_replay"] = True
        session.commit()
        return summary

    # Claim the key before touching outbox rows.  The unique constraint and
    # dialect-native no-op insert make two workers converge on one durable
    # outcome even when a local SQLite seam cannot enforce FOR UPDATE.
    retry_id = uuid4()
    retry_values = {
        "id": retry_id,
        "lease_id": lease.id,
        "idempotency_key_hash": key_hash,
        "release_generation": lease.release_generation,
        "rearmed_count": 0,
    }
    dialect_name = session.bind.dialect.name if session.bind is not None else ""
    insert_statement: Any
    inserted: Any
    if dialect_name == "sqlite":
        insert_statement = sqlite_insert(WorkspaceLeaseReleaseRetry).values(retry_values)
        insert_statement = insert_statement.on_conflict_do_nothing(
            index_elements=["lease_id", "idempotency_key_hash"]
        )
        inserted = session.execute(insert_statement)
    elif dialect_name == "mysql":
        insert_statement = mysql_insert(WorkspaceLeaseReleaseRetry).values(retry_values)
        insert_statement = insert_statement.prefix_with("IGNORE")
        inserted = session.execute(insert_statement)
    else:
        insert_statement = insert(WorkspaceLeaseReleaseRetry).values(retry_values)
        inserted = session.execute(insert_statement)
    if int(getattr(inserted, "rowcount", 1) or 0) == 0:
        summary = release_recovery_diagnostics(session, lease_id)
        summary["idempotent_replay"] = True
        session.commit()
        return summary

    # Keep the legacy digest column populated for older readers, but the
    # persistent retry table above is authoritative and retains every key.
    lease.release_retry_key_hash = key_hash
    query = select(GuacamoleRevokeOutbox).where(
        GuacamoleRevokeOutbox.lease_id == lease.id,
        GuacamoleRevokeOutbox.required_for_release.is_(True),
        GuacamoleRevokeOutbox.release_generation == lease.release_generation,
        GuacamoleRevokeOutbox.status.in_(("DEAD_LETTER", "RETRYABLE")),
    )
    rows = list(session.scalars(query.with_for_update()).all())
    rearmed_count = 0
    for row in rows:
        row.status = "READY"
        row.attempts = 0
        row.rearm_count += 1
        row.lease_owner = None
        row.lease_expires_at = None
        row.next_attempt_at = _now()
        row.last_error_code = None
        rearmed_count += 1
    _audit(
        session,
        actor_user_id=admin_user_id,
        action="LEASE_RELEASE_RETRY_REQUESTED",
        object_type="WORKSPACE_LEASE",
        object_id=lease.id,
        source_ip=source_ip,
        summary={
            "rearmed_count": rearmed_count,
        },
    )
    retry_record = session.get(WorkspaceLeaseReleaseRetry, retry_id)
    assert retry_record is not None
    retry_record.rearmed_count = rearmed_count
    summary = release_recovery_diagnostics(session, lease_id)
    summary["rearmed_count"] = rearmed_count
    session.commit()
    return summary


def mark_in_use(session: Session, lease_id: UUID, *, actor_user_id: UUID) -> WorkspaceLease:
    lease = _locked_lease(session, lease_id)
    if lease.status in TERMINAL_LEASE_STATUSES:
        raise AppError("LEASE_NOT_ACTIVE", "Lease is no longer active", status_code=409)
    if (
        lease.status
        not in {
            WorkspaceLeaseStatus.LEASED,
            WorkspaceLeaseStatus.DISCONNECTED,
        }
        and lease.status != WorkspaceLeaseStatus.IN_USE
    ):
        raise AppError("LEASE_STATE_CONFLICT", "Lease cannot enter use from its current state", 409)
    instance = session.get(WorkspaceInstance, lease.workspace_instance_id)
    assert instance is not None
    if lease.status != WorkspaceLeaseStatus.IN_USE:
        lease.status = WorkspaceLeaseStatus.IN_USE
        lease.disconnect_requested_at = None
        lease.last_activity_at = _now()
        lease.version += 1
        instance.status = WorkspaceInstanceStatus.IN_USE
        _audit(
            session,
            actor_user_id=actor_user_id,
            action="LEASE_MARKED_IN_USE",
            object_type="WORKSPACE_LEASE",
            object_id=lease.id,
        )
        session.commit()
    return lease


def mark_disconnected(session: Session, lease_id: UUID, *, actor_user_id: UUID) -> WorkspaceLease:
    lease = _locked_lease(session, lease_id)
    if lease.status in TERMINAL_LEASE_STATUSES:
        return lease
    if lease.status not in {WorkspaceLeaseStatus.IN_USE, WorkspaceLeaseStatus.DISCONNECTED}:
        raise AppError(
            "LEASE_STATE_CONFLICT",
            "Lease can only disconnect from an active session",
            status_code=409,
        )
    instance = session.get(WorkspaceInstance, lease.workspace_instance_id)
    assert instance is not None
    changed = False
    if lease.status != WorkspaceLeaseStatus.DISCONNECTED:
        lease.status = WorkspaceLeaseStatus.DISCONNECTED
        lease.last_activity_at = _now()
        lease.version += 1
        instance.status = WorkspaceInstanceStatus.DISCONNECTED
        _audit(
            session,
            actor_user_id=actor_user_id,
            action="LEASE_DISCONNECTED",
            object_type="WORKSPACE_LEASE",
            object_id=lease.id,
        )
        changed = True
    # A disconnect witness is the durable completion signal for a pending
    # USER_DISCONNECT request.  Clear the request marker so refreshes and
    # retries cannot keep presenting the lease as "disconnecting" after the
    # tunnel has actually closed.  This also repairs rows written by older
    # versions when a duplicate witness arrives in DISCONNECTED state.
    if lease.disconnect_requested_at is not None or lease.disconnect_request_key_hash is not None:
        lease.disconnect_requested_at = None
        lease.disconnect_request_key_hash = None
        changed = True
    if changed:
        session.commit()
    return lease


def expire_due_leases(session: Session, *, now: datetime | None = None) -> int:
    now = _normalize_end(now or _now())
    settings = get_settings()
    grace = settings.workspace_disconnect_grace_seconds
    lease_ids = list(
        session.scalars(
            select(WorkspaceLease.id).where(
                WorkspaceLease.status.in_(
                    (
                        WorkspaceLeaseStatus.LEASED,
                        WorkspaceLeaseStatus.DISCONNECTED,
                        WorkspaceLeaseStatus.RELEASING,
                    )
                ),
                WorkspaceLease.expected_end_at <= now,
            )
        ).all()
    )
    expired = 0
    finalized_releasing = 0
    blocked_releasing = 0
    for lease_id in lease_ids:
        lease = _locked_lease(session, lease_id)
        # The initial query is only a worklist.  Renewal or a state transition
        # may have committed while this lease waited for its row lock.
        if (
            lease.status
            not in {
                WorkspaceLeaseStatus.LEASED,
                WorkspaceLeaseStatus.DISCONNECTED,
                WorkspaceLeaseStatus.RELEASING,
            }
            or lease.expected_end_at > now
        ):
            continue

        if lease.status == WorkspaceLeaseStatus.RELEASING:
            # A release request can legitimately wait for a delayed disconnect
            # witness.  Only use the bounded no-session fallback after its
            # release clock elapsed, every Gateway revoke is durably SUCCEEDED,
            # and there are no active or in-flight external-session facts.
            release_started_at = lease.last_activity_at or lease.expected_end_at
            if (
                release_started_at + timedelta(seconds=settings.guacamole_disconnect_alert_seconds)
                > now
                or _active_session_exists(session, lease.id)
                or _external_session_may_exist(session, lease.id)
                or not force_release_revoke_delivered(session, lease.id)
            ):
                blocked_releasing += 1
                continue
            complete_release(
                session,
                lease.id,
                without_disconnect_witness=True,
                no_session_started_at=release_started_at,
            )
            finalized_releasing += 1
            continue

        if lease.status == WorkspaceLeaseStatus.DISCONNECTED and (
            lease.last_activity_at is None
            or lease.last_activity_at + timedelta(seconds=grace) > now
        ):
            continue
        if _active_session_exists(session, lease.id):
            continue
        # A committed handoff or CONNECTED intent is a positive external-session
        # fact even before the listener has persisted RemoteSession.  Keep the
        # lease fail-closed while its connect event may still be in flight.
        if _external_session_may_exist(session, lease.id):
            continue
        instance = session.get(WorkspaceInstance, lease.workspace_instance_id)
        assert instance is not None
        lease.status = WorkspaceLeaseStatus.EXPIRED
        lease.released_at = now
        lease.release_reason = "lease_expired"
        lease.last_activity_at = now
        lease.version += 1
        _free_instance(session, instance)
        from app.guacamole.service import cancel_guacamole_facts

        cancel_guacamole_facts(
            session,
            lease_id=lease.id,
            reason="LEASE_EXPIRED",
            cancel_connected=True,
        )
        _audit(
            session,
            actor_user_id=None,
            action="LEASE_EXPIRED",
            object_type="WORKSPACE_LEASE",
            object_id=lease.id,
            summary={
                "reason": "lease_expired",
                "workspace_instance_id": str(instance.id),
                "remote_environment_id": str(lease.remote_environment_id),
                "owner_user_id": str(lease.user_id),
            },
        )
        expired += 1
    session.commit()
    transitioned = expired + finalized_releasing
    logger.info(
        "LEASE_EXPIRY_SCAN candidates=%s expired=%s finalized_releasing=%s blocked_releasing=%s",
        len(lease_ids),
        expired,
        finalized_releasing,
        blocked_releasing,
    )
    return transitioned


__all__ = [
    "acquire_lease",
    "acquire_lease_with_on_demand_refresh",
    "complete_release",
    "disconnect_lease",
    "expire_due_leases",
    "mark_disconnected",
    "mark_in_use",
    "release_lease",
    "renew_lease",
]
