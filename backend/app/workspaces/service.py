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
from pathlib import Path
from typing import Any, NoReturn
from uuid import UUID, uuid4

from sqlalchemy import delete, func, insert, or_, select
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.api.errors import AppError
from app.auth.hospital_access import (
    hospital_access_enforced,
    lock_hospital_access,
    require_hospital_access,
    require_lease_hospital_access,
)
from app.core.config import Settings, get_settings
from app.db.models import (
    AuditLog,
    GuacamoleLaunchClaim,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    GuacamoleRevokeOutbox,
    RemoteEnvironment,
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
from app.proxmox.service import binding_hash, refresh_workspace_instance
from app.workspaces.asset_membership import asset_is_member, modern_environment_ids
from app.workspaces.duration_policy import read_duration_policy
from app.workspaces.file_transfer import (
    cancel_lease_transfers,
    new_lease_directory_name,
    prepare_lease_directory,
)
from app.workspaces.onboarding import lock_maintenance_fence
from app.workspaces.resource_evaluator import (
    RemoteEnvironmentEvaluation,
    evaluate_remote_environment,
    instance_has_active_facts,
    proxmox_snapshot_is_safe,
    proxmox_snapshot_reason_codes,
)
from app.workspaces.reuse import (
    LeaseDirectoryCleaner,
    ReuseDecision,
    binding_fingerprint,
    evaluate_reuse,
)
from app.workspaces.wake_request import (
    FAILED,
    STARTING,
    WakeQueued,
    WorkspaceWakeRequest,
    wake_authorized,
)

logger = logging.getLogger(__name__)

TERMINAL_LEASE_STATUSES = {
    WorkspaceLeaseStatus.RELEASED,
    WorkspaceLeaseStatus.FORCE_RELEASED,
    WorkspaceLeaseStatus.EXPIRED,
}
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
    "CATALOG_OPTION_SOURCE_UNAVAILABLE": "Approved resource source is unavailable",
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
    FAILED: "The workspace did not become ready; check the original application",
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
    *, environment_id: UUID, duration_minutes: int | None, reason: str, ticket_no: str | None
) -> str:
    payload = {
        "duration_minutes": duration_minutes,
        "environment_id": str(environment_id),
        "reason": reason,
        "ticket_no": ticket_no,
    }
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return _hash_idempotency_key(canonical)


