"""Transactional workspace selection and lease lifecycle operations.

This module owns the database side of scheduling.  Proxmox and Guacamole are
intentionally absent; later adapters may call the state-transition helpers.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, NoReturn
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.errors import AppError
from app.core.config import get_settings
from app.db.models import (
    AuditLog,
    Hospital,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    RemoteSession,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
    WorkspacePool,
)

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


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _audit(
    session: Session,
    *,
    actor_user_id: UUID | None,
    action: str,
    object_id: UUID | None,
    result: str = "SUCCESS",
    source_ip: str | None = None,
    summary: dict[str, Any] | None = None,
) -> None:
    session.add(
        AuditLog(
            actor_user_id=actor_user_id,
            action=action,
            object_type="WORKSPACE_LEASE" if object_id is not None else "WORKSPACE",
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
    object_id: UUID | None,
    source_ip: str | None,
    error: AppError,
) -> NoReturn:
    session.rollback()
    _audit(
        session,
        actor_user_id=actor_user_id,
        action=action,
        object_id=object_id,
        result="FAILURE",
        source_ip=source_ip,
        summary={"error_code": error.code},
    )
    session.commit()
    raise error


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
    return environment


def _candidate_instances(
    session: Session, environment: RemoteEnvironment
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
            .where(WorkspacePool.enabled.is_(True))
        )
    # The row lock is part of the same transaction as lease and slot writes.
    return list(session.scalars(query.order_by(WorkspaceInstance.id).with_for_update()).all())


def _matching_instances(
    session: Session, environment: RemoteEnvironment
) -> list[WorkspaceInstance]:
    query = select(WorkspaceInstance)
    if environment.workspace_policy == WorkspacePolicy.DEDICATED:
        query = query.where(WorkspaceInstance.dedicated_environment_id == environment.id)
    else:
        query = query.where(WorkspaceInstance.pool_id == environment.workspace_pool_id)
    return list(session.scalars(query).all())


def _free_instance(session: Session, instance: WorkspaceInstance) -> None:
    session.execute(
        delete(WorkspaceLeaseSlot).where(WorkspaceLeaseSlot.workspace_instance_id == instance.id)
    )
    if instance.status not in PROTECTED_INSTANCE_STATUSES:
        instance.status = WorkspaceInstanceStatus.AVAILABLE


def acquire_lease(
    session: Session,
    *,
    environment_id: UUID,
    user_id: UUID,
    duration_minutes: int | None = None,
    reason: str | None = None,
    ticket_no: str | None = None,
    source_ip: str | None = None,
) -> WorkspaceLease:
    """Acquire one candidate in one DB transaction, including its slot."""

    now = _now()
    settings = get_settings()
    minutes = duration_minutes or settings.workspace_lease_ttl_seconds // 60
    if minutes < 1 or minutes * 60 > settings.workspace_renewal_max_seconds:
        raise AppError("LEASE_DURATION_INVALID", "Lease duration is invalid", status_code=422)
    try:
        environment = _environment_for_acquisition(session, environment_id)
        candidates = _candidate_instances(session, environment)
        selected = None
        for candidate in candidates:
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
            matching = _matching_instances(session, environment)
            code = (
                "VM_OFFLINE"
                if matching
                and all(item.status == WorkspaceInstanceStatus.OFFLINE for item in matching)
                else "WORKSPACE_BUSY"
            )
            error = AppError(code, "No workspace instance is currently available", status_code=409)
            _fail_with_audit(
                session,
                actor_user_id=user_id,
                action="LEASE_ACQUIRE_FAILED",
                object_id=environment_id,
                source_ip=source_ip,
                error=error,
            )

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
        session.add(lease)
        session.flush()
        selected.status = WorkspaceInstanceStatus.LEASED
        session.add(WorkspaceLeaseSlot(workspace_instance_id=selected.id, lease_id=lease.id))
        session.flush()
        _audit(
            session,
            actor_user_id=user_id,
            action="LEASE_ACQUIRED",
            object_id=lease.id,
            source_ip=source_ip,
            summary={
                "workspace_instance_id": str(selected.id),
                "remote_environment_id": str(environment.id),
            },
        )
        session.commit()
        return lease
    except AppError:
        raise
    except IntegrityError as exc:
        session.rollback()
        _audit(
            session,
            actor_user_id=user_id,
            action="LEASE_ACQUIRE_FAILED",
            object_id=environment_id,
            result="FAILURE",
            source_ip=source_ip,
            summary={"error_code": "WORKSPACE_BUSY"},
        )
        session.commit()
        raise AppError(
            "WORKSPACE_BUSY", "No workspace instance is currently available", 409
        ) from exc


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
    expected_end_at: datetime | None = None,
    source_ip: str | None = None,
) -> WorkspaceLease:
    try:
        lease = _locked_lease(session, lease_id)
        if lease.user_id != user_id:
            raise AppError("LEASE_FORBIDDEN", "Lease belongs to another user", status_code=403)
        if lease.status in TERMINAL_LEASE_STATUSES:
            raise AppError("LEASE_NOT_ACTIVE", "Lease is no longer active", status_code=409)
        settings = get_settings()
        if duration_minutes < 1 or duration_minutes * 60 > settings.workspace_renewal_max_seconds:
            raise AppError("LEASE_DURATION_INVALID", "Lease duration is invalid", status_code=422)
        now = _now()
        if expected_end_at is not None:
            requested_end = _normalize_end(expected_end_at)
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
        _audit(
            session,
            actor_user_id=user_id,
            action="LEASE_RENEWED",
            object_id=lease.id,
            source_ip=source_ip,
            summary={"status": lease.status.value},
        )
        session.commit()
        return lease
    except AppError as error:
        _fail_with_audit(
            session,
            actor_user_id=user_id,
            action="LEASE_RENEW_FAILED",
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
        if not force and lease.user_id != user_id:
            raise AppError("LEASE_FORBIDDEN", "Lease belongs to another user", status_code=403)
        if lease.status in TERMINAL_LEASE_STATUSES:
            return lease
        instance = session.get(WorkspaceInstance, lease.workspace_instance_id)
        assert instance is not None
        previous_status = lease.status
        lease.status = (
            WorkspaceLeaseStatus.FORCE_RELEASED if force else WorkspaceLeaseStatus.RELEASED
        )
        lease.released_at = _now()
        lease.release_reason = release_reason or (
            "admin_force_release" if force else "user_release"
        )
        lease.last_activity_at = lease.released_at
        lease.version += 1
        _free_instance(session, instance)
        _audit(
            session,
            actor_user_id=user_id,
            action="LEASE_FORCE_RELEASED" if force else "LEASE_RELEASED",
            object_id=lease.id,
            source_ip=source_ip,
            summary={"from_status": previous_status.value, "reason_present": bool(release_reason)},
        )
        session.commit()
        return lease
    except AppError as error:
        _fail_with_audit(
            session,
            actor_user_id=user_id,
            action="LEASE_RELEASE_FAILED",
            object_id=lease_id,
            source_ip=source_ip,
            error=error,
        )
        raise AssertionError("unreachable") from error


def mark_in_use(session: Session, lease_id: UUID, *, actor_user_id: UUID) -> WorkspaceLease:
    lease = _locked_lease(session, lease_id)
    if lease.status in TERMINAL_LEASE_STATUSES:
        raise AppError("LEASE_NOT_ACTIVE", "Lease is no longer active", status_code=409)
    instance = session.get(WorkspaceInstance, lease.workspace_instance_id)
    assert instance is not None
    if lease.status != WorkspaceLeaseStatus.IN_USE:
        lease.status = WorkspaceLeaseStatus.IN_USE
        lease.last_activity_at = _now()
        lease.version += 1
        instance.status = WorkspaceInstanceStatus.IN_USE
        _audit(
            session, actor_user_id=actor_user_id, action="LEASE_MARKED_IN_USE", object_id=lease.id
        )
        session.commit()
    return lease


def mark_disconnected(session: Session, lease_id: UUID, *, actor_user_id: UUID) -> WorkspaceLease:
    lease = _locked_lease(session, lease_id)
    if lease.status in TERMINAL_LEASE_STATUSES:
        return lease
    instance = session.get(WorkspaceInstance, lease.workspace_instance_id)
    assert instance is not None
    if lease.status != WorkspaceLeaseStatus.DISCONNECTED:
        lease.status = WorkspaceLeaseStatus.DISCONNECTED
        lease.last_activity_at = _now()
        lease.version += 1
        instance.status = WorkspaceInstanceStatus.DISCONNECTED
        _audit(
            session, actor_user_id=actor_user_id, action="LEASE_DISCONNECTED", object_id=lease.id
        )
        session.commit()
    return lease


def expire_due_leases(session: Session, *, now: datetime | None = None) -> int:
    now = _normalize_end(now or _now())
    grace = get_settings().workspace_disconnect_grace_seconds
    lease_ids = list(
        session.scalars(
            select(WorkspaceLease.id).where(
                WorkspaceLease.status.in_(
                    (WorkspaceLeaseStatus.LEASED, WorkspaceLeaseStatus.DISCONNECTED)
                ),
                WorkspaceLease.expected_end_at <= now,
            )
        ).all()
    )
    expired = 0
    for lease_id in lease_ids:
        lease = _locked_lease(session, lease_id)
        if lease.status == WorkspaceLeaseStatus.DISCONNECTED and (
            lease.last_activity_at is None
            or lease.last_activity_at + timedelta(seconds=grace) > now
        ):
            continue
        if (
            session.scalar(
                select(RemoteSession.id).where(
                    RemoteSession.lease_id == lease.id, RemoteSession.disconnected_at.is_(None)
                )
            )
            is not None
        ):
            continue
        instance = session.get(WorkspaceInstance, lease.workspace_instance_id)
        assert instance is not None
        lease.status = WorkspaceLeaseStatus.EXPIRED
        lease.released_at = now
        lease.release_reason = "lease_expired"
        lease.last_activity_at = now
        lease.version += 1
        _free_instance(session, instance)
        _audit(
            session,
            actor_user_id=None,
            action="LEASE_EXPIRED",
            object_id=lease.id,
            summary={"reason": "lease_expired"},
        )
        expired += 1
    session.commit()
    return expired


__all__ = [
    "acquire_lease",
    "expire_due_leases",
    "mark_disconnected",
    "mark_in_use",
    "release_lease",
    "renew_lease",
]