def _request_fingerprints(
    environment_id: UUID, duration: int | None, reason: str, ticket_no: str | None
) -> tuple[str, str]:
    """New requests fingerprint the original input independently of changing defaults."""
    def digest(minutes: int | None) -> str:
        return _acquisition_fingerprint(
            environment_id=environment_id,
            duration_minutes=minutes,
            reason=reason,
            ticket_no=ticket_no,
        )

    current = _hash_idempotency_key("workspace-duration-v2:" + digest(duration))
    # Before policy support the public API supplied 240 when the field was omitted.
    return current, digest(240 if duration is None else duration)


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
    """Detect accepted handoffs whose connect event may still be in transit.

    A connected intent/claim is only live until its positive disconnect
    witness.  Treating every historical CONNECTED row as live was the reason
    an otherwise clean DISCONNECTED lease could never expire.
    """

    from app.collaboration.service import admission_fenced

    if admission_fenced(session, lease_id) or _active_session_exists(session, lease_id):
        return True
    sessions_exist = (
        session.scalar(select(RemoteSession.id).where(RemoteSession.lease_id == lease_id).limit(1))
        is not None
    )
    latest_disconnect = session.scalar(
        select(RemoteSession.disconnected_at)
        .where(
            RemoteSession.lease_id == lease_id,
            RemoteSession.disconnected_at.is_not(None),
        )
        .order_by(RemoteSession.disconnected_at.desc())
        .limit(1)
    )
    claims = session.scalars(
        select(GuacamoleLaunchClaim).where(
            GuacamoleLaunchClaim.lease_id == lease_id,
            GuacamoleLaunchClaim.state.in_(("COMMITTED", "CONSUMED")),
        )
    ).all()
    if any(
        not sessions_exist or latest_disconnect is None or claim.created_at > latest_disconnect
        for claim in claims
    ):
        return True
    intents = session.scalars(
        select(GuacamoleLaunchIntent).where(
            GuacamoleLaunchIntent.lease_id == lease_id,
            GuacamoleLaunchIntent.status == GuacamoleLaunchIntentStatus.CONNECTED,
        )
    ).all()
    return any(
        not sessions_exist or latest_disconnect is None or intent.updated_at > latest_disconnect
        for intent in intents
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


def _has_pending_launch_intent(session: Session, lease_id: UUID) -> bool:
    return (
        session.scalar(
            select(GuacamoleLaunchIntent.id)
            .where(
                GuacamoleLaunchIntent.lease_id == lease_id,
                GuacamoleLaunchIntent.status == GuacamoleLaunchIntentStatus.PENDING,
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
    # A committed/consumed claim without a CONNECTED intent is the explicit
    # failed-handoff case.  It may use the bounded no-session timeout after a
    # user disconnect request; a CONNECTED intent still requires a real
    # disconnect witness.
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
    fingerprints: tuple[str, str],
) -> WorkspaceLease:
    if record.request_fingerprint not in fingerprints:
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
    if record.result_error_code == STARTING:
        session.commit()
        raise WakeQueued(record.id)
    raise _acquisition_error(record)


def _normalize_end(value: datetime) -> datetime:
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _require_environment_hospital_access(
    session: Session, user_id: UUID, environment_id: UUID, *, locked: bool = False
) -> None:
    if not hospital_access_enforced():
        return
    query = select(RemoteEnvironment.hospital_id).where(RemoteEnvironment.id == environment_id)
    hospital_id = session.scalar(query.with_for_update(read=True) if locked else query)
    if hospital_id is None:
        raise AppError("HOSPITAL_ACCESS_DENIED", "Hospital or environment unavailable", 404)
    require_hospital_access(session, user_id, hospital_id, locked=locked)


def _environment_for_acquisition(
    session: Session,
    environment_id: UUID,
    *,
    for_update: bool = False,
    wake_request_id: UUID | None = None,
) -> tuple[RemoteEnvironment, RemoteEnvironmentEvaluation]:
    evaluation = evaluate_remote_environment(
        session,
        environment_id,
        for_update=for_update,
        wake_request_id=wake_request_id,
    )
    hard_error = evaluation.hard_error_code
    if hard_error is not None:
        status_code = 404 if hard_error == "REMOTE_ENVIRONMENT_NOT_FOUND" else 422
        raise AppError(
            hard_error,
            ACQUISITION_ERROR_MESSAGES[hard_error],
            status_code=status_code,
        )
    environment = session.get(RemoteEnvironment, environment_id)
    if environment is None:  # pragma: no cover - evaluator already guards this path
        raise AppError(
            "REMOTE_ENVIRONMENT_NOT_FOUND", "Remote environment is not available", status_code=404
        )
    return environment, evaluation


def _candidate_instances(
    session: Session,
    *,
    candidate_ids: tuple[UUID, ...],
    for_update: bool = True,
) -> list[WorkspaceInstance]:
    query = select(WorkspaceInstance).where(WorkspaceInstance.id.in_(candidate_ids))
    statement = query.order_by(WorkspaceInstance.id)
    # The row lock is part of the same transaction as lease and slot writes.
    if for_update:
        statement = statement.with_for_update()
    return list(session.scalars(statement).all())


def _has_safe_candidate(
    session: Session,
    environment_id: UUID,
) -> bool:
    _environment, evaluation = _environment_for_acquisition(session, environment_id)
    return evaluation.requestable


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
        if error.code == "HOSPITAL_ACCESS_DENIED":
            # Lost access is current authorization state, not the outcome of
            # an acquisition that can be permanently replayed.
            if retry_acquisition_id is not None:
                _restore_retryable_acquisition(session, retry_acquisition_id)
            else:
                session.rollback()
            raise error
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
        lock_hospital_access(session)
        try:
            _require_environment_hospital_access(session, user_id, environment_id, locked=True)
        except AppError:
            session.rollback()
            raise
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
            fingerprints = _request_fingerprints(
                environment_id, duration_minutes, (reason or "").strip(), ticket_no
            )
            if (
                existing.request_fingerprint in fingerprints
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
        _require_environment_hospital_access(session, user_id, environment_id)
        environment, evaluation = _environment_for_acquisition(session, environment_id)
        candidates = _candidate_instances(
            session,
            candidate_ids=evaluation.member_instance_ids,
            for_update=False,
        )
    except AppError as error:
        return persist_preflight_error(error)
    except Exception:
        if retry_acquisition_id is not None:
            _restore_retryable_acquisition(session, retry_acquisition_id)
        raise
    if evaluation.requestable:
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

    refreshable_ids = set(evaluation.refreshable_instance_ids)
    legacy_dedicated = (
        not environment.asset_list_enabled
        and environment.workspace_policy == WorkspacePolicy.DEDICATED
    )
    refresh_limit = 1 if legacy_dedicated else 2
    refresh_targets = [
        (candidate.id, candidate.proxmox_node, candidate.proxmox_vm_id)
        for candidate in candidates
        if candidate.id in refreshable_ids
    ][:refresh_limit]
    # End the read-only discovery transaction before any external I/O.
    session.rollback()
    try:
        for instance_id, _node, _vm_id in refresh_targets:
            _require_environment_hospital_access(session, user_id, environment_id)
            if _has_safe_candidate(
                session,
                environment_id,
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
                    trigger="ACQUIRE",
                    service_actor="ACQUIRE",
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


def _current_binding_fingerprint(
    session: Session,
    *,
    lease: WorkspaceLease,
    instance: WorkspaceInstance | None = None,
    environment: RemoteEnvironment | None = None,
) -> str:
    resource = instance or session.get(WorkspaceInstance, lease.workspace_instance_id)
    remote_environment = environment or session.get(RemoteEnvironment, lease.remote_environment_id)
    if resource is None or remote_environment is None:
        raise AppError("WORKSPACE_CONFIGURATION_INCOMPLETE", "Workspace binding is incomplete", 422)
    pool = (
        session.get(WorkspacePool, remote_environment.workspace_pool_id)
        if remote_environment.workspace_pool_id is not None
        else None
    )
    return binding_fingerprint(remote_environment, resource, pool, session=session)


def _ensure_release_binding_fingerprint(
    session: Session,
    *,
    lease: WorkspaceLease,
    instance: WorkspaceInstance | None = None,
    environment: RemoteEnvironment | None = None,
) -> None:
    """Capture the identity exactly once at the start of a release fence."""

    if lease.release_binding_fingerprint is None:
        lease.release_binding_fingerprint = _current_binding_fingerprint(
            session,
            lease=lease,
            instance=instance,
            environment=environment,
        )


def _begin_release_fence(
    session: Session,
    *,
    lease: WorkspaceLease,
    instance: WorkspaceInstance,
    release_reason: str,
    force_release_requested: bool,
    now: datetime,
) -> WorkspaceLeaseStatus:
    """Apply the shared generation/binding fence before revoke enqueueing.

    User, administrator, and expiry paths all use this transition.  The
    caller remains responsible for its reason-specific outbox/audit details,
    but generation and binding capture cannot drift between those paths.
    """

    environment = session.scalar(
        select(RemoteEnvironment)
        .where(RemoteEnvironment.id == lease.remote_environment_id)
        .with_for_update()
    )
    if environment is None:
        raise AppError(
            "WORKSPACE_CONFIGURATION_INCOMPLETE",
            "Workspace binding is incomplete",
            status_code=422,
        )
    current_binding = _current_binding_fingerprint(
        session,
        lease=lease,
        instance=instance,
        environment=environment,
    )
    if (
        lease.release_binding_fingerprint is not None
        and lease.release_binding_fingerprint != current_binding
    ):
        raise AppError(
            "RELEASE_BINDING_CHANGED",
            "Workspace binding changed during release",
            status_code=409,
        )
    next_generation = lease.version + 1
    active_sessions = list(
        session.scalars(
            select(RemoteSession)
            .where(
                RemoteSession.lease_id == lease.id,
                RemoteSession.disconnected_at.is_(None),
            )
            .order_by(RemoteSession.connected_at, RemoteSession.id)
            .with_for_update()
        ).all()
    )
    for remote_session in active_sessions:
        if not all(
            (
                remote_session.connect_event_id,
                remote_session.connection_id,
                remote_session.launch_reference,
                remote_session.guacamole_session_id,
                remote_session.ticket_digest,
                remote_session.browser_session_digest,
            )
        ):
            raise AppError(
                "LEGACY_ACTIVE_IDENTITY_BLOCKER",
                "Active remote session lacks the v1 identity chain",
                status_code=409,
            )
        if (remote_session.release_generation is None) != (
            remote_session.release_binding_fingerprint is None
        ):
            raise AppError(
                "PARTIAL_RELEASE_FENCE_BLOCKER",
                "Remote session release fence is incomplete",
                status_code=409,
            )
        if remote_session.release_generation is not None:
            if (
                remote_session.release_generation != next_generation
                or remote_session.release_binding_fingerprint != current_binding
            ):
                raise AppError(
                    "RELEASE_BINDING_CHANGED",
                    "Remote session release fence changed",
                    status_code=409,
                )
        else:
            remote_session.release_generation = next_generation
            remote_session.release_binding_fingerprint = current_binding

    previous_status = lease.status
    lease.release_reason = release_reason
    lease.force_release_requested = force_release_requested
    lease.last_activity_at = now
    lease.version = next_generation
    lease.release_generation = next_generation
    lease.release_binding_fingerprint = current_binding
    lease.status = WorkspaceLeaseStatus.RELEASING
    instance.status = WorkspaceInstanceStatus.RELEASING
    return previous_status


def _free_instance(
    session: Session,
    instance: WorkspaceInstance,
    *,
    lease_id: UUID | None = None,
    reuse_status: WorkspaceReuseStatus | None = None,
) -> None:
    from app.collaboration.service import admission_fenced

    if lease_id is not None and admission_fenced(session, lease_id):
        raise AppError(
            "COLLABORATION_CLOSE_PENDING", "Collaboration connections are still being closed", 409
        )
    slot_delete = delete(WorkspaceLeaseSlot).where(
        WorkspaceLeaseSlot.workspace_instance_id == instance.id
    )
    if lease_id is not None:
        slot_delete = slot_delete.where(WorkspaceLeaseSlot.lease_id == lease_id)
    session.execute(slot_delete)
    if reuse_status is not None:
        instance.reuse_status = reuse_status
        if reuse_status == WorkspaceReuseStatus.READY:
            instance.reuse_verified_at = None
            instance.reuse_verified_by = None
            instance.reuse_verification_key_hash = None
    if instance.pool_id is not None or (
        reuse_status is None and modern_environment_ids(session, instance.id)
    ):
        # A pooled VM is reusable only after the release decision has passed
        # every gate.  The legacy call without an explicit decision remains
        # fail-closed for compensation and compatibility paths.
        if reuse_status is None:
            instance.reuse_status = WorkspaceReuseStatus.CLEANUP_REQUIRED
        if instance.status not in PROTECTED_INSTANCE_STATUSES:
            instance.status = (
                WorkspaceInstanceStatus.AVAILABLE
                if reuse_status == WorkspaceReuseStatus.READY
                else WorkspaceInstanceStatus.MAINTENANCE
            )
    elif instance.status not in PROTECTED_INSTANCE_STATUSES:
        instance.status = (
            WorkspaceInstanceStatus.AVAILABLE
            if reuse_status != WorkspaceReuseStatus.CLEANUP_REQUIRED
            else WorkspaceInstanceStatus.MAINTENANCE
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
        select(WorkspaceInstance)
        .where(WorkspaceInstance.id == instance_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if instance is None:
        raise AppError("WORKSPACE_NOT_FOUND", "Workspace instance not found", status_code=404)
    if instance.reuse_verification_key_hash == key_hash and instance.reuse_verified_at is not None:
        return instance
    from app.workspaces.wake_request import assert_power_edit_allowed

    assert_power_edit_allowed(session, instance.id)
    linked_environments = modern_environment_ids(session, instance.id, for_update=True)
    active_listed_asset = bool(linked_environments) and instance.status in {
        WorkspaceInstanceStatus.LEASED,
        WorkspaceInstanceStatus.IN_USE,
        WorkspaceInstanceStatus.DISCONNECTED,
        WorkspaceInstanceStatus.RELEASING,
    }
    if active_listed_asset or instance_has_active_facts(
        session, instance.id, for_update=bool(linked_environments)
    ):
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
    if linked_environments:
        from app.workspaces.registration import admission_reason

        environments = session.scalars(
            select(RemoteEnvironment).where(
                RemoteEnvironment.id.in_(linked_environments),
                RemoteEnvironment.asset_list_enabled.is_(True),
            )
        )

        def valid_context(environment: RemoteEnvironment) -> bool:
            if admission_reason(instance, environment=environment) is not None:
                return False
            if environment.workspace_policy == WorkspacePolicy.DEDICATED:
                return environment.workspace_pool_id is None
            if environment.workspace_pool_id is None:
                return False
            pool = session.get(WorkspacePool, environment.workspace_pool_id)
            return bool(
                pool and pool.compatibility_key
                and pool.compatibility_key == instance.compatibility_key
            )

        if not any(valid_context(environment) for environment in environments):
            raise AppError(
                "WORKSPACE_COMPATIBILITY_INVALID",
                "Workspace instance does not match a listed environment",
                status_code=422,
            )
    elif instance.pool_id is not None:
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
    if not proxmox_snapshot_is_safe(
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
        summary={
            "reuse_status": WorkspaceReuseStatus.READY.value,
            "asset_binding_hash": binding_hash(instance),
        },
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
    _wake: WorkspaceWakeRequest | None = None,
) -> WorkspaceLease:
    """Acquire one candidate in one DB transaction, including its slot."""

    now = _now()
    settings = get_settings()
    acquisition_record: WorkspaceLeaseAcquisition | None = None
    acquisition_record_new = False
    acquisition_outcome_committed = False
    prepared_transfer_directory: Path | None = None

    def remove_prepared_transfer_directory() -> None:
        """Remove only the empty directory created by this failed request."""

        nonlocal prepared_transfer_directory
        directory = prepared_transfer_directory
        if directory is None:
            return
        try:
            if directory.is_dir() and not directory.is_symlink():
                directory.rmdir()
        except OSError:
            # A failed acquisition must not recursively delete anything.  If a
            # concurrent actor has already populated/replaced this path, the
            # normal release/reuse cleanup gate will keep the instance closed.
            pass
        finally:
            prepared_transfer_directory = None

    pending_inconsistency_audits: list[tuple[UUID, dict[str, Any]]] = []
    try:
        reason = (reason or "").strip()
        if not reason:
            raise AppError("LEASE_REASON_REQUIRED", "Lease reason is required", status_code=422)
        idempotency_key = idempotency_key.strip()
        if not idempotency_key and _wake is None:
            raise AppError(
                "LEASE_IDEMPOTENCY_KEY_REQUIRED",
                "Acquisition idempotency key is required",
                status_code=422,
            )
        # Acquire is a final activity transaction.  Lock the singleton fence
        # before the acquisition idempotency row and all environment/
        # instance/slot locks.  The held-fence check intentionally happens
        # after the acquisition row is read/created so a first maintenance
        # rejection is a durable idempotent outcome.
        lock_hospital_access(session)
        maintenance_fence = lock_maintenance_fence(session)
        _require_environment_hospital_access(session, user_id, environment_id, locked=True)
        fingerprints = _request_fingerprints(environment_id, duration_minutes, reason, ticket_no)
        key_hash = _hash_idempotency_key(idempotency_key)
        identity_condition = (
            WorkspaceLeaseAcquisition.idempotency_key_hash == key_hash
            if _wake is None
            else WorkspaceLeaseAcquisition.id == _wake.id
        )
        acquisition_record = session.scalar(
            select(WorkspaceLeaseAcquisition)
            .where(
                WorkspaceLeaseAcquisition.user_id == user_id,
                identity_condition,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if _wake is not None:
            if acquisition_record is not None and acquisition_record.lease_id:
                completed = session.get(WorkspaceLease, acquisition_record.lease_id)
                if completed is None:
                    raise AppError("LEASE_STORAGE_ERROR", "Completed lease is unavailable", 503)
                session.commit()
                return completed
            if acquisition_record is None or acquisition_record.result_error_code != STARTING:
                raise AppError(FAILED, "The wake request is no longer pending", 409)
            if not wake_authorized(session, _wake.id, _wake.instance_id, _now(), locked=True):
                raise AppError(FAILED, "The wake request is no longer eligible", 409)
        elif acquisition_record is not None:
            if (
                _retry_acquisition_id is None
                or acquisition_record.id != _retry_acquisition_id
                or acquisition_record.result_error_code != ACQUISITION_RETRY_IN_PROGRESS
            ):
                return _replay_acquisition(session, acquisition_record, fingerprints)
            if acquisition_record.request_fingerprint not in fingerprints:
                return _replay_acquisition(session, acquisition_record, fingerprints)
            acquisition_record_new = True
        elif _retry_acquisition_id is not None:
            raise AppError(
                "LEASE_STORAGE_ERROR", "Lease storage is temporarily unavailable", status_code=503
            )
        policy = read_duration_policy(session)
        minutes = policy.default_request_minutes if duration_minutes is None else duration_minutes
        if not 1 <= minutes <= policy.max_minutes:
            raise AppError("LEASE_DURATION_INVALID", "Lease duration is invalid", status_code=422)
        if acquisition_record is None:
            acquisition_record = WorkspaceLeaseAcquisition(
                user_id=user_id,
                idempotency_key_hash=key_hash,
                request_fingerprint=fingerprints[0],
            )
            session.add(acquisition_record)
            try:
                session.flush()
            except IntegrityError as exc:
                if not _is_acquisition_idempotency_conflict(exc):
                    raise
                session.rollback()
                lock_hospital_access(session)
                _require_environment_hospital_access(session, user_id, environment_id, locked=True)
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
                return _replay_acquisition(session, existing, fingerprints)
            acquisition_record_new = True
        if maintenance_fence.phase != "IDLE":
            raise AppError(
                "WORKSPACE_CONFIGURATION_MAINTENANCE",
                "Workspace configuration is under maintenance",
                status_code=409,
            )
        if _preflight_error is not None:
            raise _preflight_error
        environment, evaluation = _environment_for_acquisition(
            session,
            environment_id,
            for_update=True,
            wake_request_id=_wake.id if _wake is not None else None,
        )
        candidates = _candidate_instances(
            session,
            candidate_ids=evaluation.candidate_instance_ids,
        )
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
        safe_instance_ids = set(evaluation.safe_instance_ids)
        safe_candidates = [
            candidate for candidate in candidates if candidate.id in safe_instance_ids
            and (_wake is None or candidate.id == _wake.instance_id)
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
        from app.workspaces.network import AssetNetwork, NetworkWait
        from app.workspaces.network_wait import reserve_network

        automatic = session.get(AssetNetwork, selected.id) if selected else None
        needs_network = bool(selected and automatic and automatic.mode == "AUTO")
        if selected is None or (_wake is None and needs_network):
            if _wake is None and (needs_network or evaluation.wakeable_instance_ids):
                from app.workspaces.vm_power import reserve_wake

                chosen = selected or instances_by_id[evaluation.wakeable_instance_ids[0]]
                # The same locked asset serializes both its power state and rental reservation.
                if selected is None:
                    reserve_wake(session, chosen, acquisition_record.id, now)
                reserve_network(session, chosen, acquisition_record.id, now, cold=selected is None)
                session.add(
                    WorkspaceWakeRequest(
                        id=acquisition_record.id,
                        instance_id=chosen.id,
                        environment_id=environment.id,
                        duration_minutes=minutes,
                        reason=reason,
                        ticket_no=ticket_no,
                        deadline_at=now + timedelta(minutes=15),
                    )
                )
                acquisition_record.result_error_code = STARTING
                acquisition_record.result_status_code = 202
                _audit(
                    session,
                    actor_user_id=user_id,
                    action="WORKSPACE_WAKE_REQUESTED",
                    object_type="WORKSPACE_INSTANCE",
                    object_id=chosen.id,
                    source_ip=source_ip,
                    summary={"request_id": str(acquisition_record.id)},
                )
                session.commit()
                raise WakeQueued(acquisition_record.id)
            code = evaluation.acquisition_error_code
            message = ACQUISITION_ERROR_MESSAGES.get(
                code, "No workspace instance is currently available"
            )
            raise AppError(code, message, status_code=409)

        require_hospital_access(session, user_id, environment.hospital_id, locked=True)
        from app.workspaces.vm_power import cancel_idle, finish_wake

        wait = session.get(NetworkWait, _wake.id, with_for_update=True) if _wake else None
        if needs_network and (
            not wait or wait.finished or wait.instance_id != selected.id or wait.reason
            or not automatic or automatic.reservation != wait.request_id or automatic.reason
            or not automatic.observed_at or not automatic.ipv4
            or not now - timedelta(seconds=15) <= automatic.observed_at <= now
        ):
            raise AppError(FAILED, "Network reservation is not ready", 409)
        lease = WorkspaceLease(
            workspace_instance_id=selected.id,
            remote_environment_id=environment.id,
            user_id=user_id,
            status=WorkspaceLeaseStatus.LEASED,
            allocated_proxmox_vm_id=selected.proxmox_vm_id,
            allocated_vm_name=selected.vm_name,
            reason=reason,
            ticket_no=ticket_no,
            started_at=now,
            expected_end_at=now + timedelta(minutes=minutes),
            last_activity_at=now,
            # Freeze only the policy that is actually enabled by the runtime.
            # An environment may retain its per-direction preference while
            # the formal transfer subsystem is disabled; such leases must not
            # acquire a directory reference that the release path cannot
            # prove or clean.  A non-null directory name therefore always
            # means that the transfer runtime was enabled at acquisition.
            file_upload_enabled=bool(settings.file_transfer_enabled)
            and bool(environment.file_upload_enabled),
            file_download_enabled=bool(settings.file_transfer_enabled)
            and bool(environment.file_download_enabled),
            transfer_directory_name=(
                new_lease_directory_name()
                if settings.file_transfer_enabled
                and (environment.file_upload_enabled or environment.file_download_enabled)
                else None
            ),
        )
        _ensure_release_binding_fingerprint(
            session,
            lease=lease,
            instance=selected,
            environment=environment,
        )
        try:
            with session.begin_nested():
                session.add(lease)
                session.flush()
                if (
                    lease.transfer_directory_name is not None
                    or lease.file_upload_enabled
                    or lease.file_download_enabled
                ):
                    try:
                        if lease.transfer_directory_name is None:
                            raise ValueError("Missing transfer directory")
                        prepared_transfer_directory = prepare_lease_directory(
                            settings.file_transfer_directory_root,
                            lease.transfer_directory_name,
                            group_id=settings.file_transfer_directory_gid,
                        )
                    except ValueError as exc:
                        raise AppError(
                            "TRANSFER_DIRECTORY_UNAVAILABLE",
                            "File-transfer storage is unavailable",
                            status_code=503,
                        ) from exc
                selected.status = WorkspaceInstanceStatus.LEASED
                session.add(
                    WorkspaceLeaseSlot(workspace_instance_id=selected.id, lease_id=lease.id)
                )
                session.flush()
                if wait:
                    wait.finished = True
                    if automatic:
                        automatic.reservation = None
                        automatic.recovery_start = None
                if _wake is None or (wait and not wait.cold):
                    cancel_idle(session, selected)
                else:
                    finish_wake(session, selected, _wake.id)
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
            if _wake is not None:
                from app.workspaces.vm_power import release_wake

                release_wake(session, selected.id, _wake.id)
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
        acquisition_record.result_error_code = None
        acquisition_record.result_status_code = None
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
    except WakeQueued:
        raise
    except AppError as error:
        remove_prepared_transfer_directory()
        if acquisition_outcome_committed:
            raise
        if error.code == "HOSPITAL_ACCESS_DENIED" and _retry_acquisition_id is not None:
            _restore_retryable_acquisition(session, _retry_acquisition_id)
        if (
            acquisition_record_new
            and acquisition_record is not None
            and error.code != "HOSPITAL_ACCESS_DENIED"
        ):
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
        remove_prepared_transfer_directory()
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
        remove_prepared_transfer_directory()
        if _retry_acquisition_id is not None:
            _restore_retryable_acquisition(session, _retry_acquisition_id)
        raise


def fail_wake_acquisition(
    session: Session, request_id: UUID, *, expired_only: bool = False
) -> None:
    """Persist the final outcome; retries and polling refer to the same application."""
    from app.workspaces.capacity import PENDING, CapacityNode, queue_deadline
    from app.workspaces.vm_power import VmPowerOperation, power_control, release_wake

    # Closing an existing reservation must remain possible during maintenance.
    lock_maintenance_fence(session)
    record = session.get(
        WorkspaceLeaseAcquisition, request_id, with_for_update=True, populate_existing=True
    )
    request = session.get(
        WorkspaceWakeRequest, request_id, with_for_update=True, populate_existing=True
    )
    if (
        record is not None and request is not None and record.lease_id is None
        and record.result_error_code == STARTING
    ):
        session.get(WorkspaceInstance, request.instance_id, with_for_update=True)
        control = power_control(session, request.instance_id, lock=True)
        if expired_only and _now() < request.deadline_at:
            if not control or control.wake_request_id != request_id:
                session.rollback()
                return
            op = (
                session.get(VmPowerOperation, control.operation_id)
                if control.operation_id
                else None
            )
            if op and op.action == "START" and op.state in PENDING:
                # A PVE task of unknown outcome remains under observation, independently
                # of how long the person may wait for this application.
                from app.workspaces.network import NetworkWait

                wait = session.get(
                    NetworkWait, request_id, with_for_update=True, populate_existing=True
                )
                limit = wait.budget_seconds if wait else 300
                pending = _now() < op.issued_at + timedelta(seconds=limit)
            else:
                pending = control.phase == "READY" or _now() < queue_deadline(
                    request, record.created_at, session.get(CapacityNode, control.node)
                )
            if pending:
                session.rollback()
                return
        record.result_error_code, record.result_status_code = FAILED, 409
        _audit(
            session,
            actor_user_id=record.user_id,
            action="WORKSPACE_WAKE_FAILED",
            object_type="WORKSPACE_INSTANCE",
            object_id=request.instance_id,
            summary={"request_id": str(request_id), "expired": expired_only},
        )
        release_wake(session, request.instance_id, request_id)
    session.commit()


def finalize_wake_acquisition(session: Session, request_id: UUID) -> None:
    """Issue the lease for the original owner after Windows and its RDP endpoint are ready."""
    from app.workspaces.network_wait import prepare_network

    if not prepare_network(session, request_id):
        return
    lock_hospital_access(session)
    if lock_maintenance_fence(session).phase != "IDLE":
        fail_wake_acquisition(session, request_id)
        return
    record = session.get(WorkspaceLeaseAcquisition, request_id, with_for_update=True,
                         populate_existing=True)
    request = session.get(
        WorkspaceWakeRequest, request_id, with_for_update=True, populate_existing=True
    )
    if record is None or request is None or record.lease_id or record.result_error_code != STARTING:
        session.rollback()
        return
    try:
        acquire_lease(
            session,
            environment_id=request.environment_id,
            user_id=record.user_id,
            duration_minutes=request.duration_minutes,
            reason=request.reason,
            ticket_no=request.ticket_no,
            idempotency_key="",
            _wake=request,
        )
    except AppError:
        session.rollback()
        fail_wake_acquisition(session, request_id)


def _locked_lease(session: Session, lease_id: UUID) -> WorkspaceLease:
    lease = session.scalar(
        select(WorkspaceLease)
        .where(WorkspaceLease.id == lease_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if lease is None:
        raise AppError("LEASE_NOT_FOUND", "Lease not found", status_code=404)
    # Lock the instance before changing its state or slot.
    instance = session.scalar(
        select(WorkspaceInstance)
        .where(WorkspaceInstance.id == lease.workspace_instance_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if instance is None:
        raise AppError("WORKSPACE_NOT_FOUND", "Workspace instance not found", status_code=404)
    return lease


def renew_lease(
    session: Session,
    *,
    lease_id: UUID,
    user_id: UUID,
    duration_minutes: int | None,
    idempotency_key: str,
    expected_end_at: datetime | None = None,
    source_ip: str | None = None,
) -> WorkspaceLease:
    try:
        lock_hospital_access(session)
        lease = _locked_lease(session, lease_id)
        if lease.user_id != user_id:
            raise AppError("LEASE_FORBIDDEN", "Lease belongs to another user", status_code=403)
        require_lease_hospital_access(session, lease, locked=True)
        idempotency_key = idempotency_key.strip()
        if not idempotency_key:
            raise AppError(
                "LEASE_IDEMPOTENCY_KEY_REQUIRED",
                "Renewal idempotency key is required",
                status_code=422,
            )
        legacy_key = _hash_idempotency_key(idempotency_key)
        # Use a marker outside UTF-8 so legacy keys cannot collide with the new namespace.
        key_hash = hashlib.sha256(b"\xff" + idempotency_key.encode("utf-8")).hexdigest()
        existing = session.scalar(
            select(WorkspaceLeaseRenewal)
            .where(
                WorkspaceLeaseRenewal.lease_id == lease.id,
                WorkspaceLeaseRenewal.idempotency_key_hash.in_((key_hash, legacy_key)),
            )
            .with_for_update()
        )
        requested_end = _normalize_end(expected_end_at) if expected_end_at is not None else None
        if existing is not None:
            requested_minutes = (
                240 if duration_minutes is None and existing.idempotency_key_hash == legacy_key
                else duration_minutes
            )
            if (
                existing.requested_duration_minutes != requested_minutes
                or existing.requested_end_at != requested_end
            ):
                raise AppError(
                    "LEASE_IDEMPOTENCY_KEY_REUSED",
                    "Renewal idempotency key was used with different parameters",
                    status_code=409,
                )
            session.commit()
            return lease
        if lease.expected_end_at <= _now():
            raise AppError("LEASE_EXPIRED", "Workspace lease has expired", status_code=409)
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
        environment = session.get(RemoteEnvironment, lease.remote_environment_id)
        if environment is not None and environment.asset_list_enabled:
            instance = session.get(WorkspaceInstance, lease.workspace_instance_id)
            if instance is None or not asset_is_member(session, environment, instance):
                raise AppError(
                    "WORKSPACE_SESSION_INCONSISTENT",
                    "Workspace session state requires administrator review",
                    409,
                )
        policy = read_duration_policy(session)
        minutes = policy.default_renew_minutes if duration_minutes is None else duration_minutes
        if not 1 <= minutes <= policy.max_minutes:
            raise AppError("LEASE_DURATION_INVALID", "Lease duration is invalid", status_code=422)
        now = _now()
        if expected_end_at is not None:
            assert requested_end is not None
            if requested_end <= now or requested_end > now + timedelta(
                minutes=policy.max_minutes
            ):
                raise AppError(
                    "LEASE_DURATION_INVALID", "Lease end time is invalid", status_code=422
                )
            # An absolute end time makes safe retries idempotent.
            lease.expected_end_at = max(lease.expected_end_at, requested_end)
        else:
            lease.expected_end_at = max(lease.expected_end_at, now) + timedelta(
                minutes=minutes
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
    proxmox_provider: ProxmoxProvider | None = None,
    directory_cleaner: LeaseDirectoryCleaner | None = None,
    defer_registered_completion: bool = False,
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
        failed_handoff_candidate = (
            not force
            and _has_committed_handoff_claim(session, lease.id)
            and not _active_session_exists(session, lease.id)
            and not _has_connected_intent(session, lease.id)
            and not _has_pending_launch_intent(session, lease.id)
        )
        failed_handoff_no_session = failed_handoff_candidate and (
            lease.status == WorkspaceLeaseStatus.LEASED
            or safe_no_session_release_eligible(session, lease)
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
        now = _now()
        expired_at_request = not force and lease.expected_end_at <= now
        if failed_handoff_no_session:
            # A consumed handoff with no CONNECTED fact never exposed a user
            # tunnel, so the ordinary release action starts the same bounded
            # no-session safety clock without inventing a disconnect witness.
            lease.disconnect_requested_at = now
        new_release_reason = (
            "lease_expired"
            if expired_at_request
            else (release_reason or ("admin_force_release" if force else "user_release"))
        )
        revoke_reason = (
            "LEASE_EXPIRED"
            if expired_at_request
            else ("FORCE_RELEASED" if force else "LEASE_RELEASED")
        )
        previous_status = _begin_release_fence(
            session,
            lease=lease,
            instance=instance,
            release_reason=new_release_reason,
            force_release_requested=force,
            now=now,
        )
        active_session = _active_session_exists(session, lease.id)
        # A consumed claim with no CONNECTED/RemoteSession fact is the known
        # failed-handoff no-session path.  Do not preserve that claim as if a
        # tunnel might still exist; the queued revoke plus bounded no-session
        # completion is precisely what closes this race safely.
        external_session_may_exist = (
            False
            if failed_handoff_no_session
            else active_session or _external_session_may_exist(session, lease.id)
        )
        if not force:
            from app.guacamole.service import has_pending_launch_claims

            if has_pending_launch_claims(session, lease.id):
                raise AppError(
                    "LEASE_STATE_CONFLICT",
                    "Lease has an unconsumed Guacamole launch claim",
                    status_code=409,
                )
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
        # Force/expiry release fences file streams immediately. An ordinary
        # release leaves a live stream alone for the bounded completion gate;
        # this avoids truncating a transfer merely because the user clicked
        # release and lets the worker cancel it only after the grace window.
        if force or expired_at_request:
            cancel_lease_transfers(
                session,
                lease.id,
                reason_code="TRANSFER_FORCE_CANCELLED" if force else "TRANSFER_EXPIRED",
            )
        action = "LEASE_FORCE_RELEASE_REQUESTED" if force else "LEASE_RELEASE_REQUESTED"
        summary = {
            "from_status": previous_status.value,
            "workspace_instance_id": str(instance.id),
            "remote_environment_id": str(lease.remote_environment_id),
            "owner_user_id": str(lease.user_id),
            "active_session": external_session_may_exist,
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
        if external_session_may_exist:
            return lease
        # No external session existed, so the release can complete in the
        # same request after the durable transition.  The completion gate may
        # perform a bounded PVE refresh outside its transaction.
        try:
            return complete_release(
                session,
                lease.id,
                actor_user_id=user_id,
                source_ip=source_ip,
                without_disconnect_witness=failed_handoff_no_session,
                no_session_established=True,
                defer_registered_completion=defer_registered_completion,
                proxmox_provider=proxmox_provider,
                directory_cleaner=directory_cleaner,
            )
        except AppError as completion_error:
            # A durable revoke still in READY/RETRYABLE/IN_FLIGHT state is a
            # normal asynchronous release outcome, not a failed user action.
            # Keep the lease fenced in RELEASING for the worker.  Other errors
            # (configuration, binding, or an unexpected fact) remain visible
            # to the caller and fail closed.
            if completion_error.code not in {
                "GUACAMOLE_REVOKE_PENDING",
                "LEASE_DISCONNECT_WITNESS_REQUIRED",
                "LEASE_SESSIONS_ACTIVE",
                "FILE_TRANSFER_PENDING",
            }:
                raise
            session.rollback()
            return _locked_lease(session, lease.id)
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


def revoke_unauthorized_lease(session: Session, lease_id: UUID) -> bool:
    """Fence one active lease after its last effective hospital grant is lost."""

    if not hospital_access_enforced():
        return False

    try:
        lock_hospital_access(session)
        lease = _locked_lease(session, lease_id)
        if lease.status not in RENEWABLE_LEASE_STATUSES:
            session.rollback()
            return False
        try:
            require_lease_hospital_access(session, lease, locked=True)
        except AppError as error:
            if error.code != "HOSPITAL_ACCESS_DENIED":
                raise
        else:
            session.rollback()
            return False

        instance = session.get(WorkspaceInstance, lease.workspace_instance_id)
        assert instance is not None
        external_session = _active_session_exists(session, lease.id) or _external_session_may_exist(
            session, lease.id
        )
        previous_status = _begin_release_fence(
            session,
            lease=lease,
            instance=instance,
            release_reason="hospital_access_revoked",
            force_release_requested=True,
            now=_now(),
        )
        from app.guacamole.service import cancel_guacamole_facts

        cancel_guacamole_facts(
            session,
            lease_id=lease.id,
            reason="FORCE_RELEASED",
            cancel_connected=True,
            preserve_committed_handoff=external_session,
            required_for_release=True,
            release_generation=lease.release_generation,
        )
        cancel_lease_transfers(session, lease.id, reason_code="TRANSFER_FORCE_CANCELLED")
        _audit(
            session,
            actor_user_id=None,
            action="LEASE_HOSPITAL_ACCESS_RELEASE_REQUESTED",
            object_type="WORKSPACE_LEASE",
            object_id=lease.id,
            summary={
                "from_status": previous_status.value,
                "reason": "hospital_access_revoked",
                "workspace_instance_id": str(instance.id),
                "remote_environment_id": str(lease.remote_environment_id),
                "owner_user_id": str(lease.user_id),
                "external_session": external_session,
            },
        )
        session.commit()
        return True
    except Exception:
        session.rollback()
        raise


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
        _free_instance(session, instance, lease_id=lease.id)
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


def _release_terminal_status(lease: WorkspaceLease) -> WorkspaceLeaseStatus:
    if lease.release_reason == "lease_expired":
        return WorkspaceLeaseStatus.EXPIRED
    if lease.force_release_requested:
        return WorkspaceLeaseStatus.FORCE_RELEASED
    return WorkspaceLeaseStatus.RELEASED


def _release_origin_status(
    session: Session,
    *,
    lease: WorkspaceLease,
    fallback: WorkspaceLeaseStatus,
) -> str:
    """Recover the status at the durable release-fence transition for audit.

    Completion normally runs in a later worker transaction, after the lease
    is already ``RELEASING``.  The request audit is the durable record of the
    user/expiry transition and keeps the terminal audit useful without adding
    another mutable lifecycle column.
    """

    summary = session.scalar(
        select(AuditLog.change_summary)
        .where(
            AuditLog.object_type == "WORKSPACE_LEASE",
            AuditLog.object_id == lease.id,
            AuditLog.action.in_(
                (
                    "LEASE_RELEASE_REQUESTED",
                    "LEASE_FORCE_RELEASE_REQUESTED",
                    "LEASE_EXPIRY_RELEASE_REQUESTED",
                    "LEASE_HOSPITAL_ACCESS_RELEASE_REQUESTED",
                )
            ),
        )
        .order_by(AuditLog.occurred_at.desc())
        .limit(1)
    )
    if isinstance(summary, dict):
        value = summary.get("from_status")
        if isinstance(value, str) and value:
            return value
    return fallback.value


def _release_reuse_decision(
    session: Session,
    *,
    lease: WorkspaceLease,
    actor_user_id: UUID | None,
    source_ip: str | None,
    proxmox_provider: ProxmoxProvider | None,
    directory_cleaner: LeaseDirectoryCleaner | None,
    settings: Settings | None = None,
    proxmox_refresh_deadline: float | None = None,
) -> tuple[WorkspaceLease, WorkspaceInstance, ReuseDecision]:
    """Evaluate reuse and refresh PVE only outside the transaction lock."""

    effective_settings = settings or get_settings()
    instance = session.get(WorkspaceInstance, lease.workspace_instance_id)
    environment = session.get(RemoteEnvironment, lease.remote_environment_id)
    if instance is None or environment is None:
        raise AppError(
            "WORKSPACE_CONFIGURATION_INCOMPLETE",
            "Workspace binding is incomplete",
            status_code=422,
        )
    pool = (
        session.get(WorkspacePool, environment.workspace_pool_id)
        if environment.workspace_pool_id is not None
        else None
    )
    decision = evaluate_reuse(
        session,
        lease,
        instance,
        environment,
        pool,
        directory_cleaner=directory_cleaner,
        proxmox_snapshot_max_age_seconds=effective_settings.proxmox_snapshot_max_age_seconds,
    )
    if (
        proxmox_provider is None
        or "PROXMOX_UNSAFE" not in decision.reason_codes
        or "CONFIGURATION_INVALID" in decision.reason_codes
        or not instance.proxmox_node
        or instance.proxmox_vm_id is None
    ):
        return lease, instance, decision
    pve_reasons = proxmox_snapshot_reason_codes(
        instance,
        now=_now(),
        max_age_seconds=effective_settings.proxmox_snapshot_max_age_seconds,
    )
    if not any(
        reason in pve_reasons for reason in {"INSTANCE_PROXMOX_STALE", "INSTANCE_PROXMOX_ERROR"}
    ):
        # A fresh STOPPED/PAUSED/UNKNOWN observation is already a positive
        # fail-closed fact; avoid repeatedly querying PVE until an operator or
        # the normal freshness cycle obtains a new observation.
        return lease, instance, decision

    # The read-only provider call must not run while a lease or instance row is
    # locked.  Refresh failure is itself a fail-closed reuse result; the lease
    # can still reach its correct terminal reason while the instance remains
    # CLEANUP_REQUIRED.
    instance_id = instance.id
    release_generation = lease.release_generation
    release_binding = lease.release_binding_fingerprint
    refresh_actor = actor_user_id or lease.user_id
    refresh_deadline = proxmox_refresh_deadline
    if refresh_deadline is None:
        refresh_deadline = time.monotonic() + effective_settings.proxmox_refresh_budget_seconds
    remaining_seconds = refresh_deadline - time.monotonic()
    if remaining_seconds <= 0:
        return lease, instance, decision
    session.rollback()
    try:
        refresh_workspace_instance(
            session,
            instance_id=instance_id,
            actor_user_id=refresh_actor,
            provider=proxmox_provider,
            trigger="RELEASE",
            service_actor="RELEASE",
            timeout_seconds=min(
                remaining_seconds,
                effective_settings.proxmox_timeout_seconds,
                PROXMOX_CALL_TIMEOUT_MAX_SECONDS,
            ),
            source_ip=source_ip,
        )
    except AppError:
        # ``refresh_workspace_instance`` persists its redacted failure audit.
        # Re-read the release state before applying the cleanup decision.
        session.rollback()

    lease = _locked_lease(session, lease.id)
    if lease.status != WorkspaceLeaseStatus.RELEASING:
        raise AppError("LEASE_STATE_CONFLICT", "Lease is not waiting for release", status_code=409)
    if (
        lease.release_generation != release_generation
        or lease.release_binding_fingerprint != release_binding
    ):
        raise AppError(
            "LEASE_RELEASE_FENCE_CHANGED",
            "Lease release state changed during external status refresh",
            status_code=409,
        )
    instance = session.get(WorkspaceInstance, lease.workspace_instance_id)
    environment = session.get(RemoteEnvironment, lease.remote_environment_id)
    if instance is None or environment is None:  # pragma: no cover - FK invariant
        raise AppError("WORKSPACE_CONFIGURATION_INCOMPLETE", "Workspace binding is incomplete", 422)
    pool = (
        session.get(WorkspacePool, environment.workspace_pool_id)
        if environment.workspace_pool_id is not None
        else None
    )
    return (
        lease,
        instance,
        evaluate_reuse(
            session,
            lease,
            instance,
            environment,
            pool,
            directory_cleaner=directory_cleaner,
            proxmox_snapshot_max_age_seconds=effective_settings.proxmox_snapshot_max_age_seconds,
        ),
    )


def registered_release_requires_api() -> ColumnElement[bool]:
    """Listed, registered assets must validate their binding against the API's current catalog."""
    return WorkspaceLease.workspace_instance.has(
        WorkspaceInstance.registration_source_marker.is_not(None)
    ) & WorkspaceLease.remote_environment.has(RemoteEnvironment.asset_list_enabled.is_(True))


def _api_owns_locked_release(session: Session, lease_id: UUID) -> bool:
    return session.scalar(
        select(WorkspaceLease.id).where(
            WorkspaceLease.id == lease_id, registered_release_requires_api()
        )
    ) is not None


def finalize_registered_release(
    session: Session,
    lease_id: UUID,
    *,
    settings: Settings,
    proxmox_provider: ProxmoxProvider | None = None,
    proxmox_refresh_deadline: float | None = None,
) -> bool:
    """Resume the original committed release with the API's registration and transfer settings."""
    # Take the same locks as an incoming disconnect before opening the
    # repeatable-read snapshot used to classify that witness.
    lease = _locked_lease(session, lease_id)
    if lease.status != WorkspaceLeaseStatus.RELEASING or not _api_owns_locked_release(
        session, lease_id
    ):
        return False
    total, closed = session.execute(
        select(func.count(RemoteSession.id), func.count(RemoteSession.disconnected_at))
        .where(RemoteSession.lease_id == lease.id)
    ).one()
    if total != closed:
        return False
    return finish_observed_release(
        session, lease, disconnect_seen=bool(closed), now=_now(), settings=settings,
        proxmox_provider=proxmox_provider, proxmox_refresh_deadline=proxmox_refresh_deadline,
    ).status in TERMINAL_LEASE_STATUSES


def finish_observed_release(
    session: Session,
    lease: WorkspaceLease,
    *,
    disconnect_seen: bool,
    now: datetime,
    settings: Settings,
    proxmox_provider: ProxmoxProvider | None = None,
    proxmox_refresh_deadline: float | None = None,
    directory_cleaner: LeaseDirectoryCleaner | None = None,
    defer_registered_completion: bool = False,
) -> WorkspaceLease:
    """Use the same disconnect and bounded expiry proof on either completion role."""
    expiry_timeout = (
        lease.release_reason == "lease_expired"
        and (lease.last_activity_at or lease.expected_end_at)
        + timedelta(seconds=settings.guacamole_disconnect_alert_seconds) <= now
    )
    return complete_release(
        session,
        lease.id,
        without_disconnect_witness=not disconnect_seen,
        no_session_established=not disconnect_seen,
        no_session_started_at=lease.last_activity_at or now,
        allow_expiry_no_session=expiry_timeout,
        settings=settings,
        proxmox_provider=proxmox_provider,
        proxmox_refresh_deadline=proxmox_refresh_deadline,
        directory_cleaner=directory_cleaner,
        defer_registered_completion=defer_registered_completion,
    )


def complete_release(
    session: Session,
    lease_id: UUID,
    *,
    actor_user_id: UUID | None = None,
    source_ip: str | None = None,
    without_disconnect_witness: bool = False,
    no_session_started_at: datetime | None = None,
    no_session_established: bool = False,
    allow_expiry_no_session: bool = False,
    defer_registered_completion: bool = False,
    proxmox_provider: ProxmoxProvider | None = None,
    directory_cleaner: LeaseDirectoryCleaner | None = None,
    settings: Settings | None = None,
    proxmox_refresh_deadline: float | None = None,
) -> WorkspaceLease:
    """Finish a RELEASING lease after the external session is gone.

    ``without_disconnect_witness`` is reserved for the bounded no-session
    path.  ``no_session_established`` is used only when the release transition
    has proved that no tunnel/session fact was ever created; it is not a
    bypass for an active or unknown external session.
    """

    lease = _locked_lease(session, lease_id)
    if lease.status in TERMINAL_LEASE_STATUSES:
        return lease
    if lease.status != WorkspaceLeaseStatus.RELEASING:
        raise AppError("LEASE_STATE_CONFLICT", "Lease is not waiting for release", status_code=409)
    if defer_registered_completion and _api_owns_locked_release(session, lease_id):
        # The release fence and revoke delivery were committed before reaching
        # this point. The API can finish the same row after a process restart.
        return lease

    from app.collaboration.service import admission_fenced

    if admission_fenced(session, lease.id):
        raise AppError(
            "COLLABORATION_CLOSE_PENDING", "Collaboration connections are still being closed", 409
        )

    # A normal release gives protocol-observed streams a bounded opportunity
    # to finish. Force and expiry paths are different safety fences and cancel
    # immediately. No transfer watcher or browser signal is used here: the
    # durable START row is the sole concurrency fact.
    from app.workspaces.file_transfer import MIN_HOST_FREE_BYTES, FileTransferService

    transfer_service = FileTransferService(
        session,
        transfer_root=Path("."),
        host_free_bytes=MIN_HOST_FREE_BYTES,
    )
    active_transfer_count = transfer_service.active_count(lease.id)
    if active_transfer_count:
        immediate_cancel = lease.force_release_requested or lease.release_reason == "lease_expired"
        if immediate_cancel:
            cancel_lease_transfers(
                session,
                lease.id,
                reason_code=(
                    "TRANSFER_FORCE_CANCELLED"
                    if lease.force_release_requested
                    else "TRANSFER_EXPIRED"
                ),
            )
            session.flush()
        else:
            now = _now()
            release_started_at = lease.last_activity_at or lease.updated_at
            deadline = release_started_at + timedelta(
                seconds=get_settings().file_transfer_release_wait_seconds
            )
            if now < deadline:
                raise AppError(
                    "FILE_TRANSFER_PENDING",
                    "File transfers are still finishing",
                    status_code=409,
                )
            cancel_lease_transfers(session, lease.id, reason_code="TRANSFER_RELEASE_TIMEOUT")
            session.flush()

    active_session = _active_session_exists(session, lease.id)
    external_session = _external_session_may_exist(session, lease.id)
    revoke_query = select(GuacamoleRevokeOutbox).where(GuacamoleRevokeOutbox.lease_id == lease.id)
    if lease.release_generation is not None:
        revoke_query = revoke_query.where(
            GuacamoleRevokeOutbox.required_for_release.is_(True),
            GuacamoleRevokeOutbox.release_generation == lease.release_generation,
        )
    revoke_rows = list(session.scalars(revoke_query.with_for_update()).all())
    revoke_statuses = [row.status for row in revoke_rows]
    if revoke_statuses and not all(status == "SUCCEEDED" for status in revoke_statuses):
        raise AppError(
            "GUACAMOLE_REVOKE_PENDING",
            "Remote session revocation is still pending",
            status_code=409,
        )
    if not revoke_statuses and (
        lease.release_generation is None
        or lease.release_binding_fingerprint is None
        or active_session
        or external_session
    ):
        raise AppError(
            "GUACAMOLE_REVOKE_PENDING",
            "Remote session revocation is still pending",
            status_code=409,
        )
    if active_session:
        raise AppError(
            "LEASE_SESSIONS_ACTIVE", "Lease still has an active remote session", status_code=409
        )
    external_fact_closed_by_revoke = False
    if external_session and revoke_statuses and allow_expiry_no_session:
        # A committed/consumed handoff can race the connect listener and leave
        # no RemoteSession row.  Once the current release generation has been
        # durably delivered, cancel those in-flight facts before evaluating
        # reuse; the Gateway acknowledgement is the positive closure proof in
        # this no-session path.
        from app.guacamole.service import cancel_guacamole_facts

        cancel_guacamole_facts(
            session,
            lease_id=lease.id,
            reason=(
                "LEASE_EXPIRED"
                if lease.release_reason == "lease_expired"
                else ("FORCE_RELEASED" if lease.force_release_requested else "LEASE_RELEASED")
            ),
            cancel_connected=True,
        )
        session.flush()
        external_session = _external_session_may_exist(session, lease.id)
        external_fact_closed_by_revoke = not external_session
    if external_session:
        raise AppError(
            "LEASE_DISCONNECT_WITNESS_REQUIRED",
            "A disconnect witness or safe no-session timeout is required",
            status_code=409,
        )
    if external_fact_closed_by_revoke:
        without_disconnect_witness = True
        no_session_established = True
    if without_disconnect_witness and not (
        no_session_established
        or safe_no_session_release_eligible(
            session,
            lease,
            requested_at=no_session_started_at,
        )
    ):
        raise AppError(
            "LEASE_DISCONNECT_WITNESS_REQUIRED",
            "A disconnect witness or safe no-session timeout is required",
            status_code=409,
        )

    effective_settings = settings or get_settings()
    refresh_deadline = proxmox_refresh_deadline
    if proxmox_provider is not None and refresh_deadline is None:
        refresh_deadline = time.monotonic() + effective_settings.proxmox_refresh_budget_seconds
    lease, instance, decision = _release_reuse_decision(
        session,
        lease=lease,
        actor_user_id=actor_user_id,
        source_ip=source_ip,
        proxmox_provider=proxmox_provider,
        directory_cleaner=directory_cleaner,
        settings=effective_settings,
        proxmox_refresh_deadline=refresh_deadline,
    )
    if admission_fenced(session, lease.id):
        raise AppError(
            "COLLABORATION_CLOSE_PENDING", "Collaboration connections are still being closed", 409
        )
    previous_status = lease.status
    release_origin_status = _release_origin_status(
        session,
        lease=lease,
        fallback=previous_status,
    )
    now = _now()
    lease.status = _release_terminal_status(lease)
    lease.released_at = now
    lease.last_activity_at = now
    lease.version += 1
    _free_instance(session, instance, lease_id=lease.id, reuse_status=decision.status)
    if (
        decision.status == WorkspaceReuseStatus.READY
        and instance.status == WorkspaceInstanceStatus.AVAILABLE
    ):
        from app.workspaces.vm_power import mark_released

        mark_released(session, instance, now)
    from app.guacamole.service import cancel_guacamole_facts

    cancel_guacamole_facts(
        session,
        lease_id=lease.id,
        reason=(
            "LEASE_EXPIRED"
            if lease.status == WorkspaceLeaseStatus.EXPIRED
            else ("FORCE_RELEASED" if lease.force_release_requested else "LEASE_RELEASED")
        ),
        cancel_connected=True,
    )
    if lease.status == WorkspaceLeaseStatus.EXPIRED:
        action = "LEASE_EXPIRED"
    elif without_disconnect_witness:
        action = "LEASE_NO_SESSION_RELEASED"
    else:
        action = "LEASE_FORCE_RELEASED" if lease.force_release_requested else "LEASE_RELEASED"
    _audit(
        session,
        actor_user_id=actor_user_id,
        action=action,
        object_type="WORKSPACE_LEASE",
        object_id=lease.id,
        source_ip=source_ip,
        summary={
            "from_status": release_origin_status,
            "workspace_instance_id": str(instance.id),
            "remote_environment_id": str(lease.remote_environment_id),
            "owner_user_id": str(lease.user_id),
            "active_session": False,
            "force_requested": lease.force_release_requested,
            "disconnect_witness": not without_disconnect_witness,
            "no_session_established": without_disconnect_witness or no_session_established,
            "reuse_status": decision.status.value,
            "asset_binding_hash": binding_hash(instance),
            "reuse_reason_codes": list(decision.reason_codes),
            "directory_cleanup": decision.cleanup_reason_code,
            **_reason_summary(lease.release_reason),
        },
    )
    session.commit()
    return lease


def force_release_revoke_delivered(session: Session, lease_id: UUID) -> bool:
    """Require durable Gateway acknowledgement before freeing a force-released slot."""

    lease = session.scalar(
        select(WorkspaceLease).where(WorkspaceLease.id == lease_id).with_for_update()
    )
    if lease is None:
        return False
    revoke_query = select(GuacamoleRevokeOutbox).where(GuacamoleRevokeOutbox.lease_id == lease_id)
    if lease.release_generation is not None:
        revoke_query = revoke_query.where(
            GuacamoleRevokeOutbox.required_for_release.is_(True),
            GuacamoleRevokeOutbox.release_generation == lease.release_generation,
        )
    statuses = [row.status for row in session.scalars(revoke_query.with_for_update()).all()]
    return bool(statuses) and all(status == "SUCCEEDED" for status in statuses)


def release_recovery_diagnostics(session: Session, lease_id: UUID) -> dict[str, object]:
    """Return fixed, de-identified release-fence diagnostics for administrators."""

    from app.collaboration.service import open_collaboration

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
        elif (collaboration := open_collaboration(session, lease.id)) and (
            collaboration.state == "stopping"
        ):
            release_delivery_status = "WAITING_FOR_DISCONNECT"
            blocker_reason = (
                "COLLABORATION_FINALIZING"
                if collaboration.close_witness_id is not None
                else "COLLABORATION_CLOSE_PENDING"
            )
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
    lock_hospital_access(session)
    lease = _locked_lease(session, lease_id)
    require_lease_hospital_access(session, lease, locked=True)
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


def expire_due_leases(
    session: Session,
    *,
    now: datetime | None = None,
    proxmox_provider: ProxmoxProvider | None = None,
    directory_cleaner: LeaseDirectoryCleaner | None = None,
    settings: Settings | None = None,
    proxmox_refresh_deadline: float | None = None,
    defer_registered_completion: bool = False,
) -> int:
    """Fence every due active lease through the normal release generation.

    The worker deliberately does not free a slot in this scan.  It first
    records the expiry fence and queues any required Gateway revokes; the
    normal completion gate then performs witness, PVE, binding, and cleanup
    checks before returning capacity.
    """

    current = _normalize_end(now or _now())
    effective_settings = settings or get_settings()
    refresh_deadline = proxmox_refresh_deadline
    if proxmox_provider is not None and refresh_deadline is None:
        refresh_deadline = time.monotonic() + effective_settings.proxmox_refresh_budget_seconds
    due = select(WorkspaceLease.id).where(
        WorkspaceLease.status.in_((*RENEWABLE_LEASE_STATUSES, WorkspaceLeaseStatus.RELEASING)),
        WorkspaceLease.expected_end_at <= current,
    )
    if defer_registered_completion:
        # A due API-owned release still needs its expiry fence/revokes once.
        # After that, a pending witness must not occupy the front of each expiry batch.
        already_expired = select(AuditLog.id).where(
            AuditLog.object_id == WorkspaceLease.id,
            AuditLog.object_type == "WORKSPACE_LEASE",
            AuditLog.action == "LEASE_EXPIRY_RELEASE_REQUESTED",
        ).exists()
        due = due.where(or_(
            WorkspaceLease.status != WorkspaceLeaseStatus.RELEASING,
            ~registered_release_requires_api(),
            (WorkspaceLease.release_generation.is_not(None)
             & WorkspaceLease.release_binding_fingerprint.is_not(None) & ~already_expired),
        ))
    lease_ids = list(
        session.scalars(
            due
            .order_by(WorkspaceLease.expected_end_at, WorkspaceLease.id)
            .limit(effective_settings.workspace_expiry_scan_batch_size)
        ).all()
    )
    transitioned = 0
    finalized = 0
    blocked = 0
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
                WorkspaceLeaseStatus.IN_USE,
                WorkspaceLeaseStatus.DISCONNECTED,
                WorkspaceLeaseStatus.RELEASING,
            }
            or lease.expected_end_at > current
        ):
            continue

        instance = session.get(WorkspaceInstance, lease.workspace_instance_id)
        assert instance is not None
        previous_status = lease.status
        was_releasing = lease.status == WorkspaceLeaseStatus.RELEASING
        if not was_releasing:
            try:
                _begin_release_fence(
                    session,
                    lease=lease,
                    instance=instance,
                    release_reason="lease_expired",
                    force_release_requested=False,
                    now=current,
                )
            except AppError:
                session.rollback()
                blocked += 1
                continue
            transitioned += 1
            expired += 1
        else:
            if lease.release_reason is None:
                lease.release_reason = "lease_expired"
            if lease.release_generation is None or lease.release_binding_fingerprint is None:
                # An older RELEASING row without a complete pair is a
                # legacy fence blocker.  Do not invent a generation or
                # promote a historical revoke row on its behalf.
                session.rollback()
                blocked += 1
                blocked_releasing += 1
                continue
            # An older release may have created its revoke row before the
            # generation fence was introduced.  Promote only rows belonging
            # to this release reason; reconnect housekeeping must stay outside
            # the expiry fence and cannot block current safe reuse.
            legacy_release_rows = session.scalars(
                select(GuacamoleRevokeOutbox)
                .where(
                    GuacamoleRevokeOutbox.lease_id == lease.id,
                    GuacamoleRevokeOutbox.required_for_release.is_(False),
                    GuacamoleRevokeOutbox.release_generation.is_(None),
                    GuacamoleRevokeOutbox.reason.in_(
                        ("LEASE_RELEASED", "FORCE_RELEASED", "LEASE_EXPIRED")
                    ),
                )
                .with_for_update()
            ).all()
            for row in legacy_release_rows:
                row.required_for_release = True
                row.release_generation = lease.release_generation
            if instance.status not in PROTECTED_INSTANCE_STATUSES:
                instance.status = WorkspaceInstanceStatus.RELEASING

        external_session = _active_session_exists(session, lease.id) or _external_session_may_exist(
            session, lease.id
        )
        from app.guacamole.service import cancel_guacamole_facts

        cancel_guacamole_facts(
            session,
            lease_id=lease.id,
            reason="LEASE_EXPIRED",
            cancel_connected=True,
            preserve_committed_handoff=external_session,
            required_for_release=True,
            release_generation=lease.release_generation,
        )
        cancel_lease_transfers(session, lease.id, reason_code="TRANSFER_EXPIRED")
        _audit(
            session,
            actor_user_id=None,
            action="LEASE_EXPIRY_RELEASE_REQUESTED",
            object_type="WORKSPACE_LEASE",
            object_id=lease.id,
            summary={
                "from_status": previous_status.value,
                "reason": "lease_expired",
                "workspace_instance_id": str(instance.id),
                "remote_environment_id": str(lease.remote_environment_id),
                "owner_user_id": str(lease.user_id),
                "external_session": external_session,
            },
        )
        session.commit()

        # A due lease without any external session can finish immediately after
        # the durable fence.  A tunnel-bearing lease is revisited by the
        # revoke worker after its positive disconnect witness.
        if not external_session:
            try:
                completed = complete_release(
                    session,
                    lease.id,
                    without_disconnect_witness=True,
                    no_session_established=True,
                    no_session_started_at=current,
                    defer_registered_completion=defer_registered_completion,
                    proxmox_provider=proxmox_provider,
                    directory_cleaner=directory_cleaner,
                    settings=effective_settings,
                    proxmox_refresh_deadline=refresh_deadline,
                )
                if completed.status in TERMINAL_LEASE_STATUSES:
                    finalized += 1
                    if was_releasing:
                        finalized_releasing += 1
            except AppError:
                session.rollback()
                blocked += 1
                if was_releasing:
                    blocked_releasing += 1
        elif lease.status == WorkspaceLeaseStatus.RELEASING:
            blocked += 1
            if was_releasing:
                blocked_releasing += 1

    session.commit()
    logger.info(
        "LEASE_EXPIRY_SCAN candidates=%s transitioned=%s finalized=%s blocked=%s "
        "expired=%s finalized_releasing=%s blocked_releasing=%s",
        len(lease_ids),
        transitioned,
        finalized,
        blocked,
        expired,
        finalized_releasing,
        blocked_releasing,
    )
    # The return value counts due leases fenced in this scan, not internal
    # completion attempts for the same lease.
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
    "revoke_unauthorized_lease",
]
